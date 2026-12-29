# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Cross-Project Parsed Document Reuse Service (Zero-Reparse / Zero-Re-embedding).

Allows authorized users to discover and clone already-parsed documents
(`document_versions`, `document_units`, `memories`, pre-computed `vectors`,
and internal-only `waypoints`) from a readable source project into a writable
target project WITHOUT re-uploading, re-OCR'ing, or re-embedding them.

Security & Isolation Invariants:
- Respects per-project memberships (`lead`, `member`, `kb_reader`, `doc_reader`)
  and PAT `allowed_projects` scoping via `resolve_project_auth_context`.
- Filters source documents through M9 Document Scope ACL
  (`doc_scope_engine.resolve_effective_doc_scope`) and `approved_only`.
- Raw blob copying is strictly gated by caller `export:download`/`admin`
  privilege on the source project AND jailed via
  `doc_versioning._resolve_stored_blob_path` -> `doc_versioning._save_raw_doc_blob`
  (zero cross-project path references, zero symlinks).
- Only internal waypoints (both endpoints inside the cloned memory map) are
  cloned to prevent dangling cross-project edges.
- Respects target project governance (`require_doc_approval` draft isolation)
  and `strict_fixed_doc_folders` taxonomy rules.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from fastapi import HTTPException

from ..core.db import db, ensure_doc_versioning_tables
from ..core.tenant_manager import (
    _effective_root_branch,
    parse_tenant_spec,
    tenant_context,
    tenant_manager,
)
from ..core.vector_store import vector_store
from ..gateway.project_memberships import resolve_project_auth_context
from ..memory import hsg as _hsg_mod
from . import doc_folders, doc_taxonomy, doc_versioning
from .doc_scope_engine import resolve_effective_doc_scope

logger = logging.getLogger(__name__)

_DEFAULT_IMPORT_MAX_DOCS = 5000
_MIN_IMPORT_MAX_DOCS = 1
_MAX_IMPORT_MAX_DOCS = 50000
_WAYPOINT_QUERY_CHUNK_SIZE = 400
_VALID_CONFLICT_MODES: frozenset[str] = frozenset({"skip", "new_version", "rename"})
_VALID_INITIAL_STATUSES: frozenset[str] = frozenset({"active", "draft"})
_MAX_DOC_KEY_LEN = 128


def get_cross_project_import_max_docs() -> int:
    """Return max documents allowed per cross-project import (`PB_CROSS_PROJECT_IMPORT_MAX_DOCS`)."""
    raw = os.getenv("PB_CROSS_PROJECT_IMPORT_MAX_DOCS")
    if raw is None or not str(raw).strip():
        val = _DEFAULT_IMPORT_MAX_DOCS
    else:
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            val = _DEFAULT_IMPORT_MAX_DOCS
    return max(_MIN_IMPORT_MAX_DOCS, min(_MAX_IMPORT_MAX_DOCS, val))


def _has_doc_read_access(eff_role: str, eff_caps: Set[str]) -> bool:
    return (
        eff_role == "admin"
        or "doc:read" in eff_caps
        or "doc:read_approved" in eff_caps
    )


def _can_download_raw(eff_role: str, eff_caps: Set[str]) -> bool:
    return eff_role == "admin" or "export:download" in eff_caps


def _is_client_account(account: Optional[Dict[str, Any]]) -> bool:
    if not account:
        return False
    if str(account.get("role") or "").strip().lower() == "admin":
        return False
    caps = set(account.get("capabilities") or ())
    persona = str(account.get("primary_persona") or "").strip().lower()
    return ("portal:only" in caps) or (persona == "client")


def _extract_principal(account: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if not account:
        return {
            "username": "anonymous",
            "role": "collaborator",
            "persona": "developer",
        }
    return {
        "username": str(account.get("username") or "anonymous").strip() or "anonymous",
        "role": (
            str(
                account.get("effective_project_role")
                or account.get("role")
                or "collaborator"
            )
            .strip()
            .lower()
            or "collaborator"
        ),
        "persona": (
            str(account.get("primary_persona") or "developer").strip().lower()
            or "developer"
        ),
    }


def _parse_json_list(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except Exception:
            pass
    return []


def _sanitize_slug(raw: str, fallback: str = "src", max_len: int = 32) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", str(raw or "").strip().lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_-")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"{fallback}_{cleaned}".strip("_-") if cleaned else fallback
    return cleaned[:max_len].rstrip("_-") or fallback


def _normalize_source_filter(source_id: Optional[str]) -> Optional[str]:
    if source_id is None:
        return None
    cleaned = str(source_id).strip()
    if not cleaned or cleaned.lower() in ("all", "*"):
        return None
    return cleaned


def _normalize_target_source_id(source_id: Optional[str]) -> str:
    if source_id is None:
        return "__default__"
    cleaned = str(source_id).strip()
    if not cleaned or cleaned.lower() in ("all", "*"):
        return "__default__"
    return cleaned


def _ctx_source_arg(eff_source: Optional[str]) -> Optional[str]:
    if not eff_source or eff_source == "__default__":
        return None
    return eff_source


def _is_strict_fixed_folders_project(project_id: str) -> bool:
    binding = tenant_manager.get_project_workspace_binding(project_id)
    return (
        binding is not None
        and bool(binding.get("workspace_bound"))
        and int(binding.get("strict_fixed_doc_folders", 1)) == 1
    )


def _has_active_doc_acl(project_id: str) -> bool:
    try:
        from .doc_governance import get_governance_policy
        from .doc_scope_engine import list_document_access_rules

        policy = get_governance_policy(project_id)
        if bool(policy.get("enforce_doc_acl")):
            return True
        eff_root = tenant_manager.get_project_root_branch(project_id)
        if not tenant_manager.has_branch(project_id, eff_root):
            return False
        return len(list_document_access_rules(project_id, include_expired=False)) > 0
    except Exception:
        return False


def _read_file_bytes_nofollow(path_obj: Any) -> bytes:
    """Read a regular file without following a final symlink component."""
    import stat

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path_obj), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundError("Source blob is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read()
    finally:
        os.close(fd)


def _resolve_target_folder_and_role(
    target_project_id: str,
    raw_folder: Optional[str],
    raw_role: Optional[str],
) -> Tuple[str, str, str]:
    """Resolve target `(folder_path, doc_role, doc_group)` respecting strict fixed taxonomy."""
    src_folder = str(raw_folder or "/").strip() or "/"
    src_role = str(raw_role or "general").strip().lower() or "general"
    strict_fixed = _is_strict_fixed_folders_project(target_project_id)

    if strict_fixed:
        try:
            tgt_folder, tgt_role, tgt_group, _ = doc_taxonomy.sync_folder_and_role(
                src_folder,
                src_role,
                strict_fixed=True,
            )
            return tgt_folder, tgt_role, tgt_group
        except ValueError:
            fallback_folder = doc_taxonomy.default_folder_for_role(src_role)
            try:
                tgt_folder, tgt_role, tgt_group, _ = doc_taxonomy.sync_folder_and_role(
                    fallback_folder,
                    src_role,
                    strict_fixed=True,
                )
                return tgt_folder, tgt_role, tgt_group
            except ValueError:
                tgt_folder, tgt_role, tgt_group, _ = doc_taxonomy.sync_folder_and_role(
                    "/11-general",
                    "general",
                    strict_fixed=True,
                )
                return tgt_folder, tgt_role, tgt_group

    tgt_folder, tgt_role, tgt_group, _ = doc_taxonomy.sync_folder_and_role(
        src_folder,
        src_role,
        strict_fixed=False,
    )
    return tgt_folder, tgt_role, tgt_group


def _derive_renamed_doc_key(
    base_doc_key: str,
    source_project_id: str,
    existing_keys: Set[str],
) -> str:
    """Derive a canonical unique `doc_key` incorporating a source project slug."""
    src_slug = _sanitize_slug(source_project_id, fallback="src", max_len=32)
    clean_base = _sanitize_slug(base_doc_key, fallback="doc", max_len=92)
    stem = f"{clean_base}_{src_slug}"[:_MAX_DOC_KEY_LEN].rstrip("_-")
    if stem not in existing_keys:
        return stem
    for idx in range(2, 10000):
        suffix = f"_{idx}"
        prefix = stem[: _MAX_DOC_KEY_LEN - len(suffix)].rstrip("_-")
        candidate = f"{prefix}{suffix}"
        if candidate not in existing_keys:
            return candidate
    return f"{stem[:90].rstrip('_-')}_{uuid.uuid4().hex[:8]}"


def _load_target_active_map(
    target_proj: str,
    target_br: str,
    eff_tgt_source: str,
) -> Dict[str, Tuple[str, str]]:
    """Load `doc_key -> (version, file_sha256)` for active target docs in ONE query."""
    target_active_map: Dict[str, Tuple[str, str]] = {}
    tgt_ctx_src = _ctx_source_arg(eff_tgt_source)
    tgt_is_child = eff_tgt_source not in ("__default__", "__shared__")
    try:
        if tgt_is_child and not tenant_manager.has_branch(
            target_proj, target_br, source_id=tgt_ctx_src
        ):
            return target_active_map
        with tenant_context(target_proj, target_br, source_id=tgt_ctx_src):
            ensure_doc_versioning_tables()
            rows = db.fetchall(
                "SELECT doc_key, version, file_sha256 FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND status='active' "
                "ORDER BY created_at DESC",
                (target_proj, eff_tgt_source, target_br),
            )
        for r in rows:
            dk = str(r.get("doc_key") or "").strip()
            if dk and dk not in target_active_map:
                target_active_map[dk] = (
                    str(r.get("version") or ""),
                    str(r.get("file_sha256") or ""),
                )
    except Exception as exc:
        logger.debug(
            "Target active doc lookup skipped for %s@%s:%s: %s",
            target_proj,
            eff_tgt_source,
            target_br,
            exc,
        )
    return target_active_map


def _load_all_target_doc_keys(
    target_proj: str,
    target_br: str,
    eff_tgt_source: str,
) -> Set[str]:
    """Load all existing `doc_key`s on the target `(project, source, branch)`."""
    keys: Set[str] = set()
    tgt_ctx_src = _ctx_source_arg(eff_tgt_source)
    tgt_is_child = eff_tgt_source not in ("__default__", "__shared__")
    try:
        if tgt_is_child and not tenant_manager.has_branch(
            target_proj, target_br, source_id=tgt_ctx_src
        ):
            return keys
        with tenant_context(target_proj, target_br, source_id=tgt_ctx_src):
            ensure_doc_versioning_tables()
            rows = db.fetchall(
                "SELECT DISTINCT doc_key FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=?",
                (target_proj, eff_tgt_source, target_br),
            )
        for r in rows:
            dk = str(r.get("doc_key") or "").strip()
            if dk:
                keys.add(dk)
    except Exception:
        pass
    return keys


def _ensure_target_schema(
    target_proj: str,
    target_br: str,
    eff_tgt_source: str,
    author: str,
) -> None:
    tgt_ctx_src = _ctx_source_arg(eff_tgt_source)
    is_child_src = eff_tgt_source not in ("__default__", "__shared__")
    eff_root = _effective_root_branch()
    if is_child_src:
        if tenant_manager.get_project_source(target_proj, eff_tgt_source) is None:
            tenant_manager.register_project_source(
                target_proj,
                eff_tgt_source,
                root_branch=eff_root,
            )
        tenant_manager.ensure_source_branch_schema(
            target_proj,
            eff_tgt_source,
            target_br,
            base_branch=eff_root,
            author=author,
            has_doc=True,
        )
    else:
        tenant_manager.ensure_branch_schema(
            target_proj,
            target_br,
            base_branch=eff_root,
            author=author,
            has_doc=True,
            record_lineage=False,
            preserve_existing_base=True,
        )
    with tenant_context(target_proj, target_br, source_id=tgt_ctx_src):
        ensure_doc_versioning_tables()


def _safe_sync_fts(
    project_id: str,
    branch: str,
    source_id: str,
    doc_key: str,
    version: str,
    filename: Optional[str],
    title: Optional[str],
    units: Sequence[Dict[str, Any]],
) -> None:
    try:
        from . import doc_fts

        with tenant_context(project_id, branch, source_id=_ctx_source_arg(source_id)):
            doc_fts.sync_doc_version_fts(
                db,
                project_id,
                branch,
                source_id,
                doc_key,
                version,
                filename,
                title,
                units,
            )
    except Exception as exc:
        logger.debug(
            "doc_fts sync skipped for %s@%s:%s/%s@%s: %s",
            project_id,
            source_id,
            branch,
            doc_key,
            version,
            exc,
        )


def _safe_delete_fts(
    project_id: str,
    branch: str,
    source_id: str,
    doc_key: str,
    version: Optional[str] = None,
) -> None:
    try:
        from . import doc_fts

        with tenant_context(project_id, branch, source_id=_ctx_source_arg(source_id)):
            doc_fts.delete_doc_version_fts(
                db,
                project_id,
                branch,
                source_id,
                doc_key,
                version=version,
            )
    except Exception as exc:
        logger.debug(
            "doc_fts delete skipped for %s@%s:%s/%s@%s: %s",
            project_id,
            source_id,
            branch,
            doc_key,
            version,
            exc,
        )


def _safe_invalidate_caches(project_id: str, branch: str, source_id: str) -> None:
    _ = branch
    try:
        _hsg_mod.invalidate_query_cache()
    except Exception:
        pass
    try:
        inv_src = getattr(_hsg_mod, "invalidate_source_query_cache", None)
        if callable(inv_src):
            inv_src(project_id, source_id=source_id)
    except Exception:
        pass
    for method_name in (
        "invalidate_cache",
        "invalidate_project_cache",
        "clear_cache",
    ):
        fn = getattr(vector_store, method_name, None)
        if callable(fn):
            try:
                fn()
            except TypeError:
                try:
                    fn(project_id)
                except Exception:
                    pass
            except Exception:
                pass
            break


def _collect_registered_projects() -> Dict[str, Dict[str, Any]]:
    """Collect registered projects from both `master_projects` and legacy `projects`."""
    projects: Dict[str, Dict[str, Any]] = {}
    db.connect()
    try:
        if tenant_manager._master_table_exists("master_projects"):
            mp_rows = tenant_manager._master_fetchall(
                "SELECT project_id, name, description, root_branch FROM master_projects "
                "ORDER BY project_id ASC"
            )
            for row in mp_rows:
                pid = str(row.get("project_id") or "").strip()
                if not pid:
                    continue
                projects[pid] = {
                    "project_id": pid,
                    "name": str(row.get("name") or pid).strip() or pid,
                    "description": str(row.get("description") or "").strip(),
                    "root_branch": str(row.get("root_branch") or "main").strip() or "main",
                }
    except Exception as exc:
        logger.debug("master_projects query skipped: %s", exc)

    try:
        p_rows = db.fetchall(
            "SELECT id, name, description FROM projects ORDER BY id ASC"
        )
        for row in p_rows:
            pid = str(row.get("id") or "").strip()
            if not pid:
                continue
            if pid not in projects:
                projects[pid] = {
                    "project_id": pid,
                    "name": str(row.get("name") or pid).strip() or pid,
                    "description": str(row.get("description") or "").strip(),
                    "root_branch": _effective_root_branch(),
                }
            else:
                if not projects[pid]["description"] and row.get("description"):
                    projects[pid]["description"] = str(row["description"]).strip()
    except Exception as exc:
        logger.debug("projects query skipped: %s", exc)

    return projects


def _count_active_docs_in_root(project_id: str, root_branch: str) -> int:
    try:
        with tenant_context(project_id, root_branch):
            ensure_doc_versioning_tables()
            row = db.fetchone(
                "SELECT COUNT(*) AS cnt FROM document_versions "
                "WHERE project_id=? AND status='active'",
                (project_id,),
            )
        if row is None:
            return 0
        return int(row.get("cnt") or 0)
    except Exception as exc:
        logger.debug("Active doc count skipped for %s: %s", project_id, exc)
        return 0


def _collect_project_sources(project_id: str) -> List[str]:
    sources: List[str] = ["__default__", "__shared__"]
    try:
        for meta in tenant_manager.list_project_sources(project_id):
            sid = str(meta.get("source_id") or "").strip()
            if sid and sid not in sources:
                sources.append(sid)
    except Exception as exc:
        logger.debug("list_project_sources skipped for %s: %s", project_id, exc)
    return sources


def _collect_project_branches(project_id: str, root_branch: str) -> List[str]:
    try:
        branches = tenant_manager.list_project_branches(project_id)
        if branches:
            deduped: List[str] = []
            for b in branches:
                bs = str(b or "").strip()
                if bs and bs not in deduped:
                    deduped.append(bs)
            if deduped:
                return deduped
    except Exception as exc:
        logger.debug("list_project_branches skipped for %s: %s", project_id, exc)
    return [root_branch]


def list_readable_source_projects(
    account: Optional[Dict[str, Any]],
    exclude_project_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """List registered projects where `account` has effective document read access.

    Explicitly INCLUDES `lead`, `member`, `kb_reader`, and `doc_reader` memberships.
    Excludes client `portal:only` accounts and auditors lacking `doc:read`.
    """
    if account is not None:
        if _is_client_account(account):
            return []
        base_role = str(account.get("role") or "").strip().lower()
        base_persona = str(account.get("primary_persona") or "").strip().lower()
        base_caps = set(account.get("capabilities") or ())
        if base_persona == "auditor" and base_role != "admin" and "doc:read" not in base_caps:
            return []

    exclude_proj: Optional[str] = None
    if exclude_project_id and str(exclude_project_id).strip():
        exclude_proj = parse_tenant_spec(str(exclude_project_id).strip())[0]

    registered = _collect_registered_projects()
    results: List[Dict[str, Any]] = []
    for pid, meta in sorted(registered.items(), key=lambda kv: kv[0]):
        if exclude_proj and pid == exclude_proj:
            continue

        if account is not None:
            eff_role, eff_caps, membership_role = resolve_project_auth_context(account, pid)
            if membership_role is None:
                continue
            if not _has_doc_read_access(eff_role, eff_caps):
                continue
            persona = str(account.get("primary_persona") or "").strip().lower()
            if persona == "auditor" and eff_role != "admin" and "doc:read" not in eff_caps:
                continue
            can_dl_raw = _can_download_raw(eff_role, eff_caps)
        else:
            membership_role = "anonymous"
            can_dl_raw = True

        root_branch = meta["root_branch"] or _effective_root_branch()
        results.append(
            {
                "project_id": pid,
                "name": meta["name"],
                "description": meta["description"],
                "membership_role": membership_role,
                "can_download_raw": can_dl_raw,
                "active_doc_count": _count_active_docs_in_root(pid, root_branch),
                "branches": _collect_project_branches(pid, root_branch),
                "sources": _collect_project_sources(pid),
            }
        )
    return results


def _filter_source_docs_by_acl(
    docs: List[Dict[str, Any]],
    *,
    src_proj: str,
    src_br: str,
    src_filter: Optional[str],
    source_account: Optional[Dict[str, Any]],
    approved_only: bool,
) -> List[Dict[str, Any]]:
    should_scope = source_account is not None or _has_active_doc_acl(src_proj)
    if not should_scope:
        return docs

    principal = _extract_principal(source_account)
    scope = resolve_effective_doc_scope(
        src_proj,
        username=principal["username"],
        role=principal["role"],
        persona=principal["persona"],
        branch=src_br,
        source_id=src_filter,
        approved_only=approved_only,
    )
    denied_set = {
        str(k).strip() for k in (scope.get("denied_doc_keys") or []) if str(k).strip()
    }
    allowed_raw = scope.get("allowed_doc_keys")
    allowed_set = (
        {str(k).strip() for k in allowed_raw if str(k).strip()}
        if allowed_raw is not None
        else None
    )
    return [
        d
        for d in docs
        if str(d.get("doc_key") or "").strip() not in denied_set
        and (
            allowed_set is None
            or str(d.get("doc_key") or "").strip() in allowed_set
        )
    ]


def list_importable_source_documents(
    source_project_id: str,
    target_project_id: str,
    *,
    source_account: Optional[Dict[str, Any]] = None,
    source_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    target_branch: Optional[str] = None,
    target_source_id: str = "__default__",
    q: Optional[str] = None,
    doc_role: Optional[str] = None,
    folder_path: Optional[str] = None,
    limit: int = 500,
    approved_only: bool = False,
) -> List[Dict[str, Any]]:
    """List active parsed docs in `source_project_id` annotated with target status."""
    src_proj, parsed_src_source, parsed_src_br = parse_tenant_spec(
        source_project_id,
        default_branch=(source_branch or "").strip() or _effective_root_branch(),
        default_source=_normalize_source_filter(source_id),
    )
    src_br = (source_branch or "").strip() or parsed_src_br
    src_filter = _normalize_source_filter(source_id) or _normalize_source_filter(
        parsed_src_source
    )

    tgt_proj, parsed_tgt_source, parsed_tgt_br = parse_tenant_spec(
        target_project_id,
        default_branch=(target_branch or "").strip() or _effective_root_branch(),
        default_source=_normalize_target_source_id(target_source_id),
    )
    tgt_br = (target_branch or "").strip() or parsed_tgt_br
    eff_tgt_source = _normalize_target_source_id(
        target_source_id if target_source_id is not None else parsed_tgt_source
    )

    eff_limit = max(1, min(int(limit or 500), get_cross_project_import_max_docs()))
    include_shared = src_filter is None or src_filter == "__shared__"

    raw_docs = doc_versioning.list_documents(
        project_id=src_proj,
        branch=src_br,
        status="active",
        source_id=src_filter,
        include_shared=include_shared,
        doc_role=doc_role,
        folder_path=folder_path,
        q_filter=q,
        approved_only=approved_only,
    )
    authorized_docs = _filter_source_docs_by_acl(
        raw_docs,
        src_proj=src_proj,
        src_br=src_br,
        src_filter=src_filter,
        source_account=source_account,
        approved_only=approved_only,
    )

    target_active_map = _load_target_active_map(tgt_proj, tgt_br, eff_tgt_source)

    annotated: List[Dict[str, Any]] = []
    for doc in authorized_docs[:eff_limit]:
        dk = str(doc.get("doc_key") or "").strip()
        src_sha = str(doc.get("file_sha256") or "")
        tgt_entry = target_active_map.get(dk)
        if tgt_entry is None:
            target_status = "new"
            target_version: Optional[str] = None
        else:
            target_version, tgt_sha = tgt_entry
            target_status = "unchanged" if (tgt_sha and src_sha and tgt_sha == src_sha) else "conflict"

        annotated.append(
            {
                "doc_key": dk,
                "version": str(doc.get("version") or "v1"),
                "title": doc.get("title") or dk,
                "filename": doc.get("filename") or dk,
                "source_id": str(doc.get("source_id") or "__default__"),
                "scope": str(doc.get("scope") or "source"),
                "branch": str(doc.get("branch") or src_br),
                "doc_role": str(doc.get("doc_role") or "general"),
                "doc_group": str(doc.get("doc_group") or ""),
                "folder_path": str(doc.get("folder_path") or "/"),
                "language": str(doc.get("language") or "en"),
                "file_sha256": src_sha,
                "total_units": int(doc.get("total_units") or 0),
                "status": str(doc.get("status") or "active"),
                "approval_status": str(doc.get("approval_status") or "auto_approved"),
                "content_mime": str(doc.get("content_mime") or "text/markdown"),
                "tags": list(doc.get("tags") or _parse_json_list(doc.get("tags_json"))),
                "change_summary": str(doc.get("change_summary") or ""),
                "created_at": doc.get("created_at"),
                "updated_at": doc.get("updated_at"),
                "target_status": target_status,
                "target_version": target_version,
                "has_raw_blob": bool(str(doc.get("raw_blob_path") or "").strip()),
            }
        )
    return annotated


def _clone_internal_waypoints(
    *,
    src_proj: str,
    src_br: str,
    src_ctx_src: Optional[str],
    tgt_proj: str,
    tgt_br: str,
    tgt_ctx_src: Optional[str],
    tgt_eff_uid: str,
    old_to_new_mem: Dict[str, str],
) -> int:
    """Clone ONLY waypoints where both `src_id` and `dst_id` are inside `old_to_new_mem`."""
    if len(old_to_new_mem) < 2:
        return 0
    old_ids = list(old_to_new_mem.keys())
    old_id_set = set(old_ids)
    matched_wps: List[Dict[str, Any]] = []
    seen_pairs: Set[Tuple[str, str]] = set()
    with tenant_context(src_proj, src_br, source_id=src_ctx_src):
        for start in range(0, len(old_ids), _WAYPOINT_QUERY_CHUNK_SIZE):
            chunk = old_ids[start : start + _WAYPOINT_QUERY_CHUNK_SIZE]
            placeholders = ",".join("?" for _ in chunk)
            rows = db.fetchall(
                f"SELECT src_id, dst_id, dst_sector, weight, created_at, updated_at "
                f"FROM waypoints WHERE src_id IN ({placeholders})",
                tuple(chunk),
            )
            for wp in rows:
                s_id = str(wp.get("src_id") or "")
                d_id = str(wp.get("dst_id") or "")
                if s_id in old_id_set and d_id in old_id_set and (s_id, d_id) not in seen_pairs:
                    seen_pairs.add((s_id, d_id))
                    matched_wps.append(wp)

    if not matched_wps:
        return 0

    now_ms = int(time.time() * 1000)
    with tenant_context(tgt_proj, tgt_br, source_id=tgt_ctx_src):
        for wp in matched_wps:
            db.execute(
                "INSERT INTO waypoints(src_id, dst_id, dst_sector, user_id, weight, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT (src_id, dst_id) DO NOTHING",
                (
                    old_to_new_mem[str(wp["src_id"])],
                    old_to_new_mem[str(wp["dst_id"])],
                    wp.get("dst_sector"),
                    tgt_eff_uid,
                    wp.get("weight", 1.0),
                    wp.get("created_at") or now_ms,
                    wp.get("updated_at") or now_ms,
                ),
            )
        db.commit()
    return len(matched_wps)


async def import_parsed_documents_from_project(
    *,
    source_project_id: str,
    target_project_id: str,
    doc_keys: Optional[Sequence[str]] = None,
    selected_docs: Optional[Sequence[Dict[str, Any]]] = None,
    import_all_filtered: bool = False,
    q: Optional[str] = None,
    doc_role: Optional[str] = None,
    folder_path: Optional[str] = None,
    preserve_folders: bool = True,
    target_folder_path: Optional[str] = None,
    source_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    target_branch: Optional[str] = None,
    target_source_id: str = "__default__",
    on_conflict: str = "skip",
    copy_raw_blobs: bool = True,
    can_copy_raw_blobs: bool = True,
    initial_status: str = "active",
    source_account: Optional[Dict[str, Any]] = None,
    approved_only: bool = False,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Clone selected parsed documents from `source_project_id` into `target_project_id`."""
    eff_on_conflict = str(on_conflict or "skip").strip().lower()
    if eff_on_conflict not in _VALID_CONFLICT_MODES:
        raise ValueError(
            f"Invalid on_conflict '{on_conflict}'. Expected one of: skip, new_version, rename."
        )
    eff_initial_status = str(initial_status or "active").strip().lower()
    if eff_initial_status not in _VALID_INITIAL_STATUSES:
        raise ValueError(
            f"Invalid initial_status '{initial_status}'. Expected 'active' or 'draft'."
        )

    explicit_target_folder: Optional[str] = None
    if target_folder_path is not None and str(target_folder_path).strip():
        explicit_target_folder = doc_taxonomy.normalize_virtual_folder_path(
            str(target_folder_path).strip(),
            strict=True,
        )

    src_proj, parsed_src_source, parsed_src_br = parse_tenant_spec(
        source_project_id,
        default_branch=(source_branch or "").strip() or _effective_root_branch(),
        default_source=_normalize_source_filter(source_id),
    )
    src_br = (source_branch or "").strip() or parsed_src_br
    src_filter = _normalize_source_filter(source_id) or _normalize_source_filter(
        parsed_src_source
    )

    tgt_proj, tgt_br, tgt_eff_uid, tgt_eff_source, tgt_eff_scope = (
        doc_versioning._resolve_doc_target(
            target_project_id,
            branch=(target_branch or "").strip() or _effective_root_branch(),
            source_id=_normalize_target_source_id(target_source_id),
        )
    )
    tgt_ctx_src = _ctx_source_arg(tgt_eff_source)

    # Immediate self-clone guard when source & target point to the exact same tenant tuple
    if (
        src_proj == tgt_proj
        and src_br == tgt_br
        and src_filter is not None
        and src_filter == tgt_eff_source
    ):
        raise ValueError(
            f"Cannot import documents into the same project, branch, and source "
            f"('{tgt_proj}@{tgt_eff_source}:{tgt_br}')."
        )

    # Build normalized requested selection specs
    requested_specs: List[Dict[str, Optional[str]]] = []
    seen_specs: Set[Tuple[str, Optional[str], Optional[str]]] = set()
    if selected_docs:
        for entry in selected_docs:
            if not isinstance(entry, dict):
                continue
            dk = str(entry.get("doc_key") or "").strip()
            if not dk:
                continue
            esrc = _normalize_source_filter(entry.get("source_id")) or src_filter
            ever = str(entry.get("version") or "").strip() or None
            sig = (dk, esrc, ever)
            if sig not in seen_specs:
                seen_specs.add(sig)
                requested_specs.append(
                    {"doc_key": dk, "source_id": esrc, "version": ever}
                )
    elif doc_keys:
        for raw_dk in doc_keys:
            dk = str(raw_dk or "").strip()
            if not dk:
                continue
            sig = (dk, src_filter, None)
            if sig not in seen_specs:
                seen_specs.add(sig)
                requested_specs.append(
                    {"doc_key": dk, "source_id": src_filter, "version": None}
                )

    use_filtered_selection = bool(import_all_filtered and not requested_specs)
    if not requested_specs and not use_filtered_selection:
        raise ValueError("At least one document must be selected for import.")

    max_docs = get_cross_project_import_max_docs()
    if len(requested_specs) > max_docs:
        raise ValueError(
            f"Requested {len(requested_specs)} documents exceeds "
            f"PB_CROSS_PROJECT_IMPORT_MAX_DOCS ({max_docs})."
        )

    # Load and ACL-filter active documents on source project
    include_shared = src_filter is None or src_filter == "__shared__"
    raw_src_docs = doc_versioning.list_documents(
        project_id=src_proj,
        branch=src_br,
        status="active",
        source_id=src_filter,
        include_shared=include_shared,
        doc_role=(doc_role if use_filtered_selection else None),
        folder_path=(folder_path if use_filtered_selection else None),
        q_filter=(q if use_filtered_selection else None),
        approved_only=approved_only,
    )
    authorized_src_docs = _filter_source_docs_by_acl(
        raw_src_docs,
        src_proj=src_proj,
        src_br=src_br,
        src_filter=src_filter,
        source_account=source_account,
        approved_only=approved_only,
    )

    if use_filtered_selection:
        if len(authorized_src_docs) > max_docs:
            raise ValueError(
                f"Filtered selection ({len(authorized_src_docs)} documents) exceeds "
                f"PB_CROSS_PROJECT_IMPORT_MAX_DOCS ({max_docs})."
            )
        for d in authorized_src_docs:
            dk = str(d.get("doc_key") or "").strip()
            dsid = _normalize_source_filter(d.get("source_id")) or src_filter
            dver = str(d.get("version") or "").strip() or None
            if not dk:
                continue
            sig = (dk, dsid, dver)
            if sig not in seen_specs:
                seen_specs.add(sig)
                requested_specs.append(
                    {"doc_key": dk, "source_id": dsid, "version": dver}
                )
        if not requested_specs:
            return {
                "ok": True,
                "source_project_id": src_proj,
                "target_project_id": tgt_proj,
                "imported_count": 0,
                "skipped_count": 0,
                "failed_count": 0,
                "reused_vectors_count": 0,
                "copied_blobs_count": 0,
                "imported_status": eff_initial_status,
                "items": [],
            }

    # Index authorized docs by (doc_key, source_id) and fallback doc_key
    auth_by_key_src: Dict[Tuple[str, str], Dict[str, Any]] = {}
    auth_by_key: Dict[str, Dict[str, Any]] = {}
    for d in authorized_src_docs:
        dk = str(d.get("doc_key") or "").strip()
        dsid = str(d.get("source_id") or "__default__").strip() or "__default__"
        if not dk:
            continue
        if (dk, dsid) not in auth_by_key_src:
            auth_by_key_src[(dk, dsid)] = d
        if dk not in auth_by_key:
            auth_by_key[dk] = d

    # Detect self-clone when src_filter was None but every selected doc resolves to same tenant tuple
    if src_proj == tgt_proj and src_br == tgt_br and src_filter is None:
        resolved_self_only = True
        matched_any = False
        for spec in requested_specs:
            dk = spec["doc_key"] or ""
            esrc = spec["source_id"]
            cand = (
                auth_by_key_src.get((dk, esrc))
                if esrc is not None
                else auth_by_key.get(dk)
            )
            if cand is not None:
                matched_any = True
                if str(cand.get("source_id") or "__default__") != tgt_eff_source:
                    resolved_self_only = False
                    break
        if matched_any and resolved_self_only:
            raise ValueError(
                f"Cannot import documents into the same project, branch, and source "
                f"('{tgt_proj}@{tgt_eff_source}:{tgt_br}')."
            )

    is_active_import = eff_initial_status == "active"
    target_schema_ready = False
    existing_target_keys = _load_all_target_doc_keys(
        tgt_proj, tgt_br, eff_tgt_source=tgt_eff_source
    )

    imported_count = 0
    skipped_count = 0
    failed_count = 0
    reused_vectors_count = 0
    copied_blobs_count = 0
    items: List[Dict[str, Any]] = []

    for spec in requested_specs:
        req_dk = spec["doc_key"] or ""
        req_src = spec["source_id"]
        req_ver = spec["version"]
        src_doc = (
            auth_by_key_src.get((req_dk, req_src))
            if req_src is not None
            else auth_by_key.get(req_dk)
        )
        if src_doc is None:
            failed_count += 1
            items.append(
                {
                    "doc_key": req_dk,
                    "status": "failed",
                    "error": "unauthorized_or_not_found",
                }
            )
            continue

        eff_src_source = str(src_doc.get("source_id") or "__default__").strip() or "__default__"
        src_ctx_src = _ctx_source_arg(eff_src_source)
        src_version = str(src_doc.get("version") or "v1").strip() or "v1"
        src_doc_branch = str(src_doc.get("branch") or src_br).strip() or src_br
        src_sha = str(src_doc.get("file_sha256") or "")

        if req_ver is not None and req_ver != src_version:
            failed_count += 1
            items.append(
                {
                    "doc_key": req_dk,
                    "requested_version": req_ver,
                    "active_version": src_version,
                    "status": "failed",
                    "error": "requested_version_not_active",
                }
            )
            continue

        if src_proj == tgt_proj and src_doc_branch == tgt_br and eff_src_source == tgt_eff_source:
            failed_count += 1
            items.append(
                {
                    "doc_key": req_dk,
                    "source_version": src_version,
                    "status": "failed",
                    "error": "self_clone_not_allowed",
                }
            )
            continue

        # Pre-compute lock key (for rename, choose unique target key outside existing set)
        provisional_target_key = req_dk
        if eff_on_conflict == "rename" and req_dk in existing_target_keys:
            provisional_target_key = _derive_renamed_doc_key(
                req_dk, src_proj, existing_target_keys
            )

        async with doc_versioning._async_doc_lock(
            tgt_proj, tgt_eff_source, tgt_br, provisional_target_key
        ):
            try:
                # Re-check active target row for original doc_key
                existing_ver: Optional[str] = None
                existing_sha: Optional[str] = None
                tgt_is_child = tgt_eff_source not in ("__default__", "__shared__")
                if not tgt_is_child or tenant_manager.has_branch(
                    tgt_proj, tgt_br, source_id=tgt_ctx_src
                ):
                    with tenant_context(tgt_proj, tgt_br, source_id=tgt_ctx_src):
                        ensure_doc_versioning_tables()
                        row = db.fetchone(
                            "SELECT version, file_sha256 FROM document_versions "
                            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                            "AND branch=? AND doc_key=? AND status='active' "
                            "ORDER BY created_at DESC LIMIT 1",
                            (tgt_proj, tgt_eff_source, tgt_br, req_dk),
                        )
                    if row is not None:
                        existing_ver = str(row.get("version") or "")
                        existing_sha = str(row.get("file_sha256") or "")

                target_doc_key = req_dk
                parent_version: Optional[str] = None
                target_version = "v1"

                if eff_on_conflict == "skip":
                    if existing_ver is not None:
                        skip_status = (
                            "skipped_unchanged"
                            if (existing_sha and src_sha and existing_sha == src_sha)
                            else "skipped_existing"
                        )
                        skipped_count += 1
                        items.append(
                            {
                                "doc_key": req_dk,
                                "target_doc_key": req_dk,
                                "source_version": src_version,
                                "target_version": existing_ver,
                                "status": skip_status,
                            }
                        )
                        continue
                    target_version = doc_versioning.next_doc_version(
                        tgt_proj,
                        tgt_br,
                        target_doc_key,
                        source_id=tgt_eff_source,
                        scope=tgt_eff_scope,
                    )
                elif eff_on_conflict == "new_version":
                    parent_version = existing_ver
                    target_version = doc_versioning.next_doc_version(
                        tgt_proj,
                        tgt_br,
                        target_doc_key,
                        source_id=tgt_eff_source,
                        scope=tgt_eff_scope,
                    )
                else:  # rename
                    if existing_ver is not None or req_dk in existing_target_keys:
                        target_doc_key = _derive_renamed_doc_key(
                            req_dk, src_proj, existing_target_keys
                        )
                    target_version = doc_versioning.next_doc_version(
                        tgt_proj,
                        tgt_br,
                        target_doc_key,
                        source_id=tgt_eff_source,
                        scope=tgt_eff_scope,
                    )

                if not target_schema_ready:
                    _ensure_target_schema(
                        tgt_proj, tgt_br, tgt_eff_source, actor_username
                    )
                    target_schema_ready = True

                if explicit_target_folder is not None:
                    raw_target_folder: Optional[str] = explicit_target_folder
                elif not preserve_folders:
                    raw_target_folder = "/"
                else:
                    raw_target_folder = src_doc.get("folder_path")

                tgt_folder, tgt_doc_role, tgt_doc_group = _resolve_target_folder_and_role(
                    tgt_proj,
                    raw_target_folder,
                    src_doc.get("doc_role"),
                )
                if tgt_folder != "/":
                    try:
                        doc_folders.ensure_virtual_folder_chain(
                            tgt_proj,
                            tgt_folder,
                            source_id=tgt_ctx_src,
                            branch=tgt_br,
                            doc_group=tgt_doc_group,
                            created_by=actor_username,
                        )
                    except Exception as f_exc:
                        logger.debug(
                            "ensure_virtual_folder_chain skipped for %s:%s: %s",
                            tgt_proj,
                            tgt_folder,
                            f_exc,
                        )

                # Raw blob copy (strictly gated by caller privilege + project blob jail)
                target_raw_blob_path: Optional[str] = None
                blob_copied = False
                blob_note: Optional[str] = None
                src_raw_blob_path = str(src_doc.get("raw_blob_path") or "").strip()
                if copy_raw_blobs and can_copy_raw_blobs and src_raw_blob_path:
                    try:
                        src_blob_file = doc_versioning._resolve_stored_blob_path(
                            src_proj, src_raw_blob_path
                        )
                        if src_blob_file.is_symlink():
                            blob_note = "source_blob_symlink_rejected"
                        elif src_blob_file.exists():
                            raw_bytes = _read_file_bytes_nofollow(src_blob_file)
                            eff_sha = src_sha or hashlib.sha256(raw_bytes).hexdigest()
                            saved_rel = doc_versioning._save_raw_doc_blob(
                                tgt_proj,
                                target_doc_key,
                                target_version,
                                str(src_doc.get("filename") or f"{target_doc_key}.bin"),
                                raw_bytes,
                                eff_sha,
                            )
                            if saved_rel:
                                target_raw_blob_path = saved_rel
                                blob_copied = True
                                copied_blobs_count += 1
                        else:
                            blob_note = "source_blob_missing"
                    except doc_versioning.QuotaExceededError as q_exc:
                        blob_note = "quota_exceeded"
                        logger.warning(
                            "Cross-project blob copy skipped (quota) %s -> %s/%s: %s",
                            src_proj,
                            tgt_proj,
                            target_doc_key,
                            q_exc,
                        )
                    except (ValueError, FileNotFoundError, OSError, HTTPException) as b_exc:
                        blob_note = "blob_copy_skipped"
                        logger.warning(
                            "Cross-project blob copy skipped %s -> %s/%s: %s",
                            src_proj,
                            tgt_proj,
                            target_doc_key,
                            b_exc,
                        )

                # Read source parsed units
                with tenant_context(src_proj, src_doc_branch, source_id=src_ctx_src):
                    src_units = db.fetchall(
                        "SELECT * FROM document_units "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND version=? "
                        "ORDER BY unit_index ASC",
                        (src_proj, eff_src_source, src_doc_branch, req_dk, src_version),
                    )

                # Collect previous active memory IDs only when superseding in active mode
                old_active_mem_ids: List[str] = []
                if eff_on_conflict == "new_version" and is_active_import and existing_ver is not None:
                    with tenant_context(tgt_proj, tgt_br, source_id=tgt_ctx_src):
                        prev_units = db.fetchall(
                            "SELECT memory_ids_json FROM document_units "
                            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                            "AND branch=? AND doc_key=? AND version=?",
                            (tgt_proj, tgt_eff_source, tgt_br, target_doc_key, existing_ver),
                        )
                    for pu in prev_units:
                        for mid in _parse_json_list(pu.get("memory_ids_json")):
                            ms = str(mid or "").strip()
                            if ms:
                                old_active_mem_ids.append(ms)

                # Clone memories & pre-computed vectors with ZERO re-parse / re-embedding
                old_to_new_mem: Dict[str, str] = {}
                doc_reused_vectors = 0
                planned_units: List[Dict[str, Any]] = []

                for u in src_units:
                    md_text = str(u.get("markdown_text") or "")
                    unit_sha = (
                        str(u.get("unit_sha256") or "").strip()
                        or hashlib.sha256(md_text.encode("utf-8")).hexdigest()
                    )
                    unit_index = int(u.get("unit_index") or 0)
                    unit_type = str(u.get("unit_type") or "section")
                    unit_title = u.get("unit_title")
                    new_mem_ids: List[str] = []

                    if is_active_import:
                        for raw_old_mid in _parse_json_list(u.get("memory_ids_json")):
                            old_mid = str(raw_old_mid or "").strip()
                            if not old_mid:
                                continue
                            if old_mid in old_to_new_mem:
                                new_mem_ids.append(old_to_new_mem[old_mid])
                                continue
                            new_meta = {
                                "project_id": tgt_proj,
                                "branch": tgt_br,
                                "source_id": tgt_eff_source,
                                "scope": tgt_eff_scope,
                                "doc_key": target_doc_key,
                                "doc_version": target_version,
                                "doc_role": tgt_doc_role,
                                "filename": src_doc.get("filename"),
                                "folder_path": tgt_folder,
                                "unit_index": unit_index,
                                "unit_title": unit_title,
                                "unit_sha256": unit_sha,
                                "imported_from_project": src_proj,
                                "imported_from_branch": src_doc_branch,
                                "imported_from_source_id": eff_src_source,
                                "imported_from_doc_key": req_dk,
                                "imported_from_version": src_version,
                            }
                            cloned_mid = await doc_versioning.clone_memory_with_vectors(
                                old_mid,
                                tgt_eff_uid,
                                new_meta,
                                source_project_id=src_proj,
                                source_branch=src_doc_branch,
                                source_id=eff_src_source,
                                scope=tgt_eff_scope,
                                doc_role=tgt_doc_role,
                            )
                            if cloned_mid:
                                old_to_new_mem[old_mid] = cloned_mid
                                new_mem_ids.append(cloned_mid)
                                try:
                                    with tenant_context(
                                        tgt_proj, tgt_br, source_id=tgt_ctx_src
                                    ):
                                        vecs = await vector_store.getVectorsById(cloned_mid)
                                    doc_reused_vectors += len(vecs)
                                except Exception:
                                    pass

                    planned_units.append(
                        {
                            "unit_index": unit_index,
                            "unit_type": unit_type,
                            "unit_title": unit_title,
                            "unit_sha256": unit_sha,
                            "markdown_text": md_text,
                            "memory_ids": new_mem_ids,
                        }
                    )

                # Clone internal-only waypoints (both endpoints inside old_to_new_mem)
                cloned_waypoints_count = 0
                if is_active_import and len(old_to_new_mem) >= 2:
                    cloned_waypoints_count = _clone_internal_waypoints(
                        src_proj=src_proj,
                        src_br=src_doc_branch,
                        src_ctx_src=src_ctx_src,
                        tgt_proj=tgt_proj,
                        tgt_br=tgt_br,
                        tgt_ctx_src=tgt_ctx_src,
                        tgt_eff_uid=tgt_eff_uid,
                        old_to_new_mem=old_to_new_mem,
                    )

                now_ms = int(time.time() * 1000)
                ver_id = str(uuid.uuid4())
                row_status = "active" if is_active_import else "draft"
                row_approval_status = "auto_approved" if is_active_import else "draft"
                tags_list = _parse_json_list(src_doc.get("tags_json"))
                if not tags_list and isinstance(src_doc.get("tags"), list):
                    tags_list = list(src_doc["tags"])
                supersedes_json = json.dumps(
                    _parse_json_list(src_doc.get("supersedes_doc_keys_json"))
                )
                change_summary = f"Imported from {src_proj} ({src_version})"

                eff_filename = str(src_doc.get("filename") or f"{target_doc_key}.md")
                eff_title = str(src_doc.get("title") or target_doc_key)

                with tenant_context(tgt_proj, tgt_br, source_id=tgt_ctx_src):
                    if eff_on_conflict == "new_version" and is_active_import and existing_ver is not None:
                        for old_mid in old_active_mem_ids:
                            try:
                                await vector_store.deleteVectors(old_mid)
                                doc_versioning.q.del_mem(old_mid)
                            except Exception:
                                pass
                        db.execute(
                            "UPDATE document_versions SET status='superseded', updated_at=? "
                            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                            "AND branch=? AND doc_key=? AND status='active'",
                            (now_ms, tgt_proj, tgt_eff_source, tgt_br, target_doc_key),
                        )

                    doc_versioning._upsert_document_version_row(
                        ver_id=ver_id,
                        project_id=tgt_proj,
                        branch=tgt_br,
                        doc_key=target_doc_key,
                        version=target_version,
                        parent_version=parent_version,
                        base_branch=None,
                        filename=eff_filename,
                        file_sha256=src_sha,
                        total_units=len(planned_units),
                        reused_units=len(planned_units),
                        new_units=0,
                        deleted_units=0,
                        status=row_status,
                        created_at=now_ms,
                        source_id=tgt_eff_source,
                        scope=tgt_eff_scope,
                        doc_role=tgt_doc_role,
                        title=eff_title,
                        author=actor_username,
                        created_by_username=actor_username,
                        change_summary=change_summary,
                        tags_json=json.dumps(tags_list),
                        folder_path=tgt_folder,
                        owner=actor_username,
                        approval_status=row_approval_status,
                        approved_by=None,
                        approved_at=None,
                        rollback_from_version=None,
                        content_mime=str(src_doc.get("content_mime") or "text/markdown"),
                        raw_blob_path=target_raw_blob_path,
                        language=str(src_doc.get("language") or "en"),
                        translation_source_ref=src_doc.get("translation_source_ref"),
                        supersedes_doc_keys_json=supersedes_json,
                        archived_at=None,
                        updated_at=now_ms,
                    )

                    db.execute(
                        "DELETE FROM document_units "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND version=?",
                        (tgt_proj, tgt_eff_source, tgt_br, target_doc_key, target_version),
                    )
                    for pu in planned_units:
                        doc_versioning._upsert_document_unit_row(
                            unit_id=str(uuid.uuid4()),
                            project_id=tgt_proj,
                            branch=tgt_br,
                            doc_key=target_doc_key,
                            version=target_version,
                            unit_index=pu["unit_index"],
                            unit_type=pu["unit_type"],
                            unit_title=pu["unit_title"],
                            unit_sha256=pu["unit_sha256"],
                            markdown_text=pu["markdown_text"],
                            memory_ids_json=json.dumps(pu["memory_ids"]),
                            source_id=tgt_eff_source,
                            scope=tgt_eff_scope,
                            doc_role=tgt_doc_role,
                        )
                    db.commit()

                if tgt_eff_scope == "project_shared" or tgt_eff_source == "__shared__":
                    tenant_manager.bind_shared_doc(
                        tgt_proj,
                        target_doc_key,
                        target_source_id="*",
                        binding_role=tgt_doc_role,
                    )

                if is_active_import:
                    if eff_on_conflict == "new_version" and existing_ver is not None:
                        _safe_delete_fts(
                            tgt_proj,
                            tgt_br,
                            tgt_eff_source,
                            target_doc_key,
                            version=existing_ver,
                        )
                    _safe_sync_fts(
                        tgt_proj,
                        tgt_br,
                        tgt_eff_source,
                        target_doc_key,
                        target_version,
                        eff_filename,
                        eff_title,
                        planned_units,
                    )

                doc_versioning._record_audit_safe(
                    project_id=tgt_proj,
                    entity_type="document",
                    entity_key=target_doc_key,
                    action="cross_project_import",
                    actor_username=actor_username,
                    actor_role=actor_role,
                    actor_persona=actor_persona,
                    auth_method=auth_method,
                    source_id=tgt_eff_source,
                    branch=tgt_br,
                    version=target_version,
                    summary=change_summary,
                    after_state={
                        "source_project_id": src_proj,
                        "source_branch": src_doc_branch,
                        "source_id": eff_src_source,
                        "source_doc_key": req_dk,
                        "source_version": src_version,
                        "target_doc_key": target_doc_key,
                        "target_version": target_version,
                        "status": row_status,
                        "folder_path": tgt_folder,
                        "doc_role": tgt_doc_role,
                        "reused_vectors_count": doc_reused_vectors,
                        "cloned_waypoints_count": cloned_waypoints_count,
                        "raw_blob_copied": blob_copied,
                    },
                )

                existing_target_keys.add(target_doc_key)
                imported_count += 1
                reused_vectors_count += doc_reused_vectors
                item_out: Dict[str, Any] = {
                    "doc_key": req_dk,
                    "target_doc_key": target_doc_key,
                    "source_version": src_version,
                    "target_version": target_version,
                    "status": "imported",
                    "doc_status": row_status,
                    "folder_path": tgt_folder,
                    "doc_role": tgt_doc_role,
                    "total_units": len(planned_units),
                    "reused_vectors_count": doc_reused_vectors,
                    "cloned_waypoints_count": cloned_waypoints_count,
                    "raw_blob_copied": blob_copied,
                    "has_raw_blob": bool(target_raw_blob_path),
                }
                if blob_note:
                    item_out["blob_note"] = blob_note
                items.append(item_out)
            except Exception as exc:
                logger.exception(
                    "Failed cross-project import %s/%s -> %s: %s",
                    src_proj,
                    req_dk,
                    tgt_proj,
                    exc,
                )
                failed_count += 1
                items.append(
                    {
                        "doc_key": req_dk,
                        "source_version": src_version,
                        "status": "failed",
                        "error": "import_failed",
                    }
                )

    if imported_count > 0 and is_active_import:
        _safe_invalidate_caches(tgt_proj, tgt_br, tgt_eff_source)

    return {
        "ok": True,
        "source_project_id": src_proj,
        "target_project_id": tgt_proj,
        "imported_count": imported_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "reused_vectors_count": reused_vectors_count,
        "copied_blobs_count": copied_blobs_count,
        "imported_status": eff_initial_status,
        "items": items,
    }
