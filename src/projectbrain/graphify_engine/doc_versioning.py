# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""
Document Versioning v2 (DMS Core Engine) & Pre-OCR Page/Section Delta Engine.

Provides:
- Content-addressed unit extraction (PDF pages, PPTX slides, Excel sheets,
  Markdown/DOCX sections, CSV, images) with server-side SHA-256 hashing.
- Zero-OCR / zero-embedding reuse via vector cloning for unchanged units.
- Strict multi-tenant `source_id` isolation (`__default__`, `__shared__`, child sources)
  and ANSI `INSERT ... ON CONFLICT (...) DO UPDATE` SQL (SQLite & PostgreSQL).
- Per-(project_id, source_id, branch, doc_key) concurrency locks, version immutability
  (`ConflictError` 409), optimistic locking (`expected_parent_version` / `expected_state`),
  and strict draft isolation (`initial_status='draft'` defers HSG indexing until publish).
- Local project-jailed raw blob storage (Q2) with `PB_MAX_PROJECT_BLOB_MB` quota checks.
- Paginated content reading, safe export/download (`original`, `md`, `docx` with cover
  page + revision table), rich cross-branch/cross-source diff with `unified_diff`,
  non-destructive zero-OCR rollback with smart vector reuse, metadata patching,
  baseline-protected archive & draft restore, LIKE-escaped cross-version history search,
  batch/ZIP upload, pre-drop reversible branch document promotion, and shared doc
  binding resolution (`latest_approved`, `latest_active`, `pinned_version`, `baseline`).
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import difflib
import hashlib
import inspect
import io
import json
import logging
import mimetypes
import os
import re
import threading
import time
import uuid
import weakref
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

from ..core.db import (
    db,
    ensure_doc_versioning_tables,
    get_memory_branch_lineage,
    get_memory_tombstones,
    q,
    record_memory_tombstone,
    register_memory_branch,
)
from ..core.tenant_manager import (
    _effective_root_branch,
    get_current_source,
    parse_tenant_from_user_id,
    parse_tenant_spec,
    tenant_context,
    tenant_manager,
)
from ..core.vector_store import vector_store
from ..memory import hsg as _hsg_mod
from ..server.security_guards import (
    resolve_project_jailed_path,
    sanitize_download_filename,
    sanitize_project_slug,
    validate_upload_bytes,
    validate_zip_archive,
)
from ..utils import doc_parser
from ..utils.chunking import chunk_text
from .doc_taxonomy import (
    ALL_DOC_GROUP_IDS,
    ALL_DOC_ROLE_IDS,
    classify_document_path,
    default_folder_for_role,
    get_roles_for_group,
    is_valid_doc_role,
    normalize_doc_role,
    normalize_virtual_folder_path,
    resolve_doc_group,
    resolve_group_from_folder_path,
)
from .v31_contracts import get_audit_hook, get_learned_rules_provider

logger = logging.getLogger(__name__)

TEXT_DOC_EXTENSIONS = {
    ".md", ".markdown", ".txt", ".rst", ".adoc",
    ".json", ".yml", ".yaml", ".ini", ".conf",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".gif"}

DEFAULT_GOVERNED_ROLES: frozenset[str] = frozenset(
    {
        "prd",
        "srs",
        "brd",
        "adr",
        "api_contract",
        "release_notes",
        "test_plan",
        "architecture",
        "spec",
    }
)


class ConflictError(ValueError):
    """Raised on version immutability, optimistic lock, or frozen-baseline conflicts (HTTP 409)."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "conflict",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = 409
        self.code = code
        self.metadata = dict(metadata or {})


class QuotaExceededError(ValueError):
    """Raised when a project exceeds configured blob storage quota (HTTP 413)."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "quota_exceeded",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = 413
        self.code = code
        self.metadata = dict(metadata or {})


# =====================================================================
# Per-(project_id, source_id, branch, doc_key) Concurrency Lock Registry
# =====================================================================

_DOC_LOCKS_GUARD = threading.Lock()
_DOC_THREAD_LOCKS: Dict[Tuple[str, str, str, str], threading.Lock] = {}
_DOC_LOOP_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[Tuple[str, str, str, str], asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)


def _doc_lock_key(
    project_id: str, source_id: str, branch: str, doc_key: str
) -> Tuple[str, str, str, str]:
    return (
        str(project_id or "default"),
        str(source_id or "__default__"),
        str(branch or "main"),
        str(doc_key or "document"),
    )


def _get_doc_thread_lock(
    project_id: str, source_id: str, branch: str, doc_key: str
) -> threading.Lock:
    key = _doc_lock_key(project_id, source_id, branch, doc_key)
    with _DOC_LOCKS_GUARD:
        lock = _DOC_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DOC_THREAD_LOCKS[key] = lock
        return lock


def _get_doc_async_lock(
    project_id: str, source_id: str, branch: str, doc_key: str
) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = _doc_lock_key(project_id, source_id, branch, doc_key)
    with _DOC_LOCKS_GUARD:
        loop_map = _DOC_LOOP_LOCKS.get(loop)
        if loop_map is None:
            loop_map = {}
            _DOC_LOOP_LOCKS[loop] = loop_map
        alock = loop_map.get(key)
        if alock is None:
            alock = asyncio.Lock()
            loop_map[key] = alock
        return alock


@contextlib.contextmanager
def _sync_doc_lock(project_id: str, source_id: str, branch: str, doc_key: str):
    tlock = _get_doc_thread_lock(project_id, source_id, branch, doc_key)
    tlock.acquire()
    try:
        yield
    finally:
        tlock.release()


@contextlib.asynccontextmanager
async def _async_doc_lock(project_id: str, source_id: str, branch: str, doc_key: str):
    alock = _get_doc_async_lock(project_id, source_id, branch, doc_key)
    tlock = _get_doc_thread_lock(project_id, source_id, branch, doc_key)
    async with alock:
        await asyncio.to_thread(tlock.acquire)
        try:
            yield
        finally:
            tlock.release()


# =====================================================================
# General Helpers (SQL, Governance Policy, Q2 Blob Storage, Hooks)
# =====================================================================


from . import doc_fts


def _sync_doc_fts_safe(
    target_proj: str,
    target_branch: str,
    effective_source: Optional[str],
    doc_key: str,
    version: str,
    filename: Optional[str],
    title: Optional[str],
    units: Sequence[Dict[str, Any]],
) -> None:
    try:
        doc_fts.sync_doc_version_fts(
            db,
            target_proj,
            target_branch,
            effective_source,
            doc_key,
            version,
            filename,
            title,
            units,
        )
    except Exception as exc:
        logger.debug("FTS5 sync skipped for %s@%s: %s", doc_key, version, exc)


def _delete_doc_fts_safe(
    target_proj: str,
    target_branch: str,
    effective_source: Optional[str],
    doc_key: str,
    version: Optional[str] = None,
) -> None:
    try:
        doc_fts.delete_doc_version_fts(
            db,
            target_proj,
            target_branch,
            effective_source,
            doc_key,
            version=version,
        )
    except Exception as exc:
        logger.debug("FTS5 delete skipped for %s@%s: %s", doc_key, version, exc)


def _escape_like(term: str) -> str:
    """Escape SQL LIKE metacharacters (`\\`, `%`, `_`) for safe `ESCAPE '\\'` matching."""
    return (
        str(term or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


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


def _normalize_doc_role_compat(raw: Optional[str], *, strict: bool = False) -> str:
    """Normalize ``doc_role`` against the 36+1 GES taxonomy while preserving legacy custom roles when ``strict=False``."""
    if strict:
        return normalize_doc_role(raw, strict=True)
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return "general"
    if is_valid_doc_role(cleaned):
        return normalize_doc_role(cleaned, strict=False)
    return cleaned


def _folder_matches_prefix(doc_folder: Optional[str], prefix: str) -> bool:
    """Exact subtree boundary check (INV-DOC-08): ``/02-design`` matches ``/02-design`` and ``/02-design/...`` only."""
    norm_doc = normalize_virtual_folder_path(doc_folder, strict=False)
    norm_prefix = normalize_virtual_folder_path(prefix, strict=False)
    if norm_prefix == "/":
        return True
    return norm_doc == norm_prefix or norm_doc.startswith(norm_prefix + "/")


def _normalize_filter_values(
    single: Optional[str],
    many: Optional[Sequence[str]] = None,
) -> List[str]:
    values: List[str] = []
    if single is not None and str(single).strip():
        for part in str(single).split(","):
            cleaned = part.strip()
            if cleaned:
                values.append(cleaned)
    if many is not None:
        for item in many:
            cleaned = str(item or "").strip()
            if cleaned:
                values.append(cleaned)
    return list(dict.fromkeys(values))


def _expand_group_filter(
    doc_group: Optional[str],
    doc_groups: Optional[Sequence[str]] = None,
) -> Tuple[bool, Set[str], Set[str]]:
    """Expand ``doc_group`` / ``doc_groups`` into ``(has_filter, valid_group_ids, matching_doc_roles)``."""
    raw_groups = _normalize_filter_values(doc_group, doc_groups)
    if not raw_groups:
        return False, set(), set()
    valid_groups = {g for g in raw_groups if g in ALL_DOC_GROUP_IDS}
    expanded_roles: Set[str] = set()
    for g in valid_groups:
        expanded_roles.update(get_roles_for_group(g))
    return True, valid_groups, expanded_roles


def _env_truthy(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _is_store_raw_blobs_enabled() -> bool:
    return _env_truthy("PB_STORE_RAW_DOC_BLOBS", default=True)


def _get_blob_root() -> Path:
    override = (os.getenv("PB_DOC_BLOBS_DIR") or "").strip()
    if override:
        return Path(override).resolve()
    return (Path.cwd() / ".projectbrain" / "doc_blobs").resolve()


def _get_max_project_blob_bytes() -> int:
    raw = (os.getenv("PB_MAX_PROJECT_BLOB_MB") or "").strip()
    if not raw:
        return 500 * 1024 * 1024
    try:
        mb = float(raw)
    except ValueError:
        return 500 * 1024 * 1024
    if mb <= 0:
        return 0
    return int(mb * 1024 * 1024)


def _compute_dir_bytes(directory: Path, exclude: Optional[Path] = None) -> int:
    if not directory.exists() or not directory.is_dir():
        return 0
    total = 0
    excl_resolved = exclude.resolve() if exclude is not None else None
    for root_dir, _dirs, files in os.walk(directory):
        for fname in files:
            fpath = Path(root_dir) / fname
            if fpath.is_symlink():
                continue
            try:
                if excl_resolved is not None and fpath.resolve() == excl_resolved:
                    continue
                total += fpath.stat().st_size
            except OSError:
                continue
    return total


def _sanitize_blob_segment(value: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip())
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = cleaned.strip("._ ")
    return (cleaned or fallback)[:96]


def _save_raw_doc_blob(
    project_id: str,
    doc_key: str,
    version: str,
    filename: str,
    file_bytes: bytes,
    file_sha256: str,
) -> Optional[str]:
    """Save raw uploaded bytes inside project-jailed `.projectbrain/doc_blobs/<sanitized_project_id>/`."""
    if not _is_store_raw_blobs_enabled():
        return None

    blob_root = _get_blob_root()
    safe_doc_key = _sanitize_blob_segment(doc_key, fallback="document")
    safe_ver = _sanitize_blob_segment(version, fallback="v1")
    raw_ext = Path(filename or "document.bin").suffix.lower()
    if not raw_ext or not re.fullmatch(r"\.[a-z0-9]{1,12}", raw_ext):
        raw_ext = ".bin"

    rel_name = f"{safe_doc_key}/{safe_ver}_{file_sha256[:12]}{raw_ext}"
    jailed_path = resolve_project_jailed_path(
        blob_root, project_id, rel_name, allow_subdirs=True
    )

    max_bytes = _get_max_project_blob_bytes()
    if max_bytes > 0:
        proj_slug = sanitize_project_slug(project_id)
        project_dir = blob_root / proj_slug
        current_bytes = _compute_dir_bytes(project_dir, exclude=jailed_path)
        if current_bytes + len(file_bytes) > max_bytes:
            raise QuotaExceededError(
                f"Project '{project_id}' blob storage quota exceeded "
                f"({current_bytes + len(file_bytes)} > {max_bytes} bytes)",
                metadata={
                    "project_id": project_id,
                    "current_bytes": current_bytes,
                    "incoming_bytes": len(file_bytes),
                    "max_bytes": max_bytes,
                },
            )

    jailed_path.parent.mkdir(parents=True, exist_ok=True)
    # Re-verify after parent creation against symlink races
    jailed_path = resolve_project_jailed_path(
        blob_root, project_id, rel_name, allow_subdirs=True
    )
    jailed_path.write_bytes(file_bytes)
    return rel_name


def _resolve_stored_blob_path(project_id: str, raw_blob_path: str) -> Path:
    """Resolve a persisted `raw_blob_path` strictly inside the project's blob jail."""
    if not raw_blob_path or not str(raw_blob_path).strip():
        raise FileNotFoundError("No raw_blob_path recorded for document version")
    blob_root = _get_blob_root()
    raw_str = str(raw_blob_path).strip()

    # Support legacy/absolute stored paths ONLY if they resolve strictly inside project_root
    p = Path(raw_str)
    if p.is_absolute():
        proj_slug = sanitize_project_slug(project_id)
        project_root = (blob_root / proj_slug).resolve()
        try:
            rel_candidate = p.relative_to(project_root).as_posix()
        except ValueError as exc:
            raise ValueError("Stored raw_blob_path escapes project blob jail") from exc
        return resolve_project_jailed_path(
            blob_root, project_id, rel_candidate, allow_subdirs=True
        )

    return resolve_project_jailed_path(
        blob_root, project_id, raw_str, allow_subdirs=True
    )


def _get_governance_policy(project_id: str) -> Optional[Dict[str, Any]]:
    """Read `project_governance_policies` from Master DB if present."""
    try:
        if tenant_manager._master_table_exists("project_governance_policies"):
            row = tenant_manager._master_fetchone(
                "SELECT * FROM project_governance_policies WHERE project_id = ?",
                (project_id,),
            )
            if row:
                return dict(row)
    except Exception:
        pass
    try:
        if db.conn is not None:
            row = db.fetchone(
                "SELECT * FROM project_governance_policies WHERE project_id = ?",
                (project_id,),
            )
            if row:
                return dict(row)
    except Exception:
        pass
    return None


def _get_governed_roles(project_id: str) -> frozenset[str]:
    policy = _get_governance_policy(project_id)
    if policy and policy.get("governed_roles_json"):
        roles = _parse_json_list(policy.get("governed_roles_json"))
        if roles:
            return frozenset(str(r).strip().lower() for r in roles if str(r).strip())
    return DEFAULT_GOVERNED_ROLES


def _is_governed_doc(project_id: str, scope: str, doc_role: str) -> bool:
    if (scope or "").strip().lower() == "project_shared":
        return True
    role_norm = (doc_role or "general").strip().lower()
    return role_norm in _get_governed_roles(project_id)


def _should_require_doc_approval(
    project_id: str,
    scope: str,
    doc_role: str,
    auth_method: Optional[str] = None,
) -> bool:
    """Q1 Mandatory Approval Policy with Backward Compatibility Guard for unauthenticated baseline tests."""
    if not _is_governed_doc(project_id, scope, doc_role):
        return False
    policy = _get_governance_policy(project_id)
    if policy is not None:
        return bool(int(policy.get("require_doc_approval", 0)))
    if (auth_method or "").strip().lower() == "session":
        return True
    if _env_truthy("PB_REQUIRE_DOC_APPROVAL", default=False):
        return True
    if _env_truthy("PB_REQUIRE_REST_AUTH", default=False):
        return True
    return False


def _record_audit_safe(
    *,
    project_id: str,
    entity_type: str,
    entity_key: str,
    action: str,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
    source_id: str = "__default__",
    branch: str = "main",
    version: Optional[str] = None,
    status: str = "success",
    summary: str = "",
    before_state: Optional[Dict[str, Any]] = None,
    after_state: Optional[Dict[str, Any]] = None,
) -> str:
    try:
        return get_audit_hook().record_audit(
            project_id=project_id,
            entity_type=entity_type,
            entity_key=entity_key,
            action=action,
            actor_username=actor_username or "system",
            actor_role=actor_role or "system",
            actor_persona=actor_persona or "developer",
            auth_method=auth_method or "internal",
            source_id=source_id or "__default__",
            branch=branch or "main",
            version=version,
            status=status,
            summary=summary,
            before_state=before_state,
            after_state=after_state,
        )
    except Exception as exc:
        logger.debug("AuditHook record_audit failed for %s/%s: %s", project_id, entity_key, exc)
        return f"audit_err_{uuid.uuid4().hex[:12]}"


async def _notify_document_mutated(
    *,
    project_id: str,
    doc_key: str,
    source_id: str = "__default__",
    branch: str = "main",
    changed_unit_sha256s: Optional[List[str]] = None,
    reason: str = "doc_version_changed",
) -> Optional[Dict[str, Any]]:
    provider = get_learned_rules_provider()
    if provider is None:
        return None
    try:
        return await provider.handle_document_mutated(
            project_id=project_id,
            doc_key=doc_key,
            source_id=source_id,
            branch=branch,
            changed_unit_sha256s=changed_unit_sha256s,
            reason=reason,
        )
    except Exception as exc:
        logger.debug("LearnedRulesProvider.handle_document_mutated failed: %s", exc)
        return None


def _upsert_document_version_row(
    *,
    ver_id: str,
    project_id: str,
    branch: str,
    doc_key: str,
    version: str,
    parent_version: Optional[str],
    base_branch: Optional[str],
    filename: str,
    file_sha256: str,
    total_units: int,
    reused_units: int,
    new_units: int,
    deleted_units: int,
    status: str,
    created_at: int,
    source_id: str,
    scope: str,
    doc_role: str,
    title: Optional[str] = None,
    author: str = "system",
    created_by_username: str = "system",
    change_summary: str = "",
    tags_json: str = "[]",
    folder_path: str = "/",
    owner: Optional[str] = None,
    approval_status: str = "auto_approved",
    approved_by: Optional[str] = None,
    approved_at: Optional[int] = None,
    rollback_from_version: Optional[str] = None,
    content_mime: str = "text/markdown",
    raw_blob_path: Optional[str] = None,
    language: str = "en",
    translation_source_ref: Optional[str] = None,
    supersedes_doc_keys_json: str = "[]",
    archived_at: Optional[int] = None,
    updated_at: Optional[int] = None,
) -> None:
    """ANSI SQLite & PostgreSQL upsert into `document_versions` keyed by `(project_id, source_id, branch, doc_key, version)`."""
    eff_updated = updated_at if updated_at is not None else created_at
    db.execute(
        "INSERT INTO document_versions("
        "id, project_id, branch, doc_key, version, parent_version, base_branch, "
        "filename, file_sha256, total_units, reused_units, new_units, deleted_units, status, created_at, "
        "source_id, scope, doc_role, "
        "title, author, created_by_username, change_summary, tags_json, folder_path, "
        "owner, approval_status, approved_by, approved_at, rollback_from_version, "
        "content_mime, raw_blob_path, language, translation_source_ref, "
        "supersedes_doc_keys_json, archived_at, updated_at"
        ") VALUES ("
        "?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?"
        ") ON CONFLICT (project_id, source_id, branch, doc_key, version) DO UPDATE SET "
        "parent_version=excluded.parent_version, "
        "base_branch=excluded.base_branch, "
        "filename=excluded.filename, "
        "file_sha256=excluded.file_sha256, "
        "total_units=excluded.total_units, "
        "reused_units=excluded.reused_units, "
        "new_units=excluded.new_units, "
        "deleted_units=excluded.deleted_units, "
        "status=excluded.status, "
        "scope=excluded.scope, "
        "doc_role=excluded.doc_role, "
        "title=excluded.title, "
        "author=excluded.author, "
        "created_by_username=excluded.created_by_username, "
        "change_summary=excluded.change_summary, "
        "tags_json=excluded.tags_json, "
        "folder_path=excluded.folder_path, "
        "owner=excluded.owner, "
        "approval_status=excluded.approval_status, "
        "approved_by=excluded.approved_by, "
        "approved_at=excluded.approved_at, "
        "rollback_from_version=excluded.rollback_from_version, "
        "content_mime=excluded.content_mime, "
        "raw_blob_path=excluded.raw_blob_path, "
        "language=excluded.language, "
        "translation_source_ref=excluded.translation_source_ref, "
        "supersedes_doc_keys_json=excluded.supersedes_doc_keys_json, "
        "archived_at=excluded.archived_at, "
        "updated_at=excluded.updated_at",
        (
            ver_id,
            project_id,
            branch,
            doc_key,
            version,
            parent_version,
            base_branch,
            filename,
            file_sha256,
            total_units,
            reused_units,
            new_units,
            deleted_units,
            status,
            created_at,
            source_id,
            scope,
            doc_role,
            title,
            author,
            created_by_username,
            change_summary,
            tags_json,
            folder_path,
            owner,
            approval_status,
            approved_by,
            approved_at,
            rollback_from_version,
            content_mime,
            raw_blob_path,
            language,
            translation_source_ref,
            supersedes_doc_keys_json,
            archived_at,
            eff_updated,
        ),
    )


def _upsert_document_unit_row(
    *,
    unit_id: str,
    project_id: str,
    branch: str,
    doc_key: str,
    version: str,
    unit_index: int,
    unit_type: str,
    unit_title: Optional[str],
    unit_sha256: str,
    markdown_text: str,
    memory_ids_json: str,
    source_id: str,
    scope: str,
    doc_role: str,
) -> None:
    """ANSI SQLite & PostgreSQL upsert into `document_units`."""
    db.execute(
        "INSERT INTO document_units("
        "id, project_id, branch, doc_key, version, unit_index, unit_type, "
        "unit_title, unit_sha256, markdown_text, memory_ids_json, "
        "source_id, scope, doc_role"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT (id) DO UPDATE SET "
        "unit_index=excluded.unit_index, "
        "unit_type=excluded.unit_type, "
        "unit_title=excluded.unit_title, "
        "unit_sha256=excluded.unit_sha256, "
        "markdown_text=excluded.markdown_text, "
        "memory_ids_json=excluded.memory_ids_json, "
        "source_id=excluded.source_id, "
        "scope=excluded.scope, "
        "doc_role=excluded.doc_role",
        (
            unit_id,
            project_id,
            branch,
            doc_key,
            version,
            unit_index,
            unit_type,
            unit_title,
            unit_sha256,
            markdown_text,
            memory_ids_json,
            source_id,
            scope,
            doc_role,
        ),
    )


# =====================================================================
# Target Resolution & Versioning Core
# =====================================================================


def derive_doc_key(filename: str, explicit_doc_key: Optional[str] = None) -> str:
    """Derive a canonical doc_key slug from explicit_doc_key or filename stem."""
    if explicit_doc_key and str(explicit_doc_key).strip():
        slug = re.sub(r"[^a-z0-9._-]+", "_", str(explicit_doc_key).strip().lower()).strip("_")
        return slug or "document"

    stem = Path(filename or "document").stem
    stripped = re.sub(
        r"(?:[._-]+(?:v|ver|version)\d+(?:\.\d+)*|[._-]+v\d+(?:\.\d+)*)$",
        "",
        stem,
        flags=re.IGNORECASE,
    )
    target = stripped.strip() or stem.strip()
    slug = re.sub(r"[^a-z0-9_-]+", "_", target.lower()).strip("_")
    return slug or "document"


def _ctx_source_arg(eff_source: Optional[str]) -> Optional[str]:
    """Convert normalized effective source_id into `tenant_context(..., source_id=...)` arg."""
    if not eff_source or eff_source == "__default__":
        return None
    return eff_source


def _resolve_doc_target(
    project_id: str,
    branch: Optional[str] = "main",
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> Tuple[str, str, str, str, str]:
    """Resolve `(target_proj, target_branch, effective_user_id, effective_source_id, effective_scope)`."""
    raw_proj = (project_id or "default").strip() or "default"
    raw_branch = (branch or "").strip()
    eff_default_br = raw_branch or "main"
    arg_src = str(source_id).strip() or None if source_id is not None else None

    proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=eff_default_br,
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    if ":" in raw_proj and raw_branch and raw_branch != "main":
        clean_branch = raw_branch
    else:
        clean_branch = parsed_br

    clean_scope = (scope or "").strip()
    if clean_scope == "project_shared" or parsed_src == "__shared__" or arg_src == "__shared__":
        eff_source = "__shared__"
        eff_scope = "project_shared"
        effective_user_id = f"{proj}@__shared__:{clean_branch}"
    elif parsed_src and parsed_src != "__default__":
        eff_source = parsed_src
        eff_scope = "source"
        effective_user_id = f"{proj}@{eff_source}:{clean_branch}"
    else:
        eff_source = "__default__"
        eff_scope = "source"
        if ":" in raw_proj:
            effective_user_id = f"{proj}:{clean_branch}"
        else:
            effective_user_id = (
                proj if clean_branch == "main" else f"{proj}:{clean_branch}"
            )
    return proj, clean_branch, effective_user_id, eff_source, eff_scope


def _get_doc_branch_lineage(
    project_id: str,
    branch: str,
    effective_source: str = "__default__",
    max_depth: int = 8,
) -> List[str]:
    """Return branch lineage `[branch, ..., root]` scoped to project root or a sub-source."""
    if effective_source in ("__default__", "__shared__"):
        return get_memory_branch_lineage(project_id, branch, max_depth=max_depth)

    br = (branch or "").strip()
    if not br:
        return []
    lineage: List[str] = [br]
    visited = {br}
    cur = br
    while len(lineage) <= max_depth:
        if not tenant_manager._master_table_exists("master_source_branches"):
            break
        row = tenant_manager._master_fetchone(
            "SELECT base_branch FROM master_source_branches "
            "WHERE project_id=? AND source_id=? AND branch_name=?",
            (project_id, effective_source, cur),
        )
        parent = str(row["base_branch"]).strip() if row and row.get("base_branch") else None
        if not parent or parent == cur or parent in visited:
            break
        lineage.append(parent)
        visited.add(parent)
        cur = parent
    return lineage


def resolve_doc_user_id(
    project_id: str,
    branch: Optional[str] = "main",
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Resolve `(base_project, clean_branch, effective_user_id)`."""
    target_proj, target_branch, effective_user_id, _, _ = _resolve_doc_target(
        project_id,
        branch=branch,
        source_id=source_id,
        scope=scope,
    )
    return target_proj, target_branch, effective_user_id


def next_doc_version(
    project_id: str,
    branch: str,
    doc_key: str,
    base_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> str:
    """Compute the next sequential version string (v1, v2, ...) strictly scoped by `source_id`."""
    ensure_doc_versioning_tables()
    target_proj, target_branch, _, eff_source, _ = _resolve_doc_target(
        project_id,
        branch=branch,
        source_id=source_id,
        scope=scope,
    )
    ctx_src = _ctx_source_arg(eff_source)
    is_child_src = eff_source not in ("__default__", "__shared__")

    rows: List[Dict[str, Any]] = []
    if not is_child_src or tenant_manager.has_branch(target_proj, target_branch, source_id=ctx_src):
        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            rows = db.fetchall(
                "SELECT version FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=? AND doc_key=?",
                (target_proj, eff_source, target_branch, doc_key),
            )
    if not rows:
        candidate_branches: List[str] = []
        if base_branch and base_branch != target_branch:
            candidate_branches.append(base_branch)
        for b in _get_doc_branch_lineage(target_proj, target_branch, eff_source):
            if b != target_branch and b not in candidate_branches:
                candidate_branches.append(b)
        for cand_br in candidate_branches:
            if is_child_src and not tenant_manager.has_branch(target_proj, cand_br, source_id=ctx_src):
                continue
            with tenant_context(target_proj, cand_br, source_id=ctx_src):
                cand_rows = db.fetchall(
                    "SELECT version FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=? AND doc_key=?",
                    (target_proj, eff_source, cand_br, doc_key),
                )
            if cand_rows:
                rows = cand_rows
                break

    if not rows:
        return "v1"

    max_num = 0
    for r in rows:
        ver = str(r.get("version") or "")
        m = re.search(r"(\d+)", ver)
        if m:
            num = int(m.group(1))
            if num > max_num:
                max_num = num
    return f"v{max_num + 1}"


def split_markdown_sections(markdown_content: str) -> List[Dict[str, Any]]:
    """Split Markdown by #/##/### headings outside fenced code blocks into hashed section units."""
    if not markdown_content or not markdown_content.strip():
        return []

    lines = markdown_content.splitlines()
    sections: List[Tuple[str, List[str]]] = []
    current_title: Optional[str] = None
    current_lines: List[str] = []
    in_fence = False
    found_heading = False

    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            current_lines.append(line)
            continue

        if not in_fence:
            m = re.match(r"^(#{1,3})\s+(.+?)\s*$", line)
            if m:
                found_heading = True
                if current_lines and any(l.strip() for l in current_lines):
                    sections.append((current_title or "Document", current_lines))
                current_title = m.group(2).strip()
                current_lines = [line]
                continue

        current_lines.append(line)

    if current_lines and any(l.strip() for l in current_lines):
        sections.append((current_title or "Document", current_lines))

    if not found_heading:
        clean_full = markdown_content.strip()
        if not clean_full:
            return []
        return [
            {
                "unit_index": 0,
                "unit_type": "section",
                "unit_title": "Document",
                "unit_sha256": hashlib.sha256(clean_full.encode("utf-8")).hexdigest(),
                "markdown_text": clean_full,
            }
        ]

    units: List[Dict[str, Any]] = []
    for title, sec_lines in sections:
        sec_text = "\n".join(sec_lines).strip()
        if not sec_text:
            continue
        units.append(
            {
                "unit_index": len(units),
                "unit_type": "section",
                "unit_title": title,
                "unit_sha256": hashlib.sha256(sec_text.encode("utf-8")).hexdigest(),
                "markdown_text": sec_text,
            }
        )
    return units


def _format_csv_to_markdown(raw_bytes: bytes) -> str:
    text = raw_bytes.decode("utf-8", errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows = [row for row in reader if row and any(cell.strip() for cell in row)]
    if not rows:
        return "_Empty CSV Document_\n"

    col_count = max(len(r) for r in rows)

    def clean_cell(val: str) -> str:
        return val.replace("|", "\\|").replace("\n", " ").strip()

    lines = []
    header = [clean_cell(rows[0][i]) if i < len(rows[0]) else "" for i in range(col_count)]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join(["---"] * col_count) + " |")
    for r in rows[1:]:
        row_cells = [clean_cell(r[i]) if i < len(r) else "" for i in range(col_count)]
        lines.append("| " + " | ".join(row_cells) + " |")
    return "\n".join(lines) + "\n"


async def extract_raw_units(filename: str, file_bytes: bytes) -> List[Dict[str, Any]]:
    """
    Extract content-addressed candidate units WITHOUT eagerly running OCR.

    Each returned item contains:
      - unit_index: int
      - unit_type: str ("page" | "slide" | "sheet" | "section" | "image")
      - unit_title: str
      - unit_sha256: str (always computed server-side)
      - pre_extracted_text: Optional[str]
      - parse_fn: Optional[Callable[[], Awaitable[str]]]
    """
    ext = Path(filename or "").suffix.lower()

    if ext in TEXT_DOC_EXTENSIONS:
        text = file_bytes.decode("utf-8", errors="replace")
        return [
            {
                "unit_index": u["unit_index"],
                "unit_type": u["unit_type"],
                "unit_title": u["unit_title"],
                "unit_sha256": u["unit_sha256"],
                "pre_extracted_text": u["markdown_text"],
                "parse_fn": None,
            }
            for u in split_markdown_sections(text)
        ]

    if ext == ".csv":
        unit_sha = hashlib.sha256(file_bytes).hexdigest()

        async def _parse_csv() -> str:
            return _format_csv_to_markdown(file_bytes)

        return [
            {
                "unit_index": 0,
                "unit_type": "sheet",
                "unit_title": Path(filename).stem or "CSV",
                "unit_sha256": unit_sha,
                "pre_extracted_text": None,
                "parse_fn": _parse_csv,
            }
        ]

    if ext == ".docx":
        md = await doc_parser.docx_to_markdown(file_bytes)
        return [
            {
                "unit_index": u["unit_index"],
                "unit_type": u["unit_type"],
                "unit_title": u["unit_title"],
                "unit_sha256": u["unit_sha256"],
                "pre_extracted_text": u["markdown_text"],
                "parse_fn": None,
            }
            for u in split_markdown_sections(md)
        ]

    if ext in (".xlsx", ".xls"):
        try:
            sheets = await asyncio.to_thread(doc_parser.inspect_excel_sheets_raw, file_bytes)
            units: List[Dict[str, Any]] = []
            for s in sheets:
                sheet_name = s["unit_title"]
                raw_rows = s["raw_rows"]

                async def _parse_sheet(sn=sheet_name, rr=raw_rows) -> str:
                    return doc_parser.format_excel_sheet_markdown(sn, rr)

                units.append(
                    {
                        "unit_index": s["unit_index"],
                        "unit_type": "sheet",
                        "unit_title": sheet_name,
                        "unit_sha256": s["unit_sha256"],
                        "pre_extracted_text": None,
                        "parse_fn": _parse_sheet,
                    }
                )
            return units
        except Exception as e:
            logger.debug("inspect_excel_sheets_raw failed for %s (%s); falling back to parse_document", filename, e)
            md = await doc_parser.parse_document(filename, file_bytes)
            return [
                {
                    "unit_index": u["unit_index"],
                    "unit_type": u["unit_type"],
                    "unit_title": u["unit_title"],
                    "unit_sha256": u["unit_sha256"],
                    "pre_extracted_text": u["markdown_text"],
                    "parse_fn": None,
                }
                for u in split_markdown_sections(md)
            ]

    if ext == ".pptx":
        try:
            slides = await asyncio.to_thread(doc_parser.inspect_pptx_slides_pre_ocr, file_bytes)
            units = []
            for s in slides:
                async def _parse_slide(slide_info=s) -> str:
                    return await doc_parser.parse_pptx_slide_markdown(slide_info)

                units.append(
                    {
                        "unit_index": s["unit_index"],
                        "unit_type": "slide",
                        "unit_title": s["unit_title"],
                        "unit_sha256": s["unit_sha256"],
                        "pre_extracted_text": None,
                        "parse_fn": _parse_slide,
                    }
                )
            return units
        except Exception as e:
            logger.debug("inspect_pptx_slides_pre_ocr failed for %s (%s); falling back to parse_document", filename, e)
            md = await doc_parser.parse_document(filename, file_bytes)
            return [
                {
                    "unit_index": u["unit_index"],
                    "unit_type": u["unit_type"],
                    "unit_title": u["unit_title"],
                    "unit_sha256": u["unit_sha256"],
                    "pre_extracted_text": u["markdown_text"],
                    "parse_fn": None,
                }
                for u in split_markdown_sections(md)
            ]

    if ext == ".pdf":
        try:
            pages = await asyncio.to_thread(doc_parser.inspect_pdf_pages_pre_ocr, file_bytes)
            if pages:
                units = []
                for p in pages:
                    page_idx = p["page_index"]

                    async def _parse_page(idx=page_idx) -> str:
                        return await doc_parser.parse_pdf_page_markdown(file_bytes, idx)

                    units.append(
                        {
                            "unit_index": page_idx,
                            "unit_type": "page",
                            "unit_title": p["unit_title"],
                            "unit_sha256": p["unit_sha256"],
                            "pre_extracted_text": None,
                            "parse_fn": _parse_page,
                        }
                    )
                return units
        except Exception as e:
            logger.debug("inspect_pdf_pages_pre_ocr failed for %s (%s); falling back to parse_document", filename, e)

        md = await doc_parser.parse_document(filename, file_bytes)
        return [
            {
                "unit_index": u["unit_index"],
                "unit_type": u["unit_type"],
                "unit_title": u["unit_title"],
                "unit_sha256": u["unit_sha256"],
                "pre_extracted_text": u["markdown_text"],
                "parse_fn": None,
            }
            for u in split_markdown_sections(md)
        ]

    if ext in IMAGE_EXTENSIONS:
        img_name = Path(filename).name
        mime_type, _ = mimetypes.guess_type(img_name)
        mime_type = mime_type or "image/png"
        unit_sha = hashlib.sha256(file_bytes).hexdigest()

        async def _parse_image() -> str:
            try:
                ocr_res = await doc_parser.call_ocr_if_available(file_bytes, mime_type)
                if ocr_res and ocr_res.strip() and ocr_res.strip() != "![Image]":
                    return f"# Image: {img_name}\n\n{ocr_res.strip()}\n"
            except Exception as exc:
                logger.debug("Image OCR extraction failed for %s: %s", img_name, exc)
            return f"# Image: {img_name}\n\n![{img_name}]({img_name})\n"

        return [
            {
                "unit_index": 0,
                "unit_type": "image",
                "unit_title": img_name,
                "unit_sha256": unit_sha,
                "pre_extracted_text": None,
                "parse_fn": _parse_image,
            }
        ]

    # Generic text fallback
    text = file_bytes.decode("utf-8", errors="replace")
    return [
        {
            "unit_index": u["unit_index"],
            "unit_type": u["unit_type"],
            "unit_title": u["unit_title"],
            "unit_sha256": u["unit_sha256"],
            "pre_extracted_text": u["markdown_text"],
            "parse_fn": None,
        }
        for u in split_markdown_sections(text)
    ]


async def clone_memory_with_vectors(
    old_memory_id: str,
    target_user_id: str,
    new_meta: Dict[str, Any],
    source_project_id: Optional[str] = None,
    source_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
    doc_role: Optional[str] = None,
) -> Optional[str]:
    """Clone an existing memory row and all its vectors with ZERO LLM/embedding calls."""
    if source_project_id is not None:
        src_proj, inf_src_src, inf_src_br = parse_tenant_spec(
            source_project_id,
            default_branch=source_branch or _effective_root_branch(),
            default_source=source_id,
        )
        src_br = (source_branch or inf_src_br or _effective_root_branch()).strip() or _effective_root_branch()
        src_ctx = _ctx_source_arg(inf_src_src)
        with tenant_context(src_proj, src_br, source_id=src_ctx):
            old = q.get_mem(old_memory_id)
            if not old:
                return None
            vectors = await vector_store.getVectorsById(old_memory_id)
    else:
        with tenant_context(None):
            old = q.get_mem(old_memory_id)
            if not old:
                return None
            hint = tenant_manager.lookup_memory_hint(old_memory_id)
            hint_src = tenant_manager.lookup_memory_source_hint(old_memory_id)
            if hint is not None:
                with tenant_context(hint[0], hint[1], source_id=hint_src):
                    vectors = await vector_store.getVectorsById(old_memory_id)
            else:
                vectors = await vector_store.getVectorsById(old_memory_id)

    eff_uid = target_user_id or old.get("user_id") or "anonymous"
    target_proj, inf_tgt_src, target_br = parse_tenant_spec(
        eff_uid,
        default_branch=_effective_root_branch(),
        default_source=source_id,
    )
    if isinstance(new_meta, dict) and new_meta.get("project_id"):
        target_proj = parse_tenant_spec(str(new_meta["project_id"]))[0]
        if new_meta.get("branch"):
            target_br = str(new_meta["branch"]).strip() or target_br

    meta_src = new_meta.get("source_id") if isinstance(new_meta, dict) else None
    meta_scope = new_meta.get("scope") if isinstance(new_meta, dict) else None
    meta_role = new_meta.get("doc_role") if isinstance(new_meta, dict) else None

    tgt_eff_src = (
        str(meta_src).strip()
        if meta_src is not None and str(meta_src).strip()
        else (inf_tgt_src or (old.get("source_id") if old.get("source_id") else "__default__"))
    )
    tgt_eff_scope = (
        str(meta_scope).strip()
        if meta_scope is not None and str(meta_scope).strip()
        else (
            "project_shared"
            if (tgt_eff_src == "__shared__" or scope == "project_shared")
            else (str(old.get("scope") or "").strip() or "source")
        )
    )
    if tgt_eff_scope == "project_shared":
        tgt_eff_src = "__shared__"
    tgt_eff_role = (
        str(meta_role).strip()
        if meta_role is not None and str(meta_role).strip()
        else (
            str(doc_role).strip()
            if doc_role is not None and str(doc_role).strip()
            else (str(old.get("doc_role") or "").strip() or "general")
        )
    )
    tgt_ctx = _ctx_source_arg(tgt_eff_src)

    now_ms = int(time.time() * 1000)

    merged_meta: Dict[str, Any] = {}
    raw_old_meta = old.get("meta")
    if isinstance(raw_old_meta, str):
        try:
            parsed_old = json.loads(raw_old_meta)
            if isinstance(parsed_old, dict):
                merged_meta.update(parsed_old)
        except Exception:
            pass
    elif isinstance(raw_old_meta, dict):
        merged_meta.update(raw_old_meta)
    merged_meta.update(new_meta)

    new_id = str(uuid.uuid4())
    with tenant_context(target_proj, target_br, source_id=tgt_ctx):
        if target_user_id:
            db.execute(
                "INSERT INTO users(user_id, summary, reflection_count, created_at, updated_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT (user_id) DO NOTHING",
                (target_user_id, "User profile initializing...", 0, now_ms, now_ms),
            )
            db.commit()

        q.ins_mem(
            id=new_id,
            user_id=eff_uid,
            segment=old.get("segment", 0),
            content=old.get("content"),
            simhash=old.get("simhash"),
            primary_sector=old.get("primary_sector"),
            tags=old.get("tags"),
            meta=json.dumps(merged_meta),
            created_at=now_ms,
            updated_at=now_ms,
            last_seen_at=now_ms,
            salience=old.get("salience", 1.0),
            decay_lambda=old.get("decay_lambda", 0.02),
            version=old.get("version", 1),
            mean_dim=old.get("mean_dim"),
            mean_vec=old.get("mean_vec"),
            compressed_vec=old.get("compressed_vec"),
            feedback_score=old.get("feedback_score", 0),
        )
        db.execute(
            "UPDATE memories SET source_id=?, scope=?, doc_role=? WHERE id=?",
            (tgt_eff_src, tgt_eff_scope, tgt_eff_role, new_id),
        )
        db.commit()

        for vr in vectors:
            await vector_store.storeVector(new_id, vr.sector, vr.vector, vr.dim, eff_uid)
        tenant_manager.remember_memory_id(
            new_id, target_proj, target_br, source_id=tgt_ctx
        )

    return new_id


async def _finalize_ingested_memory(
    mid: str,
    target_proj: str,
    target_branch: str,
    effective_user_id: str,
    effective_source: str,
    effective_scope: str,
    doc_role: str,
) -> None:
    """Ensure ingested memory resides in target source schema and records source_id/scope/doc_role."""
    ctx_src = _ctx_source_arg(effective_source)
    with tenant_context(target_proj, target_branch, source_id=ctx_src):
        existing_row = q.get_mem(mid)

    if existing_row is None and effective_source not in ("__default__", "__shared__"):
        with tenant_context(target_proj, target_branch, source_id="__default__"):
            src_row = q.get_mem(mid)
            if src_row is not None:
                vecs = await vector_store.getVectorsById(mid)
                wps = db.fetchall(
                    "SELECT * FROM waypoints WHERE src_id=? OR dst_id=?",
                    (mid, mid),
                )
                user_row = db.fetchone(
                    "SELECT * FROM users WHERE user_id=?",
                    (effective_user_id,),
                )
                await vector_store.deleteVectors(mid)
                q.del_mem(mid)
            else:
                vecs = []
                wps = []
                user_row = None

        if src_row is not None:
            with tenant_context(target_proj, target_branch, source_id=ctx_src):
                if user_row is not None:
                    db.execute(
                        "INSERT INTO users(user_id, summary, reflection_count, created_at, updated_at) "
                        "VALUES (?,?,?,?,?) ON CONFLICT (user_id) DO NOTHING",
                        (
                            user_row.get("user_id") or effective_user_id,
                            user_row.get("summary") or "User profile initializing...",
                            user_row.get("reflection_count", 0),
                            user_row.get("created_at") or int(time.time() * 1000),
                            user_row.get("updated_at") or int(time.time() * 1000),
                        ),
                    )
                elif effective_user_id:
                    now_ms = int(time.time() * 1000)
                    db.execute(
                        "INSERT INTO users(user_id, summary, reflection_count, created_at, updated_at) "
                        "VALUES (?,?,?,?,?) ON CONFLICT (user_id) DO NOTHING",
                        (effective_user_id, "User profile initializing...", 0, now_ms, now_ms),
                    )
                q.ins_mem(
                    id=src_row["id"],
                    user_id=src_row.get("user_id") or effective_user_id,
                    segment=src_row.get("segment", 0),
                    content=src_row.get("content"),
                    simhash=src_row.get("simhash"),
                    primary_sector=src_row.get("primary_sector"),
                    tags=src_row.get("tags"),
                    meta=src_row.get("meta"),
                    created_at=src_row.get("created_at"),
                    updated_at=src_row.get("updated_at"),
                    last_seen_at=src_row.get("last_seen_at"),
                    salience=src_row.get("salience", 1.0),
                    decay_lambda=src_row.get("decay_lambda", 0.02),
                    version=src_row.get("version", 1),
                    mean_dim=src_row.get("mean_dim"),
                    mean_vec=src_row.get("mean_vec"),
                    compressed_vec=src_row.get("compressed_vec"),
                    feedback_score=src_row.get("feedback_score", 0),
                )
                for vr in vecs:
                    await vector_store.storeVector(
                        mid, vr.sector, vr.vector, vr.dim, effective_user_id
                    )
                for wp in wps:
                    db.execute(
                        "INSERT INTO waypoints(src_id, dst_id, dst_sector, user_id, weight, created_at, updated_at) "
                        "VALUES (?,?,?,?,?,?,?) ON CONFLICT (src_id, dst_id) DO NOTHING",
                        (
                            wp.get("src_id"),
                            wp.get("dst_id"),
                            wp.get("dst_sector"),
                            wp.get("user_id") or effective_user_id,
                            wp.get("weight", 1.0),
                            wp.get("created_at"),
                            wp.get("updated_at"),
                        ),
                    )
                db.commit()

    with tenant_context(target_proj, target_branch, source_id=ctx_src):
        db.execute(
            "UPDATE memories SET source_id=?, scope=?, doc_role=? WHERE id=?",
            (effective_source, effective_scope, doc_role, mid),
        )
        db.commit()
    tenant_manager.remember_memory_id(
        mid, target_proj, target_branch, source_id=ctx_src
    )


def _resolve_parent_version(
    project_id: str,
    branch: str,
    doc_key: str,
    base_version: Optional[str] = None,
    base_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve `(parent_version, parent_branch)` for delta reuse, strictly filtered by `source_id`."""
    target_proj, target_branch, _, eff_source, _ = _resolve_doc_target(
        project_id,
        branch=branch,
        source_id=source_id,
        scope=scope,
    )
    ctx_src = _ctx_source_arg(eff_source)
    is_child_src = eff_source not in ("__default__", "__shared__")
    lineage = _get_doc_branch_lineage(target_proj, target_branch, eff_source)
    search_branches: List[str] = []
    if base_version:
        if base_branch:
            search_branches.append(base_branch)
        if target_branch not in search_branches:
            search_branches.append(target_branch)
        for b in lineage:
            if b not in search_branches:
                search_branches.append(b)
        for b in search_branches:
            if is_child_src and not tenant_manager.has_branch(target_proj, b, source_id=ctx_src):
                continue
            with tenant_context(target_proj, b, source_id=ctx_src):
                row = db.fetchone(
                    "SELECT version, branch FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=? AND doc_key=? AND version=? "
                    "ORDER BY created_at DESC LIMIT 1",
                    (target_proj, eff_source, b, doc_key, base_version),
                )
            if row:
                return row["version"], row["branch"]
        return base_version, (base_branch or target_branch)

    # No explicit base_version: check active version on target branch first
    if not is_child_src or tenant_manager.has_branch(target_proj, target_branch, source_id=ctx_src):
        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            row = db.fetchone(
                "SELECT version, branch FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=? AND doc_key=? AND status='active' "
                "ORDER BY created_at DESC LIMIT 1",
                (target_proj, eff_source, target_branch, doc_key),
            )
        if row:
            return row["version"], row["branch"]

    # Then check explicit base_branch and registered branch lineage
    fallback_branches: List[str] = []
    if base_branch and base_branch != target_branch:
        fallback_branches.append(base_branch)
    for b in lineage:
        if b != target_branch and b not in fallback_branches:
            fallback_branches.append(b)

    for b in fallback_branches:
        if is_child_src and not tenant_manager.has_branch(target_proj, b, source_id=ctx_src):
            continue
        with tenant_context(target_proj, b, source_id=ctx_src):
            row = db.fetchone(
                "SELECT version, branch FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=? AND doc_key=? AND status='active' "
                "ORDER BY created_at DESC LIMIT 1",
                (target_proj, eff_source, b, doc_key),
            )
        if row:
            return row["version"], row["branch"]

    return None, None


def lookup_parent_units_by_hash(
    project_id: str,
    branch: str,
    doc_key: str,
    base_version: Optional[str] = None,
    base_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Dict[str, List[Dict[str, Any]]]]:
    """
    Look up parent version's units keyed by unit_sha256 (FIFO queue per hash).
    Strictly scoped by `source_id`.
    """
    ensure_doc_versioning_tables()
    target_proj, target_branch, _, eff_source, _ = _resolve_doc_target(
        project_id,
        branch=branch,
        source_id=source_id,
        scope=scope,
    )
    ctx_src = _ctx_source_arg(eff_source)
    parent_version, parent_branch = _resolve_parent_version(
        project_id=target_proj,
        branch=target_branch,
        doc_key=doc_key,
        base_version=base_version,
        base_branch=base_branch,
        source_id=eff_source,
        scope=scope,
    )
    by_hash: Dict[str, List[Dict[str, Any]]] = {}
    if parent_version and parent_branch:
        with tenant_context(target_proj, parent_branch, source_id=ctx_src):
            rows = db.fetchall(
                "SELECT * FROM document_units "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=? AND doc_key=? AND version=? "
                "ORDER BY unit_index ASC",
                (target_proj, eff_source, parent_branch, doc_key, parent_version),
            )
        for r in rows:
            by_hash.setdefault(r["unit_sha256"], []).append(dict(r))
    return parent_version, parent_branch, by_hash


async def _embed_unit_text(
    *,
    unit_md: str,
    unit_index: int,
    unit_title: str,
    unit_type: str,
    filename: str,
    file_sha256: str,
    doc_key: str,
    doc_version: str,
    target_proj: str,
    target_branch: str,
    effective_user_id: str,
    effective_source: str,
    effective_scope: str,
    eff_doc_role: str,
    tag_json: str,
    author: Optional[str] = None,
    title: Optional[str] = None,
) -> List[str]:
    """Chunk and embed a single unit into HSG memory and finalize tenant metadata."""
    clean_md = (unit_md or "").strip()
    if not clean_md:
        return []
    eff_title = (title or "").strip() or filename or doc_key
    header_parts: List[str] = []
    if filename:
        header_parts.append(f"File: {filename}")
    if eff_title and eff_title != filename:
        header_parts.append(f"Doc: {eff_title}")
    elif doc_key:
        header_parts.append(f"Doc: {doc_key}")
    if unit_title:
        header_parts.append(f"Section: {unit_title}")
    header_prefix = ("[" + " | ".join(header_parts) + "]\n") if header_parts else ""

    unit_chunks = chunk_text(clean_md, ovr=0.1)
    unit_mids: List[str] = []
    for c_idx, c in enumerate(unit_chunks):
        raw_chunk = (c.get("text") or "").strip()
        if not raw_chunk:
            continue
        c_text = (
            raw_chunk
            if (not header_prefix or raw_chunk.startswith("[File:"))
            else f"{header_prefix}{raw_chunk}"
        )
        unit_meta: Dict[str, Any] = {
            "source": "document_versioning",
            "filename": filename,
            "title": eff_title,
            "sha256": file_sha256,
            "doc_key": doc_key,
            "doc_version": doc_version,
            "unit_index": unit_index,
            "unit_title": unit_title,
            "unit_type": unit_type,
            "chunk_index": c_idx,
            "project_id": target_proj,
            "branch": target_branch,
            "source_id": effective_source,
            "scope": effective_scope,
            "doc_role": eff_doc_role,
            "doc_group": resolve_doc_group(eff_doc_role),
        }
        if author:
            unit_meta["author"] = author
        res_mem = await _hsg_mod.add_hsg_memory(
            content=c_text,
            tags=tag_json,
            metadata=unit_meta,
            user_id=effective_user_id,
        )
        mid = res_mem.get("id")
        if mid:
            await _finalize_ingested_memory(
                mid,
                target_proj,
                target_branch,
                effective_user_id,
                effective_source,
                effective_scope,
                eff_doc_role,
            )
            unit_mids.append(mid)
    return unit_mids


# =====================================================================
# Versioned Document Ingestion (DMS v2)
# =====================================================================


async def ingest_document_versioned(
    filename: str,
    file_bytes: Optional[bytes] = None,
    markdown_content: Optional[str] = None,
    chunks: Optional[List[Dict[str, Any]]] = None,
    precomputed_units: Optional[List[Dict[str, Any]]] = None,
    project_id: str = "default",
    branch: str = "main",
    author: Optional[str] = None,
    tags: Optional[List[str]] = None,
    doc_key: Optional[str] = None,
    doc_version: Optional[str] = None,
    base_version: Optional[str] = None,
    base_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    scope: str = "source",
    doc_role: str = "general",
    # --- v3.1.0 DMS v2 parameters ---
    initial_status: Optional[str] = None,
    expected_parent_version: Optional[str] = None,
    created_by_username: Optional[str] = None,
    change_summary: str = "",
    title: Optional[str] = None,
    folder_path: str = "/",
    owner: Optional[str] = None,
    language: str = "en",
    translation_source_ref: Optional[str] = None,
    supersedes_doc_keys: Optional[List[str]] = None,
    content_mime: Optional[str] = None,
    auth_method: Optional[str] = None,
    actor_role: str = "system",
    actor_persona: str = "developer",
    rollback_from_version: Optional[str] = None,
    strict_doc_role: bool = False,
    strict_folder_path: bool = False,
) -> Dict[str, Any]:
    """
    Versioned document ingestion with Pre-OCR & Pre-Embedding Unit Delta Engine (DMS v2).

    - Enforces per-(project_id, source_id, branch, doc_key) lock, strict version
      immutability (409 `ConflictError`), optimistic locking (`expected_parent_version`),
      and server-side `unit_sha256` calculation.
    - Supports strict draft isolation (`initial_status='draft'` or Q1 `require_doc_approval`):
      defers HSG embedding/vectors and does NOT supersede current active version until
      `activate_document_version()` is called on publish.
    - Stores raw uploaded file bytes in project-jailed `.projectbrain/doc_blobs/` when
      `PB_STORE_RAW_DOC_BLOBS` is enabled and within `PB_MAX_PROJECT_BLOB_MB`.
    """
    ensure_doc_versioning_tables()
    (
        target_proj,
        target_branch,
        effective_user_id,
        effective_source,
        effective_scope,
    ) = _resolve_doc_target(
        project_id,
        branch=branch,
        source_id=source_id,
        scope=scope,
    )
    eff_doc_role = _normalize_doc_role_compat(doc_role, strict=strict_doc_role)
    ctx_src = _ctx_source_arg(effective_source)
    is_child_src = effective_source not in ("__default__", "__shared__")
    d_key = derive_doc_key(filename, doc_key)

    eff_actor = (created_by_username or author or "system").strip() or "system"
    eff_author = (author or eff_actor).strip() or "system"
    eff_title = (title or "").strip() or Path(filename or d_key).stem or d_key
    eff_folder = normalize_virtual_folder_path(folder_path, strict=strict_folder_path)
    eff_lang = (language or "en").strip().lower() or "en"
    eff_trans_ref = (str(translation_source_ref).strip() or None) if translation_source_ref else None
    eff_supersedes = [str(k).strip() for k in (supersedes_doc_keys or []) if str(k).strip()]
    eff_mime = (
        (content_mime or "").strip()
        or (mimetypes.guess_type(filename or "")[0] if filename else None)
        or "text/markdown"
    )

    # Determine draft vs immediate activation
    if initial_status is not None and str(initial_status).strip():
        is_draft = str(initial_status).strip().lower() == "draft"
    else:
        is_draft = _should_require_doc_approval(
            target_proj, effective_scope, eff_doc_role, auth_method=auth_method
        )

    async with _async_doc_lock(target_proj, effective_source, target_branch, d_key):
        parent_version, parent_branch, parent_by_hash = lookup_parent_units_by_hash(
            project_id=target_proj,
            branch=target_branch,
            doc_key=d_key,
            base_version=base_version,
            base_branch=base_branch,
            source_id=effective_source,
            scope=effective_scope,
        )

        # Optimistic locking check (`expected_parent_version`)
        if expected_parent_version is not None:
            exp_pv = str(expected_parent_version).strip()
            actual_pv = parent_version or ""
            if exp_pv != actual_pv:
                raise ConflictError(
                    f"Optimistic lock failed for '{d_key}': expected parent version "
                    f"'{exp_pv or '(none)'}', found '{actual_pv or '(none)'}'",
                    code="parent_version_mismatch",
                    metadata={
                        "project_id": target_proj,
                        "source_id": effective_source,
                        "branch": target_branch,
                        "doc_key": d_key,
                        "expected_parent_version": exp_pv or None,
                        "actual_parent_version": parent_version,
                    },
                )

        effective_base_branch = base_branch or (
            parent_branch if (parent_branch and parent_branch != target_branch) else None
        )
        d_ver = (
            doc_version.strip()
            if (doc_version and str(doc_version).strip())
            else next_doc_version(
                target_proj,
                target_branch,
                d_key,
                base_branch=effective_base_branch,
                source_id=effective_source,
                scope=effective_scope,
            )
        )

        # Strict version immutability check BEFORE provisioning/mutating anything
        if not is_child_src or tenant_manager.has_branch(target_proj, target_branch, source_id=ctx_src):
            with tenant_context(target_proj, target_branch, source_id=ctx_src):
                existing_ver = db.fetchone(
                    "SELECT id, status FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND version=?",
                    (target_proj, effective_source, target_branch, d_key, d_ver),
                )
            if existing_ver:
                raise ConflictError(
                    f"Document '{d_key}' version '{d_ver}' already exists on branch "
                    f"'{target_branch}' (source '{effective_source}')",
                    code="version_exists",
                    metadata={
                        "project_id": target_proj,
                        "source_id": effective_source,
                        "branch": target_branch,
                        "doc_key": d_key,
                        "version": d_ver,
                        "existing_status": existing_ver.get("status"),
                    },
                )

        has_explicit_base = bool(
            effective_base_branch and effective_base_branch != target_branch
        )
        if is_child_src:
            if tenant_manager.get_project_source(target_proj, effective_source) is None:
                tenant_manager.register_project_source(
                    target_proj,
                    effective_source,
                    root_branch=_effective_root_branch(),
                )
            proj_meta = tenant_manager.ensure_source_branch_schema(
                target_proj,
                effective_source,
                target_branch,
                base_branch=effective_base_branch or _effective_root_branch(),
                author=eff_author,
                has_doc=True,
            )
        else:
            proj_meta = tenant_manager.ensure_branch_schema(
                target_proj,
                target_branch,
                base_branch=effective_base_branch or _effective_root_branch(),
                author=eff_author,
                has_doc=True,
                record_lineage=has_explicit_base,
                preserve_existing_base=not has_explicit_base,
            )

        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            ensure_doc_versioning_tables()

        # Build raw candidate units — ALWAYS compute unit_sha256 server-side!
        raw_units: List[Dict[str, Any]] = []
        if precomputed_units is not None:
            for idx, pu in enumerate(precomputed_units):
                md_txt = str(pu.get("markdown_text") or "")
                # Always compute SHA-256 server-side (never trust client-supplied hash)
                sha = hashlib.sha256(md_txt.encode("utf-8")).hexdigest()
                raw_units.append(
                    {
                        "unit_index": pu.get("unit_index", idx),
                        "unit_type": pu.get("unit_type", "section"),
                        "unit_title": pu.get("unit_title") or f"Unit {idx + 1}",
                        "unit_sha256": sha,
                        "pre_extracted_text": md_txt,
                        "parse_fn": None,
                    }
                )
        elif file_bytes is not None:
            raw_units = await extract_raw_units(filename, file_bytes)
        elif markdown_content is not None:
            raw_units = [
                {
                    "unit_index": u["unit_index"],
                    "unit_type": u["unit_type"],
                    "unit_title": u["unit_title"],
                    "unit_sha256": u["unit_sha256"],
                    "pre_extracted_text": u["markdown_text"],
                    "parse_fn": None,
                }
                for u in split_markdown_sections(markdown_content)
            ]

        # Collect all parent memory IDs & parent unit hashes for cleanup and staleness notifications
        all_parent_memory_ids: List[str] = []
        parent_unit_hashes: Set[str] = set()
        for u_sha_key, unit_list in parent_by_hash.items():
            parent_unit_hashes.add(u_sha_key)
            for pu in unit_list:
                for m in _parse_json_list(pu.get("memory_ids_json")):
                    if m:
                        all_parent_memory_ids.append(str(m))

        # Plan reuse vs cache-miss BEFORE mutating any memories
        planned_units: List[Dict[str, Any]] = []
        reused_units = 0
        new_units = 0

        for idx, u in enumerate(raw_units):
            u_sha = u["unit_sha256"]
            matched_parent: Optional[Dict[str, Any]] = None
            if u_sha in parent_by_hash and parent_by_hash[u_sha]:
                matched_parent = parent_by_hash[u_sha].pop(0)

            if matched_parent is not None:
                reused_units += 1
                unit_md = matched_parent.get("markdown_text") or ""
                parent_mids = [
                    str(m) for m in _parse_json_list(matched_parent.get("memory_ids_json")) if m
                ]
                planned_units.append(
                    {
                        "unit_index": idx,
                        "unit_type": u.get("unit_type") or matched_parent.get("unit_type") or "section",
                        "unit_title": u.get("unit_title") or matched_parent.get("unit_title") or f"Unit {idx + 1}",
                        "unit_sha256": u_sha,
                        "markdown_text": unit_md,
                        "reused": True,
                        "parent_memory_ids": parent_mids,
                        "memory_ids": [],
                    }
                )
            else:
                new_units += 1
                if u.get("pre_extracted_text") is not None:
                    unit_md = str(u["pre_extracted_text"])
                elif u.get("parse_fn") is not None:
                    parsed = u["parse_fn"]()
                    unit_md = await parsed if inspect.isawaitable(parsed) else str(parsed)
                else:
                    unit_md = str(u.get("markdown_text") or "")

                planned_units.append(
                    {
                        "unit_index": idx,
                        "unit_type": u.get("unit_type") or "section",
                        "unit_title": u.get("unit_title") or f"Unit {idx + 1}",
                        "unit_sha256": u_sha,
                        "markdown_text": unit_md,
                        "reused": False,
                        "parent_memory_ids": [],
                        "memory_ids": [],
                    }
                )

        deleted_units = sum(len(rem) for rem in parent_by_hash.values())
        total_units = len(planned_units)

        full_markdown = "\n\n".join(
            p["markdown_text"].strip()
            for p in planned_units
            if p.get("markdown_text") and str(p["markdown_text"]).strip()
        )
        if not full_markdown.strip() and markdown_content and markdown_content.strip():
            full_markdown = markdown_content.strip()

        if not full_markdown.strip() and not chunks and file_bytes is not None:
            raise ValueError("Document content is empty or could not be parsed.")

        if file_bytes is not None:
            file_sha256 = hashlib.sha256(file_bytes).hexdigest()
        elif markdown_content is not None:
            file_sha256 = hashlib.sha256(markdown_content.encode("utf-8")).hexdigest()
        else:
            file_sha256 = hashlib.sha256(full_markdown.encode("utf-8")).hexdigest()

        # Q2 Local Blob Storage (project-jailed + quota checked)
        raw_blob_path: Optional[str] = None
        if file_bytes is not None:
            raw_blob_path = _save_raw_doc_blob(
                target_proj, d_key, d_ver, filename, file_bytes, file_sha256
            )

        tag_list = list(tags) if tags else ["document"]
        if "document" not in tag_list:
            tag_list.append("document")
        tag_json = json.dumps(tag_list)

        all_memory_ids: List[str] = []
        row_status = "draft" if is_draft else "active"
        row_approval_status = "draft" if is_draft else "auto_approved"

        if not is_draft:
            # Step 1: Clone vectors of reused units FIRST (before deleting parent memories)
            units_needing_embed: List[Dict[str, Any]] = []
            for p in planned_units:
                if p["reused"]:
                    cloned_ids: List[str] = []
                    for old_mid in p["parent_memory_ids"]:
                        new_meta = {
                            "source": "document_versioning",
                            "filename": filename,
                            "doc_key": d_key,
                            "doc_version": d_ver,
                            "unit_index": p["unit_index"],
                            "unit_title": p["unit_title"],
                            "unit_type": p["unit_type"],
                            "project_id": target_proj,
                            "branch": target_branch,
                            "source_id": effective_source,
                            "scope": effective_scope,
                            "doc_role": eff_doc_role,
                            "reused_from_version": parent_version,
                            "reused_from_branch": parent_branch,
                        }
                        if eff_author:
                            new_meta["author"] = eff_author
                        cloned_id = await clone_memory_with_vectors(
                            old_mid,
                            effective_user_id,
                            new_meta,
                            source_project_id=target_proj,
                            source_branch=parent_branch,
                            source_id=ctx_src,
                            scope=effective_scope,
                            doc_role=eff_doc_role,
                        )
                        if cloned_id:
                            cloned_ids.append(cloned_id)
                    if cloned_ids:
                        p["memory_ids"] = cloned_ids
                        all_memory_ids.extend(cloned_ids)
                    elif p["markdown_text"].strip():
                        units_needing_embed.append(p)
                else:
                    units_needing_embed.append(p)

            # Step 2: Superseding & Branch Isolation
            same_branch_update = bool(parent_version and parent_branch == target_branch)
            cross_branch_update = bool(
                (parent_branch and parent_branch != target_branch)
                or (base_branch and base_branch != target_branch)
            )
            now_sup_ms = int(time.time() * 1000)

            if same_branch_update:
                with tenant_context(target_proj, target_branch, source_id=ctx_src):
                    for old_mid in all_parent_memory_ids:
                        await vector_store.deleteVectors(old_mid)
                        q.del_mem(old_mid)
                    db.execute(
                        "UPDATE document_versions SET status='superseded', updated_at=? "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND status='active'",
                        (now_sup_ms, target_proj, effective_source, target_branch, d_key),
                    )
                    db.commit()
                _delete_doc_fts_safe(target_proj, target_branch, effective_source, d_key)
            elif cross_branch_update:
                if not is_child_src:
                    if base_branch and base_branch != target_branch:
                        register_memory_branch(target_proj, target_branch, base_branch)
                    elif parent_branch and parent_branch != target_branch:
                        register_memory_branch(target_proj, target_branch, parent_branch)
                with tenant_context(target_proj, target_branch, source_id=ctx_src):
                    record_memory_tombstone(target_proj, target_branch, "doc", d_key)

            if len(_get_doc_branch_lineage(target_proj, target_branch, effective_source)) > 1:
                with tenant_context(target_proj, target_branch, source_id=ctx_src):
                    record_memory_tombstone(target_proj, target_branch, "doc", d_key)

            # Step 3: Embed missed units (or preserve legacy explicit chunks on initial push-processed)
            use_explicit_chunks = bool(chunks and parent_version is None)
            with tenant_context(target_proj, target_branch, source_id=ctx_src):
                if use_explicit_chunks:
                    chunk_mids: List[str] = []
                    for idx_c, ch in enumerate(chunks or []):
                        ch_text = ch.get("content") or ch.get("text") or ""
                        if not ch_text.strip():
                            continue
                        ch_tags = ch.get("tags") or tag_list
                        if isinstance(ch_tags, list):
                            ch_tag_str = json.dumps(ch_tags)
                        else:
                            ch_tag_str = json.dumps(
                                [t.strip() for t in str(ch_tags).split(",") if t.strip()]
                            )
                        ch_meta = {
                            "source": "push-processed",
                            "filename": filename,
                            "sha256": file_sha256,
                            "doc_key": d_key,
                            "doc_version": d_ver,
                            "unit_index": 0,
                            "chunk_id": ch.get("chunk_id") or f"p_{idx_c + 1}",
                            "project_id": target_proj,
                            "branch": target_branch,
                            "source_id": effective_source,
                            "scope": effective_scope,
                            "doc_role": eff_doc_role,
                        }
                        if eff_author:
                            ch_meta["author"] = eff_author
                        res_mem = await _hsg_mod.add_hsg_memory(
                            content=ch_text,
                            tags=ch_tag_str,
                            metadata=ch_meta,
                            user_id=effective_user_id,
                        )
                        mid = res_mem.get("id")
                        if mid:
                            await _finalize_ingested_memory(
                                mid,
                                target_proj,
                                target_branch,
                                effective_user_id,
                                effective_source,
                                effective_scope,
                                eff_doc_role,
                            )
                            chunk_mids.append(mid)
                            all_memory_ids.append(mid)
                    if planned_units:
                        planned_units[0]["memory_ids"] = list(chunk_mids)
                    elif chunk_mids:
                        synth_text = full_markdown or "\n\n".join(
                            (ch.get("content") or ch.get("text") or "") for ch in (chunks or [])
                        ).strip()
                        planned_units.append(
                            {
                                "unit_index": 0,
                                "unit_type": "section",
                                "unit_title": "Document",
                                "unit_sha256": hashlib.sha256(synth_text.encode("utf-8")).hexdigest(),
                                "markdown_text": synth_text,
                                "reused": False,
                                "memory_ids": list(chunk_mids),
                            }
                        )
                        total_units = 1
                        new_units = 1
                else:
                    for p in units_needing_embed:
                        unit_mids = await _embed_unit_text(
                            unit_md=p.get("markdown_text") or "",
                            unit_index=p["unit_index"],
                            unit_title=p["unit_title"],
                            unit_type=p["unit_type"],
                            filename=filename,
                            file_sha256=file_sha256,
                            doc_key=d_key,
                            doc_version=d_ver,
                            target_proj=target_proj,
                            target_branch=target_branch,
                            effective_user_id=effective_user_id,
                            effective_source=effective_source,
                            effective_scope=effective_scope,
                            eff_doc_role=eff_doc_role,
                            tag_json=tag_json,
                            author=eff_author,
                        )
                        p["memory_ids"] = unit_mids
                        all_memory_ids.extend(unit_mids)
        else:
            # Draft mode: still register branch lineage metadata if cross-branch, WITHOUT doc tombstone
            if not is_child_src and effective_base_branch and effective_base_branch != target_branch:
                register_memory_branch(target_proj, target_branch, effective_base_branch)

        # Step 4: Persist document_versions and document_units using ANSI ON CONFLICT
        now_ms = int(time.time() * 1000)
        ver_id = str(uuid.uuid4())
        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            _upsert_document_version_row(
                ver_id=ver_id,
                project_id=target_proj,
                branch=target_branch,
                doc_key=d_key,
                version=d_ver,
                parent_version=parent_version,
                base_branch=effective_base_branch,
                filename=filename,
                file_sha256=file_sha256,
                total_units=total_units,
                reused_units=reused_units,
                new_units=new_units,
                deleted_units=deleted_units,
                status=row_status,
                created_at=now_ms,
                source_id=effective_source,
                scope=effective_scope,
                doc_role=eff_doc_role,
                title=eff_title,
                author=eff_author,
                created_by_username=eff_actor,
                change_summary=str(change_summary or ""),
                tags_json=tag_json,
                folder_path=eff_folder,
                owner=(owner or eff_actor),
                approval_status=row_approval_status,
                approved_by=None,
                approved_at=None,
                rollback_from_version=rollback_from_version,
                content_mime=eff_mime,
                raw_blob_path=raw_blob_path,
                language=eff_lang,
                translation_source_ref=eff_trans_ref,
                supersedes_doc_keys_json=json.dumps(eff_supersedes),
                archived_at=None,
                updated_at=now_ms,
            )

            db.execute(
                "DELETE FROM document_units "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=? AND doc_key=? AND version=?",
                (target_proj, effective_source, target_branch, d_key, d_ver),
            )
            for p in planned_units:
                _upsert_document_unit_row(
                    unit_id=str(uuid.uuid4()),
                    project_id=target_proj,
                    branch=target_branch,
                    doc_key=d_key,
                    version=d_ver,
                    unit_index=p["unit_index"],
                    unit_type=p["unit_type"],
                    unit_title=p["unit_title"],
                    unit_sha256=p["unit_sha256"],
                    markdown_text=p["markdown_text"],
                    memory_ids_json=json.dumps(p.get("memory_ids") or []),
                    source_id=effective_source,
                    scope=effective_scope,
                    doc_role=eff_doc_role,
                )
            db.commit()

        if row_status == "active":
            _sync_doc_fts_safe(
                target_proj,
                target_branch,
                effective_source,
                d_key,
                d_ver,
                filename,
                eff_title,
                planned_units,
            )
        else:
            _delete_doc_fts_safe(target_proj, target_branch, effective_source, d_key, version=d_ver)

        shared_binding: Optional[Dict[str, Any]] = None
        if effective_scope == "project_shared" or effective_source == "__shared__":
            shared_binding = tenant_manager.bind_shared_doc(
                target_proj,
                d_key,
                target_source_id="*",
                binding_role=eff_doc_role,
            )

        if not is_draft:
            _hsg_mod.invalidate_query_cache()

        audit_id = _record_audit_safe(
            project_id=target_proj,
            entity_type="document",
            entity_key=d_key,
            action="upload_draft" if is_draft else "upload",
            actor_username=eff_actor,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method or "internal",
            source_id=effective_source,
            branch=target_branch,
            version=d_ver,
            summary=str(change_summary or f"Uploaded {filename} as {d_ver} ({row_status})"),
            after_state={
                "version": d_ver,
                "status": row_status,
                "approval_status": row_approval_status,
                "file_sha256": file_sha256,
                "total_units": total_units,
            },
        )

        # Notify M8 LearnedRulesProvider when an active document mutates
        if not is_draft and parent_version is not None:
            new_unit_hashes = {p["unit_sha256"] for p in planned_units}
            changed_shas = sorted(parent_unit_hashes - new_unit_hashes)
            if changed_shas or deleted_units > 0 or new_units > 0:
                await _notify_document_mutated(
                    project_id=target_proj,
                    doc_key=d_key,
                    source_id=effective_source,
                    branch=target_branch,
                    changed_unit_sha256s=changed_shas,
                    reason="doc_version_changed",
                )

        res_payload: Dict[str, Any] = {
            "id": ver_id,
            "doc_key": d_key,
            "doc_version": d_ver,
            "parent_version": parent_version,
            "base_branch": effective_base_branch,
            "db_name": proj_meta["db_name"],
            "doc_schema": proj_meta["schema_name"],
            "source_id": effective_source,
            "scope": effective_scope,
            "doc_role": eff_doc_role,
            "doc_group": resolve_doc_group(eff_doc_role),
            "status": row_status,
            "approval_status": row_approval_status,
            "title": eff_title,
            "created_by_username": eff_actor,
            "folder_path": eff_folder,
            "language": eff_lang,
            "translation_source_ref": eff_trans_ref,
            "raw_blob_path": raw_blob_path,
            "file_sha256": file_sha256,
            "total_units": total_units,
            "reused_units": reused_units,
            "new_units": new_units,
            "deleted_units": deleted_units,
            "markdown_content": full_markdown,
            "memory_ids": all_memory_ids,
            "memories_created": len(all_memory_ids),
            "audit_id": audit_id,
        }
        if shared_binding is not None:
            res_payload["shared_binding"] = shared_binding
        return res_payload


# =====================================================================
# Activate / Publish Draft or Approved Document Version
# =====================================================================


async def activate_document_version(
    project_id: str,
    doc_key: str,
    version: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
    approval_status: str = "approved",
    approved_by: Optional[str] = None,
    expected_state: Optional[str] = None,
    reason: str = "",
) -> Dict[str, Any]:
    """
    Publish / activate a `draft` or `approved` document version into live HSG memory.

    - Reuses vectors from the currently active version (or branch lineage) for matching
      `unit_sha256` with 0 embedding calls; embeds only missed units.
    - Supersedes prior active version on the same `(project_id, source_id, branch, doc_key)`
      and deletes prior active memories/vectors AFTER cloning.
    - Records audit via `get_audit_hook()` and notifies `get_learned_rules_provider()`.
    """
    ensure_doc_versioning_tables()
    (
        target_proj,
        target_branch,
        effective_user_id,
        effective_source,
        effective_scope,
    ) = _resolve_doc_target(
        project_id, branch=branch, source_id=source_id, scope=scope
    )
    ctx_src = _ctx_source_arg(effective_source)

    async with _async_doc_lock(target_proj, effective_source, target_branch, doc_key):
        target_row = _fetch_doc_version_row(
            target_proj, target_branch, doc_key, version, effective_source, strict_source=True
        )
        if not target_row:
            raise KeyError(
                f"Document '{doc_key}' version '{version}' not found on branch '{target_branch}' (source '{effective_source}')"
            )

        if expected_state is not None:
            exp = str(expected_state).strip().lower()
            cur_st = str(target_row.get("status") or "").lower()
            cur_ap = str(target_row.get("approval_status") or "").lower()
            if exp not in (cur_st, cur_ap):
                raise ConflictError(
                    f"State mismatch for '{doc_key}@{version}': expected '{exp}', got status='{cur_st}', approval_status='{cur_ap}'",
                    code="state_mismatch",
                    metadata={"expected_state": exp, "status": cur_st, "approval_status": cur_ap},
                )

        eff_scope = str(target_row.get("scope") or effective_scope or "source")
        eff_role = str(target_row.get("doc_role") or "general")
        filename = str(target_row.get("filename") or f"{doc_key}.md")
        file_sha256 = str(target_row.get("file_sha256") or "")
        tag_json = str(target_row.get("tags_json") or '["document"]')
        author = str(target_row.get("author") or actor_username or "system")

        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            target_units = [
                dict(r)
                for r in db.fetchall(
                    "SELECT * FROM document_units "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                    (target_proj, effective_source, target_branch, doc_key, version),
                )
            ]
            prior_active = db.fetchone(
                "SELECT * FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND doc_key=? AND status='active' AND version!=? "
                "ORDER BY created_at DESC LIMIT 1",
                (target_proj, effective_source, target_branch, doc_key, version),
            )
            prior_units: List[Dict[str, Any]] = []
            if prior_active:
                prior_units = [
                    dict(r)
                    for r in db.fetchall(
                        "SELECT * FROM document_units "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                        (target_proj, effective_source, target_branch, doc_key, prior_active["version"]),
                    )
                ]

        # Build live reusable vector pool from prior active + branch lineage
        reusable_pool: Dict[str, List[Tuple[str, str]]] = {}  # unit_sha -> [(branch, mid), ...]
        prior_memory_ids: List[str] = []
        prior_hashes: Set[str] = set()
        for pu in prior_units:
            p_sha = str(pu.get("unit_sha256") or "")
            if p_sha:
                prior_hashes.add(p_sha)
            mids = [str(m) for m in _parse_json_list(pu.get("memory_ids_json")) if m]
            prior_memory_ids.extend(mids)
            if p_sha and mids:
                reusable_pool.setdefault(p_sha, []).extend((target_branch, m) for m in mids)

        # Also check lineage active versions for reusable vectors
        lineage = _get_doc_branch_lineage(target_proj, target_branch, effective_source)
        for anc_br in lineage:
            if anc_br == target_branch:
                continue
            if effective_source not in ("__default__", "__shared__") and not tenant_manager.has_branch(
                target_proj, anc_br, source_id=ctx_src
            ):
                continue
            with tenant_context(target_proj, anc_br, source_id=ctx_src):
                anc_active = db.fetchone(
                    "SELECT version FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                    (target_proj, effective_source, anc_br, doc_key),
                )
                if anc_active:
                    anc_units = db.fetchall(
                        "SELECT unit_sha256, memory_ids_json FROM document_units "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND version=?",
                        (target_proj, effective_source, anc_br, doc_key, anc_active["version"]),
                    )
                    for au in anc_units:
                        a_sha = str(au.get("unit_sha256") or "")
                        a_mids = [str(m) for m in _parse_json_list(au.get("memory_ids_json")) if m]
                        if a_sha and a_mids and a_sha not in reusable_pool:
                            reusable_pool[a_sha] = [(anc_br, m) for m in a_mids]

        # Step 1: Clone reusable vectors FIRST
        reused_vectors = 0
        reembedded_units = 0
        all_memory_ids: List[str] = []
        units_needing_embed: List[Dict[str, Any]] = []

        for u in target_units:
            u_sha = str(u.get("unit_sha256") or "")
            existing_mids = [str(m) for m in _parse_json_list(u.get("memory_ids_json")) if m]
            # Verify if already live in HSG
            live_existing: List[str] = []
            if existing_mids:
                with tenant_context(target_proj, target_branch, source_id=ctx_src):
                    for mid in existing_mids:
                        if q.get_mem(mid):
                            live_existing.append(mid)
            if live_existing:
                u["_new_memory_ids"] = live_existing
                all_memory_ids.extend(live_existing)
                reused_vectors += 1
                continue

            cloned_ids: List[str] = []
            if u_sha in reusable_pool:
                for src_br, old_mid in reusable_pool[u_sha]:
                    new_meta = {
                        "source": "document_versioning",
                        "filename": filename,
                        "doc_key": doc_key,
                        "doc_version": version,
                        "unit_index": u["unit_index"],
                        "unit_title": u.get("unit_title") or f"Unit {u['unit_index'] + 1}",
                        "unit_type": u.get("unit_type") or "section",
                        "project_id": target_proj,
                        "branch": target_branch,
                        "source_id": effective_source,
                        "scope": eff_scope,
                        "doc_role": eff_role,
                    }
                    cloned_id = await clone_memory_with_vectors(
                        old_mid,
                        effective_user_id,
                        new_meta,
                        source_project_id=target_proj,
                        source_branch=src_br,
                        source_id=ctx_src,
                        scope=eff_scope,
                        doc_role=eff_role,
                    )
                    if cloned_id:
                        cloned_ids.append(cloned_id)
                if cloned_ids:
                    u["_new_memory_ids"] = cloned_ids
                    all_memory_ids.extend(cloned_ids)
                    reused_vectors += 1
                    continue

            u["_new_memory_ids"] = []
            units_needing_embed.append(u)

        # Step 2: Supersede prior active version and purge prior active vectors
        now_ms = int(time.time() * 1000)
        superseded_version: Optional[str] = None
        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            if prior_active:
                superseded_version = prior_active["version"]
                for old_mid in prior_memory_ids:
                    await vector_store.deleteVectors(old_mid)
                    q.del_mem(old_mid)
                db.execute(
                    "UPDATE document_versions SET status='superseded', updated_at=? WHERE id=?",
                    (now_ms, prior_active["id"]),
                )
            if len(lineage) > 1:
                record_memory_tombstone(target_proj, target_branch, "doc", doc_key)

            # Step 3: Embed missed units
            for u in units_needing_embed:
                unit_mids = await _embed_unit_text(
                    unit_md=u.get("markdown_text") or "",
                    unit_index=u["unit_index"],
                    unit_title=u.get("unit_title") or f"Unit {u['unit_index'] + 1}",
                    unit_type=u.get("unit_type") or "section",
                    filename=filename,
                    file_sha256=file_sha256,
                    doc_key=doc_key,
                    doc_version=version,
                    target_proj=target_proj,
                    target_branch=target_branch,
                    effective_user_id=effective_user_id,
                    effective_source=effective_source,
                    effective_scope=eff_scope,
                    eff_doc_role=eff_role,
                    tag_json=tag_json,
                    author=author,
                )
                u["_new_memory_ids"] = unit_mids
                all_memory_ids.extend(unit_mids)
                if unit_mids:
                    reembedded_units += 1

            # Step 4: Persist memory IDs & flip status -> active
            for u in target_units:
                db.execute(
                    "UPDATE document_units SET memory_ids_json=? WHERE id=?",
                    (json.dumps(u.get("_new_memory_ids") or []), u["id"]),
                )
            eff_approver = approved_by or target_row.get("approved_by") or actor_username
            eff_approved_at = target_row.get("approved_at") or now_ms
            db.execute(
                "UPDATE document_versions "
                "SET status='active', approval_status=?, approved_by=?, approved_at=?, updated_at=? "
                "WHERE id=?",
                (approval_status, eff_approver, eff_approved_at, now_ms, target_row["id"]),
            )
            db.commit()

        if superseded_version:
            _delete_doc_fts_safe(
                target_proj, target_branch, effective_source, doc_key, version=superseded_version
            )
        _sync_doc_fts_safe(
            target_proj,
            target_branch,
            effective_source,
            doc_key,
            version,
            filename,
            target_row.get("title"),
            target_units,
        )

        _hsg_mod.invalidate_query_cache()

        audit_id = _record_audit_safe(
            project_id=target_proj,
            entity_type="document",
            entity_key=doc_key,
            action="publish",
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id=effective_source,
            branch=target_branch,
            version=version,
            summary=reason or f"Published {doc_key}@{version}",
            before_state={
                "status": target_row.get("status"),
                "approval_status": target_row.get("approval_status"),
                "superseded_version": superseded_version,
            },
            after_state={
                "status": "active",
                "approval_status": approval_status,
                "version": version,
            },
        )

        new_hashes = {str(u.get("unit_sha256") or "") for u in target_units if u.get("unit_sha256")}
        changed_shas = sorted(prior_hashes - new_hashes) if prior_hashes else sorted(new_hashes)
        await _notify_document_mutated(
            project_id=target_proj,
            doc_key=doc_key,
            source_id=effective_source,
            branch=target_branch,
            changed_unit_sha256s=changed_shas,
            reason="doc_version_published",
        )

        return {
            "status": "active",
            "approval_status": approval_status,
            "project_id": target_proj,
            "source_id": effective_source,
            "branch": target_branch,
            "doc_key": doc_key,
            "version": version,
            "superseded_version": superseded_version,
            "reused_vectors": reused_vectors,
            "reembedded_units": reembedded_units,
            "memory_ids": all_memory_ids,
            "memories_created": len(all_memory_ids),
            "audit_id": audit_id,
        }


# =====================================================================
# Row Lookup, Listing & Translation Staleness Helpers
# =====================================================================


def _tag_doc_row(
    row: Dict[str, Any],
    default_source: str = "__default__",
    default_scope: str = "source",
) -> Dict[str, Any]:
    out = dict(row)
    src_val = str(out.get("source_id") or "").strip() or default_source
    scope_val = str(out.get("scope") or "").strip() or (
        "project_shared" if src_val == "__shared__" else default_scope
    )
    role_val = _normalize_doc_role_compat(out.get("doc_role"), strict=False)
    out["source_id"] = src_val
    out["scope"] = scope_val
    out["doc_role"] = role_val
    out["doc_group"] = resolve_doc_group(role_val)
    if not out.get("approval_status"):
        out["approval_status"] = "auto_approved" if out.get("status") == "active" else (out.get("status") or "auto_approved")
    if not out.get("folder_path"):
        out["folder_path"] = "/"
    if not out.get("language"):
        out["language"] = "en"
    if not out.get("title"):
        out["title"] = Path(str(out.get("filename") or out.get("doc_key") or "document")).stem
    out["tags"] = _parse_json_list(out.get("tags_json"))
    out["supersedes_doc_keys"] = _parse_json_list(out.get("supersedes_doc_keys_json"))
    return out


def _resolve_project_root_branch(project_id: str) -> str:
    if tenant_manager._master_table_exists("master_projects"):
        row = tenant_manager._master_fetchone(
            "SELECT root_branch FROM master_projects WHERE project_id = ?",
            (project_id,),
        )
        if row and row.get("root_branch"):
            return str(row["root_branch"]).strip() or _effective_root_branch()
    return _effective_root_branch()


def _fetch_doc_version_row(
    target_proj: str,
    target_branch: str,
    doc_key: str,
    version: str,
    eff_source: Optional[str],
    *,
    strict_source: bool = True,
) -> Optional[Dict[str, Any]]:
    """Fetch a single `document_versions` row with strict `source_id` isolation."""
    src_candidates: List[str] = []
    if eff_source:
        src_candidates.append(eff_source)
    else:
        src_candidates.append("__default__")
        if not strict_source:
            src_candidates.append("__shared__")

    for cand_src in src_candidates:
        ctx_src = _ctx_source_arg(cand_src)
        is_child_src = cand_src not in ("__default__", "__shared__")
        if is_child_src and not tenant_manager.has_branch(target_proj, target_branch, source_id=ctx_src):
            continue
        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            row = db.fetchone(
                "SELECT * FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND doc_key=? AND version=? LIMIT 1",
                (target_proj, cand_src, target_branch, doc_key, version),
            )
        if row:
            return _tag_doc_row(
                row,
                default_source=cand_src,
                default_scope="project_shared" if cand_src == "__shared__" else "source",
            )
    return None


def _compute_translation_staleness(
    row: Dict[str, Any],
    target_proj: str,
    *,
    _cache: Optional[Dict[Tuple[str, str, str], Optional[Dict[str, Any]]]] = None,
) -> bool:
    """Detect whether a translated document's `translation_source_ref` points to an outdated source version."""
    ref = str(row.get("translation_source_ref") or "").strip()
    if not ref:
        return False

    # Supported formats: "doc_key:v1", "doc_key@source_id:v1", "doc_key"
    ref_doc_key = ref
    ref_ver: Optional[str] = None
    ref_src: Optional[str] = None

    if ":" in ref:
        left, ref_ver = ref.rsplit(":", 1)
        ref_ver = ref_ver.strip() or None
    else:
        left = ref

    if "@" in left:
        ref_doc_key, ref_src = left.split("@", 1)
        ref_doc_key = ref_doc_key.strip()
        ref_src = ref_src.strip() or None
    else:
        ref_doc_key = left.strip()

    if not ref_doc_key:
        return False

    check_src = ref_src or row.get("source_id") or "__default__"
    check_branch = row.get("branch") or "main"
    cache_key = (check_src, check_branch, ref_doc_key)
    if _cache is not None and cache_key in _cache:
        active_src = _cache[cache_key]
    else:
        ctx_src = _ctx_source_arg(check_src)
        try:
            with tenant_context(target_proj, check_branch, source_id=ctx_src):
                active_src = db.fetchone(
                    "SELECT version, created_at, updated_at FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND status='active' "
                    "ORDER BY created_at DESC LIMIT 1",
                    (target_proj, check_src, check_branch, ref_doc_key),
                )
        except Exception:
            active_src = None
        if _cache is not None:
            _cache[cache_key] = active_src

    if not active_src:
        return False
    if ref_ver:
        return str(active_src.get("version") or "") != ref_ver
    src_ts = int(active_src.get("updated_at") or active_src.get("created_at") or 0)
    my_ts = int(row.get("updated_at") or row.get("created_at") or 0)
    return src_ts > my_ts


def _fetch_shared_docs_for_project(
    target_proj: str,
    eff_branch: Optional[str],
    status: str,
) -> List[Dict[str, Any]]:
    """Fetch `project_shared` / `__shared__` docs from `pb_root` (and optional branch)."""
    clauses = [
        "project_id=?",
        "(scope='project_shared' OR source_id='__shared__')",
    ]
    params: List[Any] = [target_proj]
    if status and status != "all":
        clauses.append("status=?")
        params.append(status)
    sql = (
        f"SELECT * FROM document_versions WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC"
    )
    root_br = _resolve_project_root_branch(target_proj)
    candidate_branches: List[str] = []
    if eff_branch:
        if eff_branch != root_br:
            candidate_branches.append(eff_branch)
        candidate_branches.append(root_br)
    else:
        registered = tenant_manager.list_project_branches(target_proj)
        if registered:
            candidate_branches.extend(registered)
        else:
            candidate_branches.append(root_br)

    shared_rows: List[Dict[str, Any]] = []
    for cand_br in candidate_branches:
        if not tenant_manager.has_branch(target_proj, cand_br, source_id="__shared__"):
            continue
        with tenant_context(target_proj, cand_br, source_id="__shared__"):
            for r in db.fetchall(sql, tuple(params)):
                shared_rows.append(
                    _tag_doc_row(
                        r,
                        default_source="__shared__",
                        default_scope="project_shared",
                    )
                )
    return shared_rows


def _discover_child_source_ids(target_proj: str) -> List[str]:
    """Discover registered/provisioned child `source_id`s for `target_proj` (excluding root/shared)."""
    discovered: Set[str] = set()
    try:
        for src_meta in tenant_manager.list_project_sources(target_proj) or []:
            sid = str(src_meta.get("source_id") or "").strip()
            if sid and sid not in ("__default__", "__shared__"):
                discovered.add(sid)
    except Exception:
        pass
    try:
        if tenant_manager._master_table_exists("master_source_branches"):
            sb_rows = tenant_manager._master_fetchall(
                "SELECT DISTINCT source_id FROM master_source_branches WHERE project_id = ?",
                (target_proj,),
            )
            for sb in sb_rows or []:
                sid = str(sb.get("source_id") or "").strip()
                if sid and sid not in ("__default__", "__shared__"):
                    discovered.add(sid)
    except Exception:
        pass
    return sorted(discovered)


def _fetch_single_source_docs(
    target_proj: str,
    eff_branch: Optional[str],
    status: str,
    eff_source: Optional[str],
) -> List[Dict[str, Any]]:
    """Fetch `document_versions` rows for `pb_root` (`eff_source=None`/`__default__`) or a single child source."""
    is_child_src = bool(eff_source and eff_source not in ("__default__", "__shared__"))
    ctx_src = _ctx_source_arg(eff_source)
    source_rows: List[Dict[str, Any]] = []

    if eff_branch:
        clauses = ["project_id=?", "branch=?"]
        params: List[Any] = [target_proj, eff_branch]
        if eff_source:
            clauses.append("COALESCE(source_id, '__default__')=?")
            params.append(eff_source)
        if status and status != "all":
            clauses.append("status=?")
            params.append(status)
        sql = (
            f"SELECT * FROM document_versions WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC"
        )
        has_br = (
            tenant_manager.has_branch(target_proj, eff_branch, source_id=ctx_src)
            if is_child_src
            else True
        )
        rows: List[Dict[str, Any]] = []
        if has_br:
            with tenant_context(target_proj, eff_branch, source_id=ctx_src):
                rows = db.fetchall(sql, tuple(params))
        if rows:
            source_rows = [
                _tag_doc_row(
                    r,
                    default_source=eff_source or "__default__",
                    default_scope="source",
                )
                for r in rows
            ]
        else:
            lineage = _get_doc_branch_lineage(
                target_proj, eff_branch, eff_source or "__default__"
            )
            if len(lineage) > 1:
                tombstoned_docs: set = set()
                for anc_idx in range(len(lineage)):
                    b_name = lineage[anc_idx]
                    if is_child_src and not tenant_manager.has_branch(
                        target_proj, b_name, source_id=ctx_src
                    ):
                        continue
                    with tenant_context(target_proj, b_name, source_id=ctx_src):
                        t_map = get_memory_tombstones(target_proj, b_name)
                        tombstoned_docs.update(t_map.get("doc", set()))
                    if anc_idx == 0:
                        continue
                    anc_clauses = ["project_id=?", "branch=?"]
                    anc_params: List[Any] = [target_proj, b_name]
                    if eff_source:
                        anc_clauses.append("COALESCE(source_id, '__default__')=?")
                        anc_params.append(eff_source)
                    if status and status != "all":
                        anc_clauses.append("status=?")
                        anc_params.append(status)
                    anc_sql = (
                        f"SELECT * FROM document_versions WHERE {' AND '.join(anc_clauses)} "
                        "ORDER BY created_at DESC"
                    )
                    with tenant_context(target_proj, b_name, source_id=ctx_src):
                        anc_rows = db.fetchall(anc_sql, tuple(anc_params))
                    filtered = [
                        _tag_doc_row(
                            r,
                            default_source=eff_source or "__default__",
                            default_scope="source",
                        )
                        for r in anc_rows
                        if r.get("doc_key") not in tombstoned_docs
                    ]
                    if filtered:
                        source_rows = filtered
                        break
    else:
        clauses = ["project_id=?"]
        params = [target_proj]
        if eff_source:
            clauses.append("COALESCE(source_id, '__default__')=?")
            params.append(eff_source)
        if status and status != "all":
            clauses.append("status=?")
            params.append(status)
        sql = (
            f"SELECT * FROM document_versions WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC"
        )
        registered_branches = tenant_manager.list_project_branches(
            target_proj, source_id=ctx_src
        )
        if not registered_branches:
            if not is_child_src:
                with tenant_context(None):
                    source_rows = [
                        _tag_doc_row(
                            r,
                            default_source=eff_source or "__default__",
                            default_scope="source",
                        )
                        for r in db.fetchall(sql, tuple(params))
                    ]
        else:
            for br in registered_branches:
                if is_child_src and not tenant_manager.has_branch(
                    target_proj, br, source_id=ctx_src
                ):
                    continue
                with tenant_context(target_proj, br, source_id=ctx_src):
                    for r in db.fetchall(sql, tuple(params)):
                        source_rows.append(
                            _tag_doc_row(
                                r,
                                default_source=eff_source or "__default__",
                                default_scope="source",
                            )
                        )
    return source_rows


def list_documents(
    project_id: str,
    branch: Optional[str] = None,
    status: str = "active",
    source_id: Optional[str] = None,
    include_shared: bool = True,
    approval_status: Optional[str] = None,
    doc_role: Optional[str] = None,
    tag: Optional[str] = None,
    folder_path: Optional[str] = None,
    language: Optional[str] = None,
    q_filter: Optional[str] = None,
    approved_only: bool = False,
    doc_group: Optional[str] = None,
    doc_groups: Optional[Sequence[str]] = None,
    doc_roles: Optional[Sequence[str]] = None,
    folder_prefix: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """List documents registered in `document_versions` with strict `source_id` isolation & DMS v2 filters."""
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    if arg_src is not None and arg_src.lower() in ("all", "*"):
        arg_src = None
    parsed_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=branch or _effective_root_branch(),
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    target_proj = parsed_proj
    eff_branch = branch if branch is not None else (parsed_br if ":" in raw_proj else None)
    eff_source = parsed_src.strip() if parsed_src and str(parsed_src).strip() else None
    if eff_source is not None and eff_source.lower() in ("all", "*"):
        eff_source = None
    is_child_src = bool(eff_source and eff_source not in ("__default__", "__shared__"))
    explicit_default_only = bool(eff_source == "__default__" and not include_shared)

    source_rows: List[Dict[str, Any]] = []
    if eff_source == "__shared__":
        source_rows = _fetch_shared_docs_for_project(target_proj, eff_branch, status)
    elif eff_source is not None:
        source_rows = _fetch_single_source_docs(
            target_proj, eff_branch, status, eff_source
        )
    else:
        # "All Sources" mode: collect root/shared docs + all registered child sources
        source_rows = _fetch_single_source_docs(
            target_proj, eff_branch, status, None
        )
        for child_sid in _discover_child_source_ids(target_proj):
            try:
                source_rows.extend(
                    _fetch_single_source_docs(
                        target_proj, eff_branch, status, child_sid
                    )
                )
            except Exception as exc:
                logger.debug(
                    "list_documents skipped child source %s@%s: %s",
                    target_proj,
                    child_sid,
                    exc,
                )

    if (not include_shared or explicit_default_only) and eff_source != "__shared__":
        source_rows = [
            r
            for r in source_rows
            if r.get("scope") != "project_shared" and r.get("source_id") != "__shared__"
        ]
    elif include_shared and eff_source != "__shared__":
        # Merge project_shared docs for child sources, explicit __default__, and All Sources mode
        if is_child_src or eff_source in (None, "__default__"):
            source_rows.extend(_fetch_shared_docs_for_project(target_proj, eff_branch, status))

    norm_role_filter = str(doc_role).strip().lower() if (doc_role and str(doc_role).strip()) else None
    norm_roles_filter = (
        {str(x).strip().lower() for x in doc_roles if str(x or "").strip()}
        if doc_roles
        else set()
    )
    has_group_filter, valid_target_groups, expanded_group_roles = _expand_group_filter(
        doc_group, doc_groups
    )
    norm_exact_folder = (
        normalize_virtual_folder_path(folder_path, strict=False)
        if (folder_path and str(folder_path).strip())
        else None
    )
    norm_folder_prefix = (
        normalize_virtual_folder_path(folder_prefix, strict=False)
        if (folder_prefix and str(folder_prefix).strip())
        else None
    )

    merged: List[Dict[str, Any]] = []
    seen_ids: set = set()
    seen_sigs: set = set()
    staleness_cache: Dict[Tuple[str, str, str], Optional[Dict[str, Any]]] = {}
    for r in source_rows:
        rid = r.get("id")
        sig = (
            r.get("project_id"),
            r.get("branch"),
            r.get("doc_key"),
            r.get("version"),
            r.get("source_id"),
        )
        if (rid is not None and rid in seen_ids) or sig in seen_sigs:
            continue
        if rid is not None:
            seen_ids.add(rid)
        seen_sigs.add(sig)

        row_role = str(r.get("doc_role") or "general").strip().lower() or "general"
        row_group = r.get("doc_group") or resolve_doc_group(row_role)
        r["doc_group"] = row_group

        # Apply optional DMS v2 & 11-group taxonomy filters
        if approved_only:
            if r.get("status") != "active" or r.get("approval_status") not in ("approved", "auto_approved"):
                continue
        if approval_status and str(r.get("approval_status") or "") != approval_status:
            continue
        if has_group_filter:
            if row_role not in expanded_group_roles and row_group not in valid_target_groups:
                continue
        if norm_role_filter and row_role != norm_role_filter:
            continue
        if norm_roles_filter and row_role not in norm_roles_filter:
            continue
        if norm_exact_folder is not None and normalize_virtual_folder_path(r.get("folder_path"), strict=False) != norm_exact_folder:
            continue
        if norm_folder_prefix is not None and not _folder_matches_prefix(r.get("folder_path"), norm_folder_prefix):
            continue
        if language and str(r.get("language") or "en").lower() != language.lower():
            continue
        if tag:
            row_tags = r.get("tags") or _parse_json_list(r.get("tags_json"))
            if tag not in row_tags:
                continue
        if q_filter:
            ql = q_filter.strip().lower()
            hay = " ".join(
                str(r.get(k) or "")
                for k in ("doc_key", "title", "filename", "change_summary", "folder_path")
            ).lower()
            if ql not in hay:
                continue

        r["is_translation_stale"] = (
            _compute_translation_staleness(r, target_proj, _cache=staleness_cache)
            if str(r.get("translation_source_ref") or "").strip()
            else False
        )
        merged.append(r)

    merged.sort(key=lambda r: int(r.get("created_at") or 0), reverse=True)
    return merged


def list_document_versions(
    project_id: str,
    doc_key: str,
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    include_archived: bool = False,
    approved_only: bool = False,
) -> List[Dict[str, Any]]:
    """List all versions of a specific `doc_key`, strictly filtered by `source_id` when supplied."""
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=branch or _effective_root_branch(),
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    eff_branch = branch if branch is not None else (parsed_br if ":" in raw_proj else None)
    eff_source = parsed_src.strip() if parsed_src and str(parsed_src).strip() else None
    is_child_src = bool(eff_source and eff_source not in ("__default__", "__shared__"))
    ctx_src = _ctx_source_arg(eff_source)

    def _build_query(with_branch: bool) -> Tuple[str, List[Any]]:
        clauses = ["project_id=?", "doc_key=?"]
        params: List[Any] = [target_proj, doc_key]
        if with_branch and eff_branch:
            clauses.append("branch=?")
            params.append(eff_branch)
        if eff_source:
            clauses.append("COALESCE(source_id, '__default__')=?")
            params.append(eff_source)
        if not include_archived:
            clauses.append("status != 'archived'")
        if approved_only:
            clauses.append("status = 'active'")
            clauses.append("approval_status IN ('approved', 'auto_approved')")
        return (
            f"SELECT * FROM document_versions WHERE {' AND '.join(clauses)} ORDER BY created_at DESC",
            params,
        )

    if eff_branch:
        sql, params = _build_query(with_branch=True)
        if is_child_src and not tenant_manager.has_branch(target_proj, eff_branch, source_id=ctx_src):
            return []
        with tenant_context(target_proj, eff_branch, source_id=ctx_src):
            rows = db.fetchall(sql, tuple(params))
            return [
                _tag_doc_row(
                    r,
                    default_source=eff_source or "__default__",
                    default_scope="project_shared" if eff_source == "__shared__" else "source",
                )
                for r in rows
            ]

    sql, params = _build_query(with_branch=False)
    registered_branches = tenant_manager.list_project_branches(
        target_proj, source_id=ctx_src
    )
    if not registered_branches:
        if is_child_src:
            return []
        with tenant_context(None):
            return [
                _tag_doc_row(
                    r,
                    default_source=eff_source or "__default__",
                    default_scope="project_shared" if eff_source == "__shared__" else "source",
                )
                for r in db.fetchall(sql, tuple(params))
            ]

    merged: List[Dict[str, Any]] = []
    seen_ids: set = set()
    for br in registered_branches:
        with tenant_context(target_proj, br, source_id=ctx_src):
            for r in db.fetchall(sql, tuple(params)):
                rid = r.get("id") or (
                    r.get("project_id"),
                    r.get("source_id"),
                    r.get("branch"),
                    r.get("doc_key"),
                    r.get("version"),
                )
                if rid not in seen_ids:
                    seen_ids.add(rid)
                    merged.append(
                        _tag_doc_row(
                            r,
                            default_source=eff_source or "__default__",
                            default_scope="project_shared" if eff_source == "__shared__" else "source",
                        )
                    )
    merged.sort(key=lambda r: int(r.get("created_at") or 0), reverse=True)
    return merged


# =====================================================================
# Content Reader & Safe Export / Download (AC-DMS-01)
# =====================================================================


def get_document_content(
    project_id: str,
    doc_key: str,
    version: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    unit_offset: int = 0,
    unit_limit: int = 50,
    format: str = "both",
    approved_only: bool = False,
) -> Dict[str, Any]:
    """Return document metadata, reconstructed `markdown_content`, paginated `units[]`, and `total_units`."""
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=branch or "main",
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    eff_branch = branch if (branch and (":" not in raw_proj or branch != "main")) else parsed_br
    strict_src = parsed_src is not None
    meta_row = _fetch_doc_version_row(
        target_proj, eff_branch, doc_key, version, parsed_src, strict_source=strict_src
    )
    if not meta_row:
        raise KeyError(
            f"Document '{doc_key}' version '{version}' not found on branch '{eff_branch}' for project '{target_proj}'"
        )

    if approved_only:
        if meta_row.get("status") != "active" or meta_row.get("approval_status") not in (
            "approved",
            "auto_approved",
        ):
            raise PermissionError(
                f"Document '{doc_key}' version '{version}' is not an approved active version"
            )

    eff_source = meta_row["source_id"]
    ctx_src = _ctx_source_arg(eff_source)
    offset = max(0, int(unit_offset or 0))
    limit = max(1, min(500, int(unit_limit or 50)))

    with tenant_context(target_proj, eff_branch, source_id=ctx_src):
        cnt_row = db.fetchone(
            "SELECT COUNT(*) AS cnt FROM document_units "
            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
            "AND branch=? AND doc_key=? AND version=?",
            (target_proj, eff_source, eff_branch, doc_key, version),
        )
        total_units = int(cnt_row["cnt"]) if cnt_row and cnt_row.get("cnt") is not None else 0
        unit_rows = db.fetchall(
            "SELECT id, unit_index, unit_type, unit_title, unit_sha256, markdown_text, memory_ids_json "
            "FROM document_units "
            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
            "AND branch=? AND doc_key=? AND version=? "
            "ORDER BY unit_index ASC LIMIT ? OFFSET ?",
            (target_proj, eff_source, eff_branch, doc_key, version, limit, offset),
        )

    units: List[Dict[str, Any]] = []
    for u in unit_rows:
        units.append(
            {
                "id": u.get("id"),
                "unit_index": u.get("unit_index"),
                "unit_type": u.get("unit_type"),
                "unit_title": u.get("unit_title"),
                "unit_sha256": u.get("unit_sha256"),
                "markdown_text": u.get("markdown_text") or "",
                "memory_ids": _parse_json_list(u.get("memory_ids_json")),
            }
        )

    fmt_norm = (format or "both").strip().lower()
    markdown_content = (
        "\n\n".join(
            u["markdown_text"].strip()
            for u in units
            if u.get("markdown_text") and u["markdown_text"].strip()
        )
        if fmt_norm in ("markdown", "md", "both")
        else ""
    )

    return {
        "project_id": target_proj,
        "source_id": eff_source,
        "scope": meta_row["scope"],
        "branch": eff_branch,
        "doc_key": doc_key,
        "version": version,
        "title": meta_row.get("title") or meta_row.get("filename") or doc_key,
        "filename": meta_row.get("filename"),
        "doc_role": meta_row.get("doc_role") or "general",
        "doc_group": meta_row.get("doc_group") or resolve_doc_group(meta_row.get("doc_role")),
        "status": meta_row.get("status"),
        "approval_status": meta_row.get("approval_status") or "auto_approved",
        "created_by_username": meta_row.get("created_by_username") or meta_row.get("author") or "system",
        "owner": meta_row.get("owner"),
        "folder_path": meta_row.get("folder_path") or "/",
        "tags": meta_row.get("tags") or [],
        "language": meta_row.get("language") or "en",
        "translation_source_ref": meta_row.get("translation_source_ref"),
        "is_translation_stale": _compute_translation_staleness(meta_row, target_proj),
        "change_summary": meta_row.get("change_summary") or "",
        "rollback_from_version": meta_row.get("rollback_from_version"),
        "raw_blob_path": meta_row.get("raw_blob_path"),
        "file_sha256": meta_row.get("file_sha256"),
        "created_at": meta_row.get("created_at"),
        "updated_at": meta_row.get("updated_at") or meta_row.get("created_at"),
        "total_units": total_units,
        "unit_offset": offset,
        "unit_limit": limit,
        "has_more": (offset + len(units)) < total_units,
        "markdown_content": markdown_content,
        "units": units if fmt_norm != "markdown" else [],
        "metadata": meta_row,
    }


def _lookup_baseline_tag_for_version(
    target_proj: str, eff_source: str, eff_branch: str, doc_key: str, version: str
) -> Optional[str]:
    try:
        root_br = _resolve_project_root_branch(target_proj)
        with tenant_context(target_proj, root_br, source_id=None):
            row = db.fetchone(
                "SELECT b.release_tag FROM document_baseline_items bi "
                "JOIN document_baselines b ON b.id = bi.baseline_id "
                "WHERE bi.project_id=? AND COALESCE(bi.source_id, '__default__')=? "
                "AND bi.branch=? AND bi.doc_key=? AND bi.version=? "
                "ORDER BY bi.pinned_at DESC LIMIT 1",
                (target_proj, eff_source, eff_branch, doc_key, version),
            )
            if row and row.get("release_tag"):
                return str(row["release_tag"])
    except Exception:
        pass
    return None


def _fmt_epoch_ms(ms: Any) -> str:
    try:
        val = int(ms or 0)
        if val <= 0:
            return "-"
        return datetime.fromtimestamp(val / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except Exception:
        return "-"


def _build_docx_bytes(
    meta_row: Dict[str, Any],
    units: List[Dict[str, Any]],
    version_history: List[Dict[str, Any]],
    *,
    include_cover: bool = True,
    baseline_tag: Optional[str] = None,
) -> bytes:
    """Build a structured `.docx` document with cover page, revision history table, and unit content."""
    from docx import Document as DocxDocument

    doc = DocxDocument()
    doc_title = str(meta_row.get("title") or meta_row.get("filename") or meta_row.get("doc_key") or "Document")
    doc_ver = str(meta_row.get("version") or "v1")
    doc_status = str(meta_row.get("status") or "active")
    approval_st = str(meta_row.get("approval_status") or "auto_approved")
    approver = str(meta_row.get("approved_by") or "N/A")
    author = str(meta_row.get("created_by_username") or meta_row.get("author") or "system")
    b_tag = baseline_tag or "Unbaselined"

    if include_cover:
        doc.add_heading(doc_title, level=0)
        p_sub = doc.add_paragraph()
        p_sub.add_run(f"Document Key: {meta_row.get('doc_key')}   |   Version: {doc_ver}")

        meta_table = doc.add_table(rows=0, cols=2)
        cover_rows = [
            ("Title", doc_title),
            ("Version", doc_ver),
            ("Status", doc_status),
            ("Approval Status", approval_st),
            ("Approver", approver),
            ("Author", author),
            ("Baseline Tag", b_tag),
            ("Source / Branch", f"{meta_row.get('source_id', '__default__')} / {meta_row.get('branch', 'main')}"),
            ("Document Role", str(meta_row.get("doc_role") or "general")),
            ("Language", str(meta_row.get("language") or "en")),
            ("Created At", _fmt_epoch_ms(meta_row.get("created_at"))),
        ]
        for label, val in cover_rows:
            r = meta_table.add_row()
            r.cells[0].text = label
            r.cells[1].text = str(val)

        doc.add_heading("Revision History", level=1)
        rev_table = doc.add_table(rows=1, cols=6)
        headers = ["Version", "Status", "Approval", "Author", "Change Summary", "Date"]
        for i, h_txt in enumerate(headers):
            rev_table.rows[0].cells[i].text = h_txt
        hist_rows = version_history[:50] if version_history else [meta_row]
        for hv in hist_rows:
            r = rev_table.add_row()
            r.cells[0].text = str(hv.get("version") or "")
            r.cells[1].text = str(hv.get("status") or "")
            r.cells[2].text = str(hv.get("approval_status") or "auto_approved")
            r.cells[3].text = str(hv.get("created_by_username") or hv.get("author") or "system")
            r.cells[4].text = str(hv.get("change_summary") or "")
            r.cells[5].text = _fmt_epoch_ms(hv.get("created_at"))

        doc.add_page_break()

    # Render unit contents
    for u in units:
        u_title = str(u.get("unit_title") or f"Section {int(u.get('unit_index', 0)) + 1}")
        md_text = str(u.get("markdown_text") or "").strip()
        if not md_text:
            continue
        lines = md_text.splitlines()
        first_is_heading = bool(lines and re.match(r"^#{1,3}\s+", lines[0]))
        if not first_is_heading:
            doc.add_heading(u_title, level=1)
        for line in lines:
            m = re.match(r"^(#{1,4})\s+(.+?)\s*$", line)
            if m:
                lvl = min(4, len(m.group(1)))
                doc.add_heading(m.group(2).strip(), level=lvl)
            elif line.lstrip().startswith(("- ", "* ")):
                doc.add_paragraph(line.lstrip()[2:].strip(), style="List Bullet")
            elif line.strip():
                doc.add_paragraph(line)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def export_document_version(
    project_id: str,
    doc_key: str,
    version: str,
    fmt: str = "md",
    branch: str = "main",
    source_id: Optional[str] = None,
    include_cover: bool = True,
    baseline_tag: Optional[str] = None,
    actor_username: str = "system",
    approved_only: bool = False,
) -> Dict[str, Any]:
    """
    Export a document version in `original`, `md`, `docx`, or `pdf` format.

    Returns `{content_bytes, filename, media_type, format, headers, audit_id}`.
    """
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=branch or "main",
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    eff_branch = branch if (branch and (":" not in raw_proj or branch != "main")) else parsed_br
    meta_row = _fetch_doc_version_row(
        target_proj, eff_branch, doc_key, version, parsed_src, strict_source=(parsed_src is not None)
    )
    if not meta_row:
        raise KeyError(
            f"Document '{doc_key}' version '{version}' not found on branch '{eff_branch}' for project '{target_proj}'"
        )

    if approved_only:
        if meta_row.get("status") != "active" or meta_row.get("approval_status") not in (
            "approved",
            "auto_approved",
        ):
            raise PermissionError(
                f"Document '{doc_key}' version '{version}' is not approved for download"
            )

    eff_source = meta_row["source_id"]
    ctx_src = _ctx_source_arg(eff_source)
    fmt_norm = (fmt or "md").strip().lower()
    if fmt_norm == "markdown":
        fmt_norm = "md"

    safe_doc = sanitize_download_filename(doc_key)
    safe_ver = sanitize_download_filename(version)

    if fmt_norm == "original":
        raw_path = meta_row.get("raw_blob_path")
        if not raw_path:
            raise FileNotFoundError(
                f"Original binary blob not stored for '{doc_key}' version '{version}'"
            )
        jailed = _resolve_stored_blob_path(target_proj, str(raw_path))
        if not jailed.is_file():
            raise FileNotFoundError(
                f"Stored blob missing on disk for '{doc_key}' version '{version}'"
            )
        content_bytes = jailed.read_bytes()
        orig_name = sanitize_download_filename(str(meta_row.get("filename") or f"{safe_doc}_{safe_ver}{jailed.suffix}"))
        guessed_mime, _ = mimetypes.guess_type(orig_name)
        media_type = str(meta_row.get("content_mime") or guessed_mime or "application/octet-stream")
        dl_filename = orig_name
    elif fmt_norm == "md":
        with tenant_context(target_proj, eff_branch, source_id=ctx_src):
            unit_rows = db.fetchall(
                "SELECT markdown_text FROM document_units "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                (target_proj, eff_source, eff_branch, doc_key, version),
            )
        md_text = "\n\n".join(
            str(u.get("markdown_text") or "").strip()
            for u in unit_rows
            if str(u.get("markdown_text") or "").strip()
        )
        content_bytes = (md_text + "\n").encode("utf-8") if md_text else b""
        media_type = "text/markdown; charset=utf-8"
        dl_filename = sanitize_download_filename(f"{safe_doc}_{safe_ver}.md")
    elif fmt_norm == "docx":
        with tenant_context(target_proj, eff_branch, source_id=ctx_src):
            unit_rows = [
                dict(u)
                for u in db.fetchall(
                    "SELECT unit_index, unit_type, unit_title, markdown_text FROM document_units "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                    (target_proj, eff_source, eff_branch, doc_key, version),
                )
            ]
        history = list_document_versions(
            target_proj, doc_key, branch=eff_branch, source_id=eff_source, include_archived=True
        )
        eff_btag = baseline_tag or _lookup_baseline_tag_for_version(
            target_proj, eff_source, eff_branch, doc_key, version
        )
        content_bytes = _build_docx_bytes(
            meta_row,
            unit_rows,
            history,
            include_cover=include_cover,
            baseline_tag=eff_btag,
        )
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        dl_filename = sanitize_download_filename(f"{safe_doc}_{safe_ver}.docx")
    elif fmt_norm == "pdf":
        raw_path = meta_row.get("raw_blob_path")
        if raw_path and str(meta_row.get("filename") or "").lower().endswith(".pdf"):
            jailed = _resolve_stored_blob_path(target_proj, str(raw_path))
            if jailed.is_file():
                content_bytes = jailed.read_bytes()
                media_type = "application/pdf"
                dl_filename = sanitize_download_filename(f"{safe_doc}_{safe_ver}.pdf")
            else:
                raise FileNotFoundError("Original PDF blob missing on disk")
        else:
            raise ValueError(
                "PDF export requires an original stored PDF blob; use format='docx' or format='md'"
            )
    else:
        raise ValueError(f"Unsupported export format '{fmt}'; allowed: original, md, docx, pdf")

    headers = {
        "Content-Disposition": f'attachment; filename="{dl_filename}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    }
    audit_id = _record_audit_safe(
        project_id=target_proj,
        entity_type="document",
        entity_key=doc_key,
        action="download",
        actor_username=actor_username,
        source_id=eff_source,
        branch=eff_branch,
        version=version,
        summary=f"Exported {doc_key}@{version} as {fmt_norm}",
        after_state={"format": fmt_norm, "filename": dl_filename, "bytes": len(content_bytes)},
    )
    return {
        "content_bytes": content_bytes,
        "filename": dl_filename,
        "media_type": media_type,
        "format": fmt_norm,
        "headers": headers,
        "audit_id": audit_id,
    }


async def prepare_document_download(
    project_id: str,
    doc_key: str,
    version: str,
    format: str = "md",
    branch: str = "main",
    source_id: Optional[str] = None,
    include_cover: bool = True,
    baseline_tag: Optional[str] = None,
    actor_username: str = "system",
    approved_only: bool = False,
) -> Dict[str, Any]:
    """Async wrapper around `export_document_version` offloading CPU-heavy DOCX generation to a worker thread."""
    return await asyncio.to_thread(
        export_document_version,
        project_id=project_id,
        doc_key=doc_key,
        version=version,
        fmt=format,
        branch=branch,
        source_id=source_id,
        include_cover=include_cover,
        baseline_tag=baseline_tag,
        actor_username=actor_username,
        approved_only=approved_only,
    )


# =====================================================================
# Rich Multi-Source & Cross-Branch Diff Engine (AC-DMS-02)
# =====================================================================


def _build_unified_diff(
    from_text: str,
    to_text: str,
    from_label: str,
    to_label: str,
    max_lines: int = 400,
) -> str:
    diff_lines = list(
        difflib.unified_diff(
            (from_text or "").splitlines(),
            (to_text or "").splitlines(),
            fromfile=from_label,
            tofile=to_label,
            lineterm="",
        )
    )
    if max_lines > 0 and len(diff_lines) > max_lines:
        omitted = len(diff_lines) - max_lines
        diff_lines = diff_lines[:max_lines] + [f"... [truncated {omitted} diff lines]"]
    return "\n".join(diff_lines)


def diff_document_versions(
    project_id: str,
    doc_key: str,
    from_version: str,
    to_version: str,
    branch: str = "main",
    from_branch: Optional[str] = None,
    to_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    from_source_id: Optional[str] = None,
    to_source_id: Optional[str] = None,
    include_content: bool = False,
    include_line_diff: bool = False,
    unit_offset: int = 0,
    unit_limit: int = 50,
    max_diff_lines_per_unit: int = 400,
    approved_only: bool = False,
) -> Dict[str, Any]:
    """
    Compute unit-level diff between two versions of a document across branches and/or sources.

    - Strictly filters `source_id` (and `from_source_id` / `to_source_id`).
    - When `include_content=False` and `include_line_diff=False`, selects metadata-only
      columns from `document_units` (never fetches `markdown_text`).
    - When `include_content=True` or `include_line_diff=True`, attaches `from_markdown`,
      `to_markdown`, and bounded `unified_diff`.
    """
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, _ = parse_tenant_spec(
        raw_proj,
        default_branch=branch or "main",
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    f_br = from_branch or branch or "main"
    t_br = to_branch or branch or "main"

    f_req_src = (str(from_source_id).strip() or None) if from_source_id is not None else parsed_src
    t_req_src = (str(to_source_id).strip() or None) if to_source_id is not None else parsed_src

    from_meta = _fetch_doc_version_row(
        target_proj, f_br, doc_key, from_version, f_req_src, strict_source=(f_req_src is not None)
    )
    if not from_meta:
        raise KeyError(
            f"Document '{doc_key}' version '{from_version}' not found on branch '{f_br}' "
            f"(source '{f_req_src or '__default__'}') for project '{target_proj}'"
        )
    to_meta = _fetch_doc_version_row(
        target_proj, t_br, doc_key, to_version, t_req_src, strict_source=(t_req_src is not None)
    )
    if not to_meta:
        raise KeyError(
            f"Document '{doc_key}' version '{to_version}' not found on branch '{t_br}' "
            f"(source '{t_req_src or '__default__'}') for project '{target_proj}'"
        )

    if approved_only:
        for label, meta in (("from", from_meta), ("to", to_meta)):
            if meta.get("status") != "active" or meta.get("approval_status") not in (
                "approved",
                "auto_approved",
            ):
                raise PermissionError(
                    f"Cannot diff non-approved {label} version '{meta.get('version')}' of '{doc_key}'"
                )

    f_eff_src = from_meta["source_id"]
    t_eff_src = to_meta["source_id"]
    f_ctx = _ctx_source_arg(f_eff_src)
    t_ctx = _ctx_source_arg(t_eff_src)

    need_text = bool(include_content or include_line_diff)
    cols = (
        "id, project_id, branch, doc_key, version, unit_index, unit_type, unit_title, "
        "unit_sha256, markdown_text, source_id, scope, doc_role"
        if need_text
        else "id, project_id, branch, doc_key, version, unit_index, unit_type, unit_title, "
        "unit_sha256, source_id, scope, doc_role"
    )
    unit_sql = (
        f"SELECT {cols} FROM document_units "
        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
        "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC"
    )

    with tenant_context(target_proj, f_br, source_id=f_ctx):
        from_units = [dict(r) for r in db.fetchall(unit_sql, (target_proj, f_eff_src, f_br, doc_key, from_version))]

    with tenant_context(target_proj, t_br, source_id=t_ctx):
        to_units = [dict(r) for r in db.fetchall(unit_sql, (target_proj, t_eff_src, t_br, doc_key, to_version))]

    from_by_hash: Dict[str, List[Dict[str, Any]]] = {}
    for fu in from_units:
        from_by_hash.setdefault(fu["unit_sha256"], []).append(fu)

    unchanged: List[Dict[str, Any]] = []
    unmatched_to: List[Dict[str, Any]] = []

    for tu in to_units:
        h = tu["unit_sha256"]
        if h in from_by_hash and from_by_hash[h]:
            matched_from = from_by_hash[h].pop(0)
            entry: Dict[str, Any] = {
                "unit_type": tu["unit_type"],
                "from_unit_index": matched_from["unit_index"],
                "to_unit_index": tu["unit_index"],
                "unit_title": tu["unit_title"],
                "unit_sha256": h,
            }
            if include_content:
                entry["markdown_text"] = tu.get("markdown_text") or ""
            unchanged.append(entry)
        else:
            unmatched_to.append(tu)

    unmatched_from: List[Dict[str, Any]] = []
    for rem_list in from_by_hash.values():
        unmatched_from.extend(rem_list)
    unmatched_from.sort(key=lambda x: x["unit_index"])

    modified: List[Dict[str, Any]] = []
    added: List[Dict[str, Any]] = []
    used_from_ids: set = set()

    from_by_index = {fu["unit_index"]: fu for fu in unmatched_from}
    from_by_title: Dict[str, List[Dict[str, Any]]] = {}
    for fu in unmatched_from:
        t_key = (fu.get("unit_title") or "").strip().lower()
        if t_key:
            from_by_title.setdefault(t_key, []).append(fu)

    for tu in unmatched_to:
        matched_fu: Optional[Dict[str, Any]] = None
        cand_by_idx = from_by_index.get(tu["unit_index"])
        if cand_by_idx and cand_by_idx["id"] not in used_from_ids:
            matched_fu = cand_by_idx
        else:
            t_key = (tu.get("unit_title") or "").strip().lower()
            if t_key and t_key in from_by_title:
                for cand in from_by_title[t_key]:
                    if cand["id"] not in used_from_ids:
                        matched_fu = cand
                        break

        if matched_fu is not None:
            used_from_ids.add(matched_fu["id"])
            mod_item: Dict[str, Any] = {
                "unit_type": tu["unit_type"],
                "from_unit_index": matched_fu["unit_index"],
                "to_unit_index": tu["unit_index"],
                "from_title": matched_fu["unit_title"],
                "to_title": tu["unit_title"],
                "from_sha256": matched_fu["unit_sha256"],
                "to_sha256": tu["unit_sha256"],
            }
            if need_text:
                f_md = str(matched_fu.get("markdown_text") or "")
                t_md = str(tu.get("markdown_text") or "")
                mod_item["from_markdown"] = f_md
                mod_item["to_markdown"] = t_md
                mod_item["unified_diff"] = _build_unified_diff(
                    f_md,
                    t_md,
                    f"{doc_key}@{from_version}:u{matched_fu['unit_index']}",
                    f"{doc_key}@{to_version}:u{tu['unit_index']}",
                    max_lines=max_diff_lines_per_unit,
                )
            modified.append(mod_item)
        else:
            add_item: Dict[str, Any] = {
                "unit_type": tu["unit_type"],
                "unit_index": tu["unit_index"],
                "unit_title": tu["unit_title"],
                "unit_sha256": tu["unit_sha256"],
            }
            if need_text:
                t_md = str(tu.get("markdown_text") or "")
                add_item["to_markdown"] = t_md
                add_item["markdown_text"] = t_md
                add_item["unified_diff"] = _build_unified_diff(
                    "",
                    t_md,
                    "/dev/null",
                    f"{doc_key}@{to_version}:u{tu['unit_index']}",
                    max_lines=max_diff_lines_per_unit,
                )
            added.append(add_item)

    removed: List[Dict[str, Any]] = []
    for fu in unmatched_from:
        if fu["id"] in used_from_ids:
            continue
        rem_item: Dict[str, Any] = {
            "unit_type": fu["unit_type"],
            "unit_index": fu["unit_index"],
            "unit_title": fu["unit_title"],
            "unit_sha256": fu["unit_sha256"],
        }
        if need_text:
            f_md = str(fu.get("markdown_text") or "")
            rem_item["from_markdown"] = f_md
            rem_item["markdown_text"] = f_md
            rem_item["unified_diff"] = _build_unified_diff(
                f_md,
                "",
                f"{doc_key}@{from_version}:u{fu['unit_index']}",
                "/dev/null",
                max_lines=max_diff_lines_per_unit,
            )
        removed.append(rem_item)

    summary = {
        "from_total_units": len(from_units),
        "to_total_units": len(to_units),
        "unchanged": len(unchanged),
        "modified": len(modified),
        "added": len(added),
        "removed": len(removed),
    }

    offset = max(0, int(unit_offset or 0))
    limit = max(1, min(500, int(unit_limit or 50)))

    return {
        "project_id": target_proj,
        "doc_key": doc_key,
        "from_version": from_version,
        "to_version": to_version,
        "from_branch": f_br,
        "to_branch": t_br,
        "from_source_id": f_eff_src,
        "to_source_id": t_eff_src,
        "unit_offset": offset,
        "unit_limit": limit,
        "summary": summary,
        "unchanged": unchanged[offset : offset + limit],
        "modified": modified[offset : offset + limit],
        "added": added[offset : offset + limit],
        "removed": removed[offset : offset + limit],
    }


async def diff_document_versions_async(
    project_id: str,
    doc_key: str,
    from_version: str,
    to_version: str,
    branch: str = "main",
    from_branch: Optional[str] = None,
    to_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    from_source_id: Optional[str] = None,
    to_source_id: Optional[str] = None,
    include_content: bool = False,
    include_line_diff: bool = False,
    ai_summary: bool = False,
    unit_offset: int = 0,
    unit_limit: int = 50,
    approved_only: bool = False,
) -> Dict[str, Any]:
    """Async diff wrapper offloading `difflib.unified_diff` to a worker thread + optional semantic summary."""
    result = await asyncio.to_thread(
        diff_document_versions,
        project_id=project_id,
        doc_key=doc_key,
        from_version=from_version,
        to_version=to_version,
        branch=branch,
        from_branch=from_branch,
        to_branch=to_branch,
        source_id=source_id,
        from_source_id=from_source_id,
        to_source_id=to_source_id,
        include_content=include_content or ai_summary,
        include_line_diff=include_line_diff,
        unit_offset=unit_offset,
        unit_limit=unit_limit,
        approved_only=approved_only,
    )
    if ai_summary:
        s = result["summary"]
        mod_titles = [m.get("to_title") or m.get("from_title") or "" for m in result["modified"]]
        add_titles = [a.get("unit_title") or "" for a in result["added"]]
        rem_titles = [r.get("unit_title") or "" for r in result["removed"]]
        parts = [
            f"Diff {doc_key} ({from_version} -> {to_version}): "
            f"{s['modified']} modified, {s['added']} added, {s['removed']} removed, {s['unchanged']} unchanged."
        ]
        if mod_titles:
            parts.append("Modified sections: " + ", ".join(t for t in mod_titles if t))
        if add_titles:
            parts.append("Added sections: " + ", ".join(t for t in add_titles if t))
        if rem_titles:
            parts.append("Removed sections: " + ", ".join(t for t in rem_titles if t))
        result["ai_semantic_summary"] = " ".join(parts)
        result["provider_used"] = "heuristic_local"
        result["fallback_reason"] = "deterministic_local_summary"
    return result


# =====================================================================
# Non-Destructive Zero-OCR Rollback (AC-DMS-03)
# =====================================================================


async def rollback_document_version(
    project_id: str,
    doc_key: str,
    target_version: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
    activate: bool = True,
    new_version: Optional[str] = None,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
    reason: str = "",
    expected_active_version: Optional[str] = None,
    expected_parent_version: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Non-destructive rollback from `target_version` (searched along branch lineage) into new `vN+1`.

    - 0 OCR calls: clones persisted `document_units.markdown_text` directly.
    - 0 embedding calls for units whose vectors remain live in active/lineage versions;
      only re-embeds hard-deleted units when activating.
    - When `activate=False` (or Q1 `require_doc_approval` applies), creates `status='draft'`
      and does NOT supersede current `active` version or write HSG vectors.
    """
    ensure_doc_versioning_tables()
    (
        target_proj,
        target_branch,
        effective_user_id,
        effective_source,
        effective_scope,
    ) = _resolve_doc_target(
        project_id, branch=branch, source_id=source_id, scope=scope
    )
    ctx_src = _ctx_source_arg(effective_source)
    is_child_src = effective_source not in ("__default__", "__shared__")

    async with _async_doc_lock(target_proj, effective_source, target_branch, doc_key):
        # 1. Inspect current active version on target branch
        current_active: Optional[Dict[str, Any]] = None
        current_active_units: List[Dict[str, Any]] = []
        if not is_child_src or tenant_manager.has_branch(target_proj, target_branch, source_id=ctx_src):
            with tenant_context(target_proj, target_branch, source_id=ctx_src):
                row_act = db.fetchone(
                    "SELECT * FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND status='active' "
                    "ORDER BY created_at DESC LIMIT 1",
                    (target_proj, effective_source, target_branch, doc_key),
                )
                if row_act:
                    current_active = _tag_doc_row(row_act, default_source=effective_source)
                    current_active_units = [
                        dict(u)
                        for u in db.fetchall(
                            "SELECT * FROM document_units "
                            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                            "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                            (target_proj, effective_source, target_branch, doc_key, current_active["version"]),
                        )
                    ]

        # Optimistic lock check
        exp_ver = (
            expected_active_version
            if expected_active_version is not None
            else expected_parent_version
        )
        if exp_ver is not None:
            actual_act = current_active["version"] if current_active else None
            if str(exp_ver).strip() != str(actual_act or ""):
                raise ConflictError(
                    f"Rollback optimistic lock failed for '{doc_key}': "
                    f"expected active version '{exp_ver}', found '{actual_act or '(none)'}'",
                    code="expected_active_version_mismatch",
                    metadata={"expected": exp_ver, "actual": actual_act},
                )

        # 2. Search for target_version across branch lineage
        lineage = _get_doc_branch_lineage(target_proj, target_branch, effective_source)
        if target_branch not in lineage:
            lineage.insert(0, target_branch)

        target_row: Optional[Dict[str, Any]] = None
        found_branch: Optional[str] = None
        target_units: List[Dict[str, Any]] = []

        for cand_br in lineage:
            if is_child_src and not tenant_manager.has_branch(target_proj, cand_br, source_id=ctx_src):
                continue
            cand_row = _fetch_doc_version_row(
                target_proj, cand_br, doc_key, target_version, effective_source, strict_source=True
            )
            if cand_row:
                target_row = cand_row
                found_branch = cand_br
                with tenant_context(target_proj, cand_br, source_id=ctx_src):
                    target_units = [
                        dict(u)
                        for u in db.fetchall(
                            "SELECT * FROM document_units "
                            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                            "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                            (target_proj, effective_source, cand_br, doc_key, target_version),
                        )
                    ]
                break

        if not target_row or not found_branch:
            raise KeyError(
                f"Target version '{target_version}' not found for '{doc_key}' in branch lineage of '{target_branch}' (source '{effective_source}')"
            )

        # 3. Allocate new version vN+1 (or validate explicit new_version)
        d_ver = (
            str(new_version).strip()
            if (new_version and str(new_version).strip())
            else next_doc_version(
                target_proj,
                target_branch,
                doc_key,
                source_id=effective_source,
                scope=target_row["scope"],
            )
        )
        if not is_child_src or tenant_manager.has_branch(target_proj, target_branch, source_id=ctx_src):
            with tenant_context(target_proj, target_branch, source_id=ctx_src):
                dup = db.fetchone(
                    "SELECT id FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND version=?",
                    (target_proj, effective_source, target_branch, doc_key, d_ver),
                )
            if dup:
                raise ConflictError(
                    f"Rollback target version '{d_ver}' already exists for '{doc_key}' on branch '{target_branch}'",
                    code="version_exists",
                )

        # Ensure target branch schema exists
        if is_child_src:
            tenant_manager.ensure_source_branch_schema(
                target_proj,
                effective_source,
                target_branch,
                base_branch=found_branch if found_branch != target_branch else _effective_root_branch(),
                author=actor_username,
                has_doc=True,
            )
        else:
            tenant_manager.ensure_branch_schema(
                target_proj,
                target_branch,
                base_branch=found_branch if found_branch != target_branch else _effective_root_branch(),
                author=actor_username,
                has_doc=True,
                record_lineage=(found_branch != target_branch),
                preserve_existing_base=True,
            )

        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            ensure_doc_versioning_tables()

        eff_scope = str(target_row.get("scope") or effective_scope or "source")
        eff_role = str(target_row.get("doc_role") or "general")
        filename = str(target_row.get("filename") or f"{doc_key}.md")
        file_sha256 = str(target_row.get("file_sha256") or "")
        tag_json = str(target_row.get("tags_json") or '["document"]')

        # Respect activate=False AND Q1 mandatory approval policy
        if not activate:
            effective_activate = False
        elif _should_require_doc_approval(target_proj, eff_scope, eff_role, auth_method=auth_method):
            effective_activate = False
        else:
            effective_activate = True

        new_status = "active" if effective_activate else "draft"
        new_approval_status = "auto_approved" if effective_activate else "draft"
        reused_vectors = 0
        reembedded_units = 0
        all_memory_ids: List[str] = []
        planned_units: List[Dict[str, Any]] = []

        prior_memory_ids: List[str] = []
        prior_hashes: Set[str] = set()
        live_pool_by_sha: Dict[str, List[Tuple[str, str]]] = {}

        if effective_activate:
            # Build live vector lookup pool:
            # 1) target_units' own memory_ids_json (if still alive, e.g., on ancestor branch!)
            for tu in target_units:
                t_sha = str(tu.get("unit_sha256") or "")
                t_mids = [str(m) for m in _parse_json_list(tu.get("memory_ids_json")) if m]
                if t_sha and t_mids:
                    with tenant_context(target_proj, found_branch, source_id=ctx_src):
                        alive = [m for m in t_mids if q.get_mem(m)]
                    if alive:
                        live_pool_by_sha.setdefault(t_sha, []).extend((found_branch, m) for m in alive)

            # 2) current_active_units on target_branch (for unchanged units whose vectors are still live!)
            for cu in current_active_units:
                c_sha = str(cu.get("unit_sha256") or "")
                if c_sha:
                    prior_hashes.add(c_sha)
                c_mids = [str(m) for m in _parse_json_list(cu.get("memory_ids_json")) if m]
                prior_memory_ids.extend(c_mids)
                if c_sha and c_mids and c_sha not in live_pool_by_sha:
                    with tenant_context(target_proj, target_branch, source_id=ctx_src):
                        alive = [m for m in c_mids if q.get_mem(m)]
                    if alive:
                        live_pool_by_sha[c_sha] = [(target_branch, m) for m in alive]

            # 3) Any other active version in branch lineage
            for anc_br in lineage:
                if anc_br in (target_branch, found_branch):
                    continue
                if is_child_src and not tenant_manager.has_branch(target_proj, anc_br, source_id=ctx_src):
                    continue
                with tenant_context(target_proj, anc_br, source_id=ctx_src):
                    anc_act = db.fetchone(
                        "SELECT version FROM document_versions "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                        (target_proj, effective_source, anc_br, doc_key),
                    )
                    if anc_act:
                        anc_units = db.fetchall(
                            "SELECT unit_sha256, memory_ids_json FROM document_units "
                            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                            "AND branch=? AND doc_key=? AND version=?",
                            (target_proj, effective_source, anc_br, doc_key, anc_act["version"]),
                        )
                        for au in anc_units:
                            a_sha = str(au.get("unit_sha256") or "")
                            a_mids = [str(m) for m in _parse_json_list(au.get("memory_ids_json")) if m]
                            if a_sha and a_mids and a_sha not in live_pool_by_sha:
                                alive = [m for m in a_mids if q.get_mem(m)]
                                if alive:
                                    live_pool_by_sha[a_sha] = [(anc_br, m) for m in alive]

            # Clone reusable vectors FIRST (before superseding current_active)
            units_needing_embed: List[Dict[str, Any]] = []
            for idx, tu in enumerate(target_units):
                u_sha = str(tu.get("unit_sha256") or hashlib.sha256(str(tu.get("markdown_text") or "").encode("utf-8")).hexdigest())
                entry = {
                    "unit_index": idx,
                    "unit_type": tu.get("unit_type") or "section",
                    "unit_title": tu.get("unit_title") or f"Unit {idx + 1}",
                    "unit_sha256": u_sha,
                    "markdown_text": tu.get("markdown_text") or "",
                    "memory_ids": [],
                }
                if u_sha in live_pool_by_sha:
                    cloned_ids: List[str] = []
                    for src_br, old_mid in live_pool_by_sha[u_sha]:
                        new_meta = {
                            "source": "document_versioning",
                            "filename": filename,
                            "doc_key": doc_key,
                            "doc_version": d_ver,
                            "unit_index": idx,
                            "unit_title": entry["unit_title"],
                            "unit_type": entry["unit_type"],
                            "project_id": target_proj,
                            "branch": target_branch,
                            "source_id": effective_source,
                            "scope": eff_scope,
                            "doc_role": eff_role,
                            "rollback_from_version": target_version,
                        }
                        cloned_id = await clone_memory_with_vectors(
                            old_mid,
                            effective_user_id,
                            new_meta,
                            source_project_id=target_proj,
                            source_branch=src_br,
                            source_id=ctx_src,
                            scope=eff_scope,
                            doc_role=eff_role,
                        )
                        if cloned_id:
                            cloned_ids.append(cloned_id)
                    if cloned_ids:
                        entry["memory_ids"] = cloned_ids
                        all_memory_ids.extend(cloned_ids)
                        reused_vectors += 1
                    elif entry["markdown_text"].strip():
                        units_needing_embed.append(entry)
                elif entry["markdown_text"].strip():
                    units_needing_embed.append(entry)
                planned_units.append(entry)

            # Supersede current_active & purge its old memories/vectors
            now_ms = int(time.time() * 1000)
            with tenant_context(target_proj, target_branch, source_id=ctx_src):
                if current_active:
                    for old_mid in prior_memory_ids:
                        await vector_store.deleteVectors(old_mid)
                        q.del_mem(old_mid)
                    db.execute(
                        "UPDATE document_versions SET status='superseded', updated_at=? WHERE id=?",
                        (now_ms, current_active["id"]),
                    )
                if len(lineage) > 1:
                    record_memory_tombstone(target_proj, target_branch, "doc", doc_key)

                # Re-embed ONLY units whose vectors were previously hard-deleted
                for entry in units_needing_embed:
                    mids = await _embed_unit_text(
                        unit_md=entry["markdown_text"],
                        unit_index=entry["unit_index"],
                        unit_title=entry["unit_title"],
                        unit_type=entry["unit_type"],
                        filename=filename,
                        file_sha256=file_sha256,
                        doc_key=doc_key,
                        doc_version=d_ver,
                        target_proj=target_proj,
                        target_branch=target_branch,
                        effective_user_id=effective_user_id,
                        effective_source=effective_source,
                        effective_scope=eff_scope,
                        eff_doc_role=eff_role,
                        tag_json=tag_json,
                        author=actor_username,
                    )
                    entry["memory_ids"] = mids
                    all_memory_ids.extend(mids)
                    if mids:
                        reembedded_units += 1
        else:
            # Draft rollback: clone unit text only, ZERO vectors/embeddings, do NOT supersede active
            for idx, tu in enumerate(target_units):
                u_sha = str(tu.get("unit_sha256") or hashlib.sha256(str(tu.get("markdown_text") or "").encode("utf-8")).hexdigest())
                planned_units.append(
                    {
                        "unit_index": idx,
                        "unit_type": tu.get("unit_type") or "section",
                        "unit_title": tu.get("unit_title") or f"Unit {idx + 1}",
                        "unit_sha256": u_sha,
                        "markdown_text": tu.get("markdown_text") or "",
                        "memory_ids": [],
                    }
                )

        # Persist new rollback version row & units
        now_ms = int(time.time() * 1000)
        ver_id = str(uuid.uuid4())
        parent_ver_val = current_active["version"] if current_active else target_version
        summary_txt = str(reason or "").strip() or f"Rollback to {target_version}"

        with tenant_context(target_proj, target_branch, source_id=ctx_src):
            _upsert_document_version_row(
                ver_id=ver_id,
                project_id=target_proj,
                branch=target_branch,
                doc_key=doc_key,
                version=d_ver,
                parent_version=parent_ver_val,
                base_branch=found_branch if found_branch != target_branch else target_row.get("base_branch"),
                filename=filename,
                file_sha256=file_sha256,
                total_units=len(planned_units),
                reused_units=len(planned_units),
                new_units=0,
                deleted_units=0,
                status=new_status,
                created_at=now_ms,
                source_id=effective_source,
                scope=eff_scope,
                doc_role=eff_role,
                title=target_row.get("title"),
                author=actor_username,
                created_by_username=actor_username,
                change_summary=summary_txt,
                tags_json=tag_json,
                folder_path=str(target_row.get("folder_path") or "/"),
                owner=target_row.get("owner") or actor_username,
                approval_status=new_approval_status,
                approved_by=None,
                approved_at=None,
                rollback_from_version=target_version,
                content_mime=str(target_row.get("content_mime") or "text/markdown"),
                raw_blob_path=target_row.get("raw_blob_path"),
                language=str(target_row.get("language") or "en"),
                translation_source_ref=target_row.get("translation_source_ref"),
                supersedes_doc_keys_json=str(target_row.get("supersedes_doc_keys_json") or "[]"),
                archived_at=None,
                updated_at=now_ms,
            )
            for p in planned_units:
                _upsert_document_unit_row(
                    unit_id=str(uuid.uuid4()),
                    project_id=target_proj,
                    branch=target_branch,
                    doc_key=doc_key,
                    version=d_ver,
                    unit_index=p["unit_index"],
                    unit_type=p["unit_type"],
                    unit_title=p["unit_title"],
                    unit_sha256=p["unit_sha256"],
                    markdown_text=p["markdown_text"],
                    memory_ids_json=json.dumps(p.get("memory_ids") or []),
                    source_id=effective_source,
                    scope=eff_scope,
                    doc_role=eff_role,
                )
            db.commit()

        if current_active and effective_activate:
            _delete_doc_fts_safe(
                target_proj, target_branch, effective_source, doc_key, version=current_active["version"]
            )
        if new_status == "active":
            _sync_doc_fts_safe(
                target_proj,
                target_branch,
                effective_source,
                doc_key,
                d_ver,
                filename,
                target_row.get("title"),
                planned_units,
            )

        if effective_activate:
            _hsg_mod.invalidate_query_cache()

        audit_id = _record_audit_safe(
            project_id=target_proj,
            entity_type="document",
            entity_key=doc_key,
            action="rollback",
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id=effective_source,
            branch=target_branch,
            version=d_ver,
            summary=summary_txt,
            before_state={
                "active_version": current_active["version"] if current_active else None,
            },
            after_state={
                "new_version": d_ver,
                "rollback_from_version": target_version,
                "rollback_source_branch": found_branch,
                "status": new_status,
                "approval_status": new_approval_status,
            },
        )

        if effective_activate:
            new_hashes = {p["unit_sha256"] for p in planned_units}
            changed_shas = sorted(prior_hashes - new_hashes) if prior_hashes else sorted(new_hashes)
            await _notify_document_mutated(
                project_id=target_proj,
                doc_key=doc_key,
                source_id=effective_source,
                branch=target_branch,
                changed_unit_sha256s=changed_shas,
                reason="doc_rollback",
            )

        return {
            "status": new_status,
            "approval_status": new_approval_status,
            "project_id": target_proj,
            "source_id": effective_source,
            "branch": target_branch,
            "doc_key": doc_key,
            "new_version": d_ver,
            "doc_version": d_ver,
            "rollback_from_version": target_version,
            "rollback_source_branch": found_branch,
            "parent_version": parent_ver_val,
            "total_units": len(planned_units),
            "ocr_calls": 0,
            "reused_vectors": reused_vectors,
            "reembedded_units": reembedded_units,
            "memory_ids": all_memory_ids,
            "audit_id": audit_id,
        }


# =====================================================================
# Metadata Update, Baseline-Protected Archive & Draft Restore (AC-DMS-04)
# =====================================================================


def update_document_metadata(
    project_id: str,
    doc_key: str,
    version: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    title: Optional[str] = None,
    folder_path: Optional[str] = None,
    tags: Optional[List[str]] = None,
    doc_role: Optional[str] = None,
    scope: Optional[str] = None,
    language: Optional[str] = None,
    translation_source_ref: Optional[str] = None,
    owner_username: Optional[str] = None,
    owner: Optional[str] = None,
    supersedes_doc_keys: Optional[List[str]] = None,
    change_summary: Optional[str] = None,
    expected_state: Optional[str] = None,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
    strict_doc_role: bool = False,
    strict_folder_path: bool = False,
) -> Dict[str, Any]:
    """Update document metadata; resets `approval_status='draft'` when `scope` or `doc_role` changes on a governed doc."""
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=branch or "main",
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    eff_branch = branch if (branch and (":" not in raw_proj or branch != "main")) else parsed_br
    eff_source = parsed_src or "__default__"
    ctx_src = _ctx_source_arg(eff_source)

    with _sync_doc_lock(target_proj, eff_source, eff_branch, doc_key):
        row: Optional[Dict[str, Any]] = None
        if version:
            row = _fetch_doc_version_row(
                target_proj, eff_branch, doc_key, version, parsed_src, strict_source=(parsed_src is not None)
            )
        else:
            with tenant_context(target_proj, eff_branch, source_id=ctx_src):
                r_act = db.fetchone(
                    "SELECT * FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND status='active' "
                    "ORDER BY created_at DESC LIMIT 1",
                    (target_proj, eff_source, eff_branch, doc_key),
                )
                if not r_act:
                    r_act = db.fetchone(
                        "SELECT * FROM document_versions "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND status != 'archived' "
                        "ORDER BY created_at DESC LIMIT 1",
                        (target_proj, eff_source, eff_branch, doc_key),
                    )
                if r_act:
                    row = _tag_doc_row(r_act, default_source=eff_source)

        if not row:
            raise KeyError(
                f"Document '{doc_key}' (version={version or 'latest'}) not found on branch '{eff_branch}' (source '{eff_source}')"
            )

        if expected_state is not None:
            exp = str(expected_state).strip().lower()
            cur_st = str(row.get("status") or "").lower()
            cur_ap = str(row.get("approval_status") or "").lower()
            if exp not in (cur_st, cur_ap):
                raise ConflictError(
                    f"State mismatch for '{doc_key}@{row['version']}': expected '{exp}', got '{cur_st}'/'{cur_ap}'",
                    code="state_mismatch",
                )

        eff_source = row["source_id"]
        ctx_src = _ctx_source_arg(eff_source)
        target_ver = row["version"]

        old_scope = str(row.get("scope") or "source")
        old_role = str(row.get("doc_role") or "general")

        set_clauses: List[str] = []
        set_params: List[Any] = []
        updated_fields: List[str] = []
        before_state: Dict[str, Any] = {}
        after_state: Dict[str, Any] = {}

        def _add_field(col: str, new_val: Any, logical_name: Optional[str] = None) -> None:
            lname = logical_name or col
            set_clauses.append(f"{col}=?")
            set_params.append(new_val)
            updated_fields.append(lname)
            before_state[lname] = row.get(col)
            after_state[lname] = new_val

        if title is not None:
            _add_field("title", str(title).strip())
        if folder_path is not None:
            _add_field("folder_path", normalize_virtual_folder_path(folder_path, strict=strict_folder_path))
        if tags is not None:
            _add_field("tags_json", json.dumps(list(tags)), "tags")
        norm_new_role: Optional[str] = None
        if doc_role is not None:
            norm_new_role = _normalize_doc_role_compat(doc_role, strict=strict_doc_role)
            _add_field("doc_role", norm_new_role)
        if scope is not None:
            _add_field("scope", str(scope).strip() or "source")
        if language is not None:
            _add_field("language", str(language).strip().lower() or "en")
        if translation_source_ref is not None:
            _add_field("translation_source_ref", str(translation_source_ref).strip() or None)
        eff_owner = owner_username if owner_username is not None else owner
        if eff_owner is not None:
            _add_field("owner", str(eff_owner).strip() or None)
        if supersedes_doc_keys is not None:
            _add_field(
                "supersedes_doc_keys_json",
                json.dumps([str(k).strip() for k in supersedes_doc_keys if str(k).strip()]),
                "supersedes_doc_keys",
            )
        if change_summary is not None:
            _add_field("change_summary", str(change_summary))

        new_scope = str(scope).strip() if scope is not None else old_scope
        new_role = norm_new_role if norm_new_role is not None else old_role

        scope_or_role_changed = (new_scope != old_scope) or (new_role != old_role)
        approval_reset = False
        if scope_or_role_changed and (
            _is_governed_doc(target_proj, new_scope, new_role)
            or _is_governed_doc(target_proj, old_scope, old_role)
        ):
            _add_field("approval_status", "draft")
            approval_reset = True

        now_ms = int(time.time() * 1000)
        set_clauses.append("updated_at=?")
        set_params.append(now_ms)
        set_params.append(row["id"])

        with tenant_context(target_proj, eff_branch, source_id=ctx_src):
            db.execute(
                f"UPDATE document_versions SET {', '.join(set_clauses)} WHERE id=?",
                tuple(set_params),
            )
            if doc_role is not None or scope is not None:
                db.execute(
                    "UPDATE document_units SET doc_role=?, scope=? "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND version=?",
                    (new_role, new_scope, target_proj, eff_source, eff_branch, doc_key, target_ver),
                )
            db.commit()
            refreshed = db.fetchone("SELECT * FROM document_versions WHERE id=?", (row["id"],))

        if new_scope == "project_shared":
            tenant_manager.bind_shared_doc(
                target_proj, doc_key, target_source_id="*", binding_role=new_role
            )

        updated_doc = _tag_doc_row(refreshed or row, default_source=eff_source)
        if (title is not None or doc_role is not None or scope is not None) and str(updated_doc.get("status") or "").lower() == "active":
            try:
                with tenant_context(target_proj, eff_branch, source_id=ctx_src):
                    u_rows = db.fetchall(
                        "SELECT unit_index, unit_title, markdown_text FROM document_units "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                        (target_proj, eff_source, eff_branch, doc_key, target_ver),
                    )
                _sync_doc_fts_safe(
                    target_proj,
                    eff_branch,
                    eff_source,
                    doc_key,
                    target_ver,
                    updated_doc.get("filename"),
                    updated_doc.get("title"),
                    u_rows,
                )
            except Exception:
                pass
        updated_doc["is_translation_stale"] = (
            _compute_translation_staleness(updated_doc, target_proj)
            if str(updated_doc.get("translation_source_ref") or "").strip()
            else False
        )

        audit_id = _record_audit_safe(
            project_id=target_proj,
            entity_type="document",
            entity_key=doc_key,
            action="update_metadata",
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id=eff_source,
            branch=eff_branch,
            version=target_ver,
            summary=f"Updated metadata fields: {', '.join(updated_fields)}" if updated_fields else "No metadata changes",
            before_state=before_state,
            after_state=after_state,
        )

        return {
            "status": "updated",
            "project_id": target_proj,
            "source_id": eff_source,
            "branch": eff_branch,
            "doc_key": doc_key,
            "version": target_ver,
            "doc_group": updated_doc.get("doc_group") or resolve_doc_group(updated_doc.get("doc_role")),
            "updated_fields": updated_fields,
            "approval_reset": approval_reset,
            "document": updated_doc,
            "audit_id": audit_id,
        }


# Alias matching plan terminology
patch_document_metadata = update_document_metadata


def _is_pinned_in_frozen_baseline(
    target_proj: str, eff_source: str, eff_branch: str, doc_key: str, version: str
) -> Optional[Dict[str, Any]]:
    """Return frozen/released baseline metadata if `(doc_key, version)` is pinned, else `None`."""
    try:
        root_br = _resolve_project_root_branch(target_proj)
        with tenant_context(target_proj, root_br, source_id=None):
            row = db.fetchone(
                "SELECT b.id AS baseline_id, b.release_tag, b.status AS baseline_status "
                "FROM document_baseline_items bi "
                "JOIN document_baselines b ON b.id = bi.baseline_id "
                "WHERE bi.project_id=? AND COALESCE(bi.source_id, '__default__')=? "
                "AND bi.branch=? AND bi.doc_key=? AND bi.version=? "
                "AND b.status IN ('frozen', 'released') LIMIT 1",
                (target_proj, eff_source, eff_branch, doc_key, version),
            )
            return dict(row) if row else None
    except Exception:
        return None


async def archive_document(
    project_id: str,
    doc_key: str,
    version: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    mode: str = "archive",
    reason: str = "",
    expected_state: Optional[str] = None,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """
    Archive (soft-delete) or deprecate a document version.

    - Raises `ConflictError` (409) if pinned by a `frozen` or `released` baseline.
    - When `mode='archive'`, deletes active HSG memories & vectors, records an explicit
      `doc_delete` tombstone (distinct from normal shadow update tombstones), sets
      `status='archived'` and `archived_at`, and notifies `LearnedRulesProvider`.
    """
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=branch or "main",
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    eff_branch = branch if (branch and (":" not in raw_proj or branch != "main")) else parsed_br
    eff_source = parsed_src or "__default__"
    ctx_src = _ctx_source_arg(eff_source)
    eff_mode = (mode or "archive").strip().lower()
    if eff_mode not in ("archive", "deprecate"):
        raise ValueError(f"Unsupported archive mode '{mode}'; expected 'archive' or 'deprecate'")

    async with _async_doc_lock(target_proj, eff_source, eff_branch, doc_key):
        row: Optional[Dict[str, Any]] = None
        if version:
            row = _fetch_doc_version_row(
                target_proj, eff_branch, doc_key, version, parsed_src, strict_source=(parsed_src is not None)
            )
        else:
            with tenant_context(target_proj, eff_branch, source_id=ctx_src):
                r_act = db.fetchone(
                    "SELECT * FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND status='active' "
                    "ORDER BY created_at DESC LIMIT 1",
                    (target_proj, eff_source, eff_branch, doc_key),
                )
                if not r_act:
                    r_act = db.fetchone(
                        "SELECT * FROM document_versions "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND status != 'archived' "
                        "ORDER BY created_at DESC LIMIT 1",
                        (target_proj, eff_source, eff_branch, doc_key),
                    )
                if r_act:
                    row = _tag_doc_row(r_act, default_source=eff_source)

        if not row:
            raise KeyError(
                f"Document '{doc_key}' (version={version or 'active'}) not found on branch '{eff_branch}' (source '{eff_source}')"
            )

        if expected_state is not None:
            exp = str(expected_state).strip().lower()
            cur_st = str(row.get("status") or "").lower()
            if exp != cur_st:
                raise ConflictError(
                    f"State mismatch for '{doc_key}@{row['version']}': expected '{exp}', got '{cur_st}'",
                    code="state_mismatch",
                )

        eff_source = row["source_id"]
        ctx_src = _ctx_source_arg(eff_source)
        target_ver = row["version"]

        # Frozen / Released baseline protection (409 ConflictError)
        pinned = _is_pinned_in_frozen_baseline(
            target_proj, eff_source, eff_branch, doc_key, target_ver
        )
        if pinned is not None:
            raise ConflictError(
                f"Cannot {eff_mode} document '{doc_key}' version '{target_ver}': "
                f"pinned by {pinned['baseline_status']} baseline '{pinned['release_tag']}'",
                code="pinned_in_baseline",
                metadata=pinned,
            )

        now_ms = int(time.time() * 1000)
        deleted_mids: List[str] = []
        unit_hashes: List[str] = []

        if eff_mode == "deprecate":
            with tenant_context(target_proj, eff_branch, source_id=ctx_src):
                db.execute(
                    "UPDATE document_versions SET status='deprecated', updated_at=? WHERE id=?",
                    (now_ms, row["id"]),
                )
                db.commit()
            _delete_doc_fts_safe(target_proj, eff_branch, eff_source, doc_key, version=target_ver)
            new_status = "deprecated"
        else:
            with tenant_context(target_proj, eff_branch, source_id=ctx_src):
                unit_rows = db.fetchall(
                    "SELECT id, unit_sha256, memory_ids_json FROM document_units "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND version=?",
                    (target_proj, eff_source, eff_branch, doc_key, target_ver),
                )
                for u in unit_rows:
                    if u.get("unit_sha256"):
                        unit_hashes.append(str(u["unit_sha256"]))
                    for mid in _parse_json_list(u.get("memory_ids_json")):
                        if mid:
                            deleted_mids.append(str(mid))

                for mid in deleted_mids:
                    await vector_store.deleteVectors(mid)
                    q.del_mem(mid)

                db.execute(
                    "UPDATE document_units SET memory_ids_json='[]' "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND version=?",
                    (target_proj, eff_source, eff_branch, doc_key, target_ver),
                )
                db.execute(
                    "UPDATE document_versions SET status='archived', archived_at=?, updated_at=? WHERE id=?",
                    (now_ms, now_ms, row["id"]),
                )
                # Explicit delete tombstone (distinct from normal shadow update tombstones)
                record_memory_tombstone(
                    target_proj, eff_branch, "doc_delete", f"{eff_source}::{doc_key}"
                )
                record_memory_tombstone(target_proj, eff_branch, "doc", doc_key)
                db.commit()

            _delete_doc_fts_safe(target_proj, eff_branch, eff_source, doc_key, version=target_ver)
            _hsg_mod.invalidate_query_cache()
            new_status = "archived"

            await _notify_document_mutated(
                project_id=target_proj,
                doc_key=doc_key,
                source_id=eff_source,
                branch=eff_branch,
                changed_unit_sha256s=unit_hashes,
                reason="doc_archived",
            )

        audit_id = _record_audit_safe(
            project_id=target_proj,
            entity_type="document",
            entity_key=doc_key,
            action=eff_mode,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id=eff_source,
            branch=eff_branch,
            version=target_ver,
            summary=reason or f"{eff_mode.capitalize()}d {doc_key}@{target_ver}",
            before_state={"status": row.get("status")},
            after_state={"status": new_status, "deleted_memories": len(deleted_mids)},
        )

        return {
            "status": new_status,
            "project_id": target_proj,
            "source_id": eff_source,
            "branch": eff_branch,
            "doc_key": doc_key,
            "version": target_ver,
            "deleted_memories": len(deleted_mids),
            "archived_at": now_ms if eff_mode == "archive" else None,
            "audit_id": audit_id,
        }


# Alias matching plan terminology
archive_or_deprecate_document = archive_document


def restore_document(
    project_id: str,
    doc_key: str,
    version: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
    reason: str = "",
) -> Dict[str, Any]:
    """
    Restore an `archived` (or `deprecated`) document version to `status='draft'`, `approval_status='draft'`.

    Remains completely unindexed in HSG until explicitly published via `activate_document_version()`.
    """
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=branch or "main",
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    eff_branch = branch if (branch and (":" not in raw_proj or branch != "main")) else parsed_br
    eff_source = parsed_src or "__default__"
    ctx_src = _ctx_source_arg(eff_source)

    with _sync_doc_lock(target_proj, eff_source, eff_branch, doc_key):
        row: Optional[Dict[str, Any]] = None
        if version:
            row = _fetch_doc_version_row(
                target_proj, eff_branch, doc_key, version, parsed_src, strict_source=(parsed_src is not None)
            )
        else:
            with tenant_context(target_proj, eff_branch, source_id=ctx_src):
                r_arch = db.fetchone(
                    "SELECT * FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND status IN ('archived', 'deprecated') "
                    "ORDER BY COALESCE(archived_at, updated_at, created_at) DESC LIMIT 1",
                    (target_proj, eff_source, eff_branch, doc_key),
                )
                if r_arch:
                    row = _tag_doc_row(r_arch, default_source=eff_source)

        if not row:
            raise KeyError(
                f"Archived document '{doc_key}' (version={version or 'latest'}) not found on branch '{eff_branch}' (source '{eff_source}')"
            )

        eff_source = row["source_id"]
        ctx_src = _ctx_source_arg(eff_source)
        target_ver = row["version"]
        now_ms = int(time.time() * 1000)

        with tenant_context(target_proj, eff_branch, source_id=ctx_src):
            db.execute(
                "UPDATE document_versions "
                "SET status='draft', approval_status='draft', archived_at=NULL, updated_at=? "
                "WHERE id=?",
                (now_ms, row["id"]),
            )
            db.execute(
                "DELETE FROM memory_overlay_tombstones "
                "WHERE project_id=? AND branch=? AND target_type='doc_delete' AND target_key=?",
                (target_proj, eff_branch, f"{eff_source}::{doc_key}"),
            )
            db.commit()

        audit_id = _record_audit_safe(
            project_id=target_proj,
            entity_type="document",
            entity_key=doc_key,
            action="restore",
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id=eff_source,
            branch=eff_branch,
            version=target_ver,
            summary=reason or f"Restored {doc_key}@{target_ver} to draft",
            before_state={"status": row.get("status")},
            after_state={"status": "draft", "approval_status": "draft"},
        )

        return {
            "status": "draft",
            "approval_status": "draft",
            "project_id": target_proj,
            "source_id": eff_source,
            "branch": eff_branch,
            "doc_key": doc_key,
            "version": target_ver,
            "audit_id": audit_id,
        }


# =====================================================================
# Cross-Version History Search (AC-DMS-08)
# =====================================================================


def _extract_snippet(text: str, needle: str, radius: int = 100) -> str:
    if not text:
        return ""
    idx = text.lower().find(needle.lower())
    if idx < 0:
        return text[: radius * 2].strip()
    start = max(0, idx - radius)
    end = min(len(text), idx + len(needle) + radius)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return f"{prefix}{text[start:end].strip()}{suffix}"


def search_document_history(
    project_id: str,
    q: str,
    doc_key: Optional[str] = None,
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
    include_superseded: bool = True,
    limit: int = 50,
    doc_role: Optional[str] = None,
    doc_roles: Optional[Sequence[str]] = None,
    doc_group: Optional[str] = None,
    doc_groups: Optional[Sequence[str]] = None,
    folder_path: Optional[str] = None,
    folder_prefix: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Search across all non-archived `document_units.markdown_text` with SQL LIKE metacharacter escaping."""
    ensure_doc_versioning_tables()
    term = str(q or "").strip()
    if not term:
        return []

    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=branch or _effective_root_branch(),
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    eff_branch = branch if branch is not None else (parsed_br if ":" in raw_proj else None)
    eff_source = parsed_src.strip() if parsed_src and str(parsed_src).strip() else None
    is_child_src = bool(eff_source and eff_source not in ("__default__", "__shared__"))
    ctx_src = _ctx_source_arg(eff_source)
    eff_limit = max(1, min(500, int(limit or 50)))

    escaped_like = f"%{_escape_like(term)}%"

    clauses = [
        "du.project_id = ?",
        "dv.status != 'archived'",
        "LOWER(du.markdown_text) LIKE LOWER(?) ESCAPE '\\'",
    ]
    params: List[Any] = [target_proj, escaped_like]

    if not include_superseded:
        clauses.append("dv.status != 'superseded'")
    if doc_key:
        clauses.append("du.doc_key = ?")
        params.append(doc_key)
    if eff_source:
        clauses.append("COALESCE(du.source_id, '__default__') = ?")
        params.append(eff_source)
    if eff_branch:
        clauses.append("du.branch = ?")
        params.append(eff_branch)

    has_group_filter, valid_target_groups, expanded_group_roles = _expand_group_filter(
        doc_group, doc_groups
    )
    if has_group_filter:
        if not valid_target_groups:
            return []
        if "11-general" in valid_target_groups:
            excluded_roles = sorted(ALL_DOC_ROLE_IDS - expanded_group_roles)
            if excluded_roles:
                ph = ",".join("?" for _ in excluded_roles)
                clauses.append(f"LOWER(COALESCE(dv.doc_role, 'general')) NOT IN ({ph})")
                params.extend(excluded_roles)
        else:
            inc_roles = sorted(expanded_group_roles)
            ph = ",".join("?" for _ in inc_roles)
            clauses.append(f"LOWER(COALESCE(dv.doc_role, 'general')) IN ({ph})")
            params.extend(inc_roles)

    if doc_role and str(doc_role).strip():
        clauses.append("LOWER(COALESCE(dv.doc_role, 'general')) = ?")
        params.append(str(doc_role).strip().lower())
    if doc_roles:
        clean_roles = sorted({str(r).strip().lower() for r in doc_roles if str(r or "").strip()})
        if clean_roles:
            ph = ",".join("?" for _ in clean_roles)
            clauses.append(f"LOWER(COALESCE(dv.doc_role, 'general')) IN ({ph})")
            params.extend(clean_roles)

    if folder_path and str(folder_path).strip():
        norm_fp = normalize_virtual_folder_path(folder_path, strict=False)
        clauses.append("COALESCE(dv.folder_path, '/') = ?")
        params.append(norm_fp)
    if folder_prefix and str(folder_prefix).strip():
        norm_pref = normalize_virtual_folder_path(folder_prefix, strict=False)
        if norm_pref != "/":
            clauses.append(
                "(COALESCE(dv.folder_path, '/') = ? OR COALESCE(dv.folder_path, '/') LIKE ? ESCAPE '\\')"
            )
            params.extend([norm_pref, f"{_escape_like(norm_pref)}/%"])

    sql = (
        "SELECT du.id, du.project_id, du.branch, du.doc_key, du.version, du.unit_index, "
        "du.unit_type, du.unit_title, du.unit_sha256, du.markdown_text, "
        "COALESCE(du.source_id, '__default__') AS source_id, "
        "COALESCE(dv.doc_role, 'general') AS doc_role, "
        "COALESCE(dv.folder_path, '/') AS folder_path, "
        "dv.status, dv.approval_status, dv.created_at "
        "FROM document_units du "
        "JOIN document_versions dv ON "
        "dv.project_id = du.project_id "
        "AND COALESCE(dv.source_id, '__default__') = COALESCE(du.source_id, '__default__') "
        "AND dv.branch = du.branch "
        "AND dv.doc_key = du.doc_key "
        "AND dv.version = du.version "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY dv.created_at DESC, du.unit_index ASC LIMIT ?"
    )
    query_params = tuple(params + [eff_limit])

    branches_to_scan: List[str] = []
    if eff_branch:
        if not is_child_src or tenant_manager.has_branch(target_proj, eff_branch, source_id=ctx_src):
            branches_to_scan = [eff_branch]
    else:
        registered = tenant_manager.list_project_branches(target_proj, source_id=ctx_src)
        if registered:
            branches_to_scan = list(registered)
        elif not is_child_src:
            branches_to_scan = []

    raw_hits: List[Dict[str, Any]] = []
    has_meta_filters = bool(
        has_group_filter
        or (doc_role and str(doc_role).strip())
        or doc_roles
        or (folder_path and str(folder_path).strip())
        or (folder_prefix and str(folder_prefix).strip())
    )
    term_low = term.lower()

    def _run_sql_history_scan(br_arg: Optional[str], extra_clause: Optional[str] = None) -> List[Dict[str, Any]]:
        if extra_clause:
            eff_sql = sql.replace(
                "dv.status != 'archived'",
                f"dv.status != 'archived' AND {extra_clause}",
                1,
            )
        else:
            eff_sql = sql
        if br_arg is not None:
            with tenant_context(target_proj, br_arg, source_id=ctx_src):
                return db.fetchall(eff_sql, query_params)
        with tenant_context(None):
            return db.fetchall(eff_sql, query_params)

    if branches_to_scan:
        for br in branches_to_scan:
            used_fts = False
            if not has_meta_filters and doc_fts.is_fts5_available(db):
                fts_window = max(eff_limit * 4, 200)
                fts_rows = doc_fts.search_unit_matches_fts_or_none(
                    db,
                    target_proj,
                    br,
                    term,
                    limit=fts_window,
                    source_id=eff_source,
                    doc_key=doc_key,
                )
                if fts_rows is not None:
                    exact_active = [
                        r for r in fts_rows if term_low in str(r.get("markdown_text") or "").lower()
                    ]
                    if len(fts_rows) < fts_window or len(exact_active) >= eff_limit:
                        raw_hits.extend(exact_active)
                        if include_superseded:
                            raw_hits.extend(_run_sql_history_scan(br, "dv.status != 'active'"))
                        used_fts = True
            if not used_fts:
                raw_hits.extend(_run_sql_history_scan(br))
    elif not is_child_src:
        raw_hits.extend(_run_sql_history_scan(None))

    deduped: List[Dict[str, Any]] = []
    seen_ids: Set[Any] = set()
    for h in raw_hits:
        hid = h.get("id")
        if hid in seen_ids:
            continue
        seen_ids.add(hid)
        hit_role = _normalize_doc_role_compat(h.get("doc_role"), strict=False)
        deduped.append(
            {
                "doc_key": h.get("doc_key"),
                "version": h.get("version"),
                "branch": h.get("branch"),
                "source_id": h.get("source_id") or "__default__",
                "doc_role": hit_role,
                "doc_group": resolve_doc_group(hit_role),
                "folder_path": h.get("folder_path") or "/",
                "status": h.get("status"),
                "approval_status": h.get("approval_status") or "auto_approved",
                "unit_index": h.get("unit_index"),
                "unit_type": h.get("unit_type"),
                "unit_title": h.get("unit_title"),
                "unit_sha256": h.get("unit_sha256"),
                "snippet": _extract_snippet(str(h.get("markdown_text") or ""), term),
                "created_at": h.get("created_at"),
            }
        )

    deduped.sort(key=lambda x: (int(x.get("created_at") or 0), -int(x.get("unit_index") or 0)), reverse=True)
    return deduped[:eff_limit]


# =====================================================================
# Batch / ZIP Upload Helper (AC-DMS-08)
# =====================================================================


def _load_project_folder_mapping(project_id: Optional[str]) -> Dict[str, str]:
    """Best-effort lookup of saved custom ``folder_mapping`` for ``project_id``."""
    proj = str(project_id or "").strip()
    if not proj:
        return {}
    try:
        from .workspace_guard import get_project_workspace_binding

        binding = get_project_workspace_binding(proj)
        if not isinstance(binding, dict):
            return {}
        raw_fm = binding.get("folder_mapping")
        if isinstance(raw_fm, dict):
            return {
                str(k): str(v)
                for k, v in raw_fm.items()
                if isinstance(k, str) and isinstance(v, str)
            }
    except Exception:
        pass
    return {}


async def upload_batch_documents(
    files: List[Tuple[str, bytes]],
    project_id: str = "default",
    branch: str = "main",
    source_id: Optional[str] = None,
    scope: str = "source",
    doc_role: str = "general",
    folder_path: str = "/",
    initial_status: Optional[str] = None,
    actor_username: str = "system",
    auth_method: Optional[str] = None,
    relative_paths: Optional[Sequence[Optional[str]]] = None,
    preserve_subfolders: bool = True,
    folder_mode: Optional[str] = None,
    file_overrides: Optional[Union[Dict[str, Dict[str, Any]], Sequence[Optional[Dict[str, Any]]]]] = None,
    custom_folder_mappings: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Safely ingest multiple files or ZIP archives (with ZIP-bomb & magic-byte validation).

    Supports:
    - ``folder_mode``: ``"taxonomy"`` (auto-classify into ``/{group_id}``),
      ``"preserve"`` (preserve relative subfolders under ``folder_path``),
      or ``"flat"`` (place all files directly in ``folder_path``).
    - ``file_overrides``: per-file ``{doc_role, folder_path}`` overrides keyed by
      relative path / filename (dict) or aligned by index (sequence). Per-file
      overrides are strictly validated via ``normalize_doc_role(strict=True)``
      and ``normalize_virtual_folder_path(strict=True)`` (INV-DOC-07).
    """
    ensure_doc_versioning_tables()
    if folder_mode is not None and str(folder_mode).strip():
        eff_folder_mode = str(folder_mode).strip().lower()
        if eff_folder_mode not in ("taxonomy", "preserve", "flat"):
            raise ValueError(
                f"Invalid folder_mode: {folder_mode!r}. Expected 'taxonomy', 'preserve', or 'flat'."
            )
    else:
        eff_folder_mode = "preserve" if preserve_subfolders else "flat"

    base_folder = normalize_virtual_folder_path(folder_path, strict=True)
    default_role = _normalize_doc_role_compat(doc_role, strict=False)

    # Normalize dict-based file_overrides keys (POSIX, no leading slash)
    overrides_by_key: Dict[str, Dict[str, Any]] = {}
    overrides_by_idx: Optional[Sequence[Optional[Dict[str, Any]]]] = None
    if isinstance(file_overrides, dict):
        for raw_k, ov_val in file_overrides.items():
            if not isinstance(ov_val, dict):
                continue
            norm_k = str(raw_k or "").replace("\\", "/").strip().lstrip("/")
            if norm_k:
                overrides_by_key[norm_k] = ov_val
    elif file_overrides is not None:
        overrides_by_idx = file_overrides

    expanded: List[Tuple[str, bytes, str, str, Optional[Dict[str, Any]]]] = []
    errors: List[Dict[str, Any]] = []

    def _lookup_override(rel_key: str, fname_only: str, src_idx: int) -> Optional[Dict[str, Any]]:
        norm_rel = str(rel_key or "").replace("\\", "/").strip().lstrip("/")
        if norm_rel and norm_rel in overrides_by_key:
            return overrides_by_key[norm_rel]
        if fname_only and fname_only in overrides_by_key:
            return overrides_by_key[fname_only]
        if overrides_by_idx is not None and 0 <= src_idx < len(overrides_by_idx):
            cand = overrides_by_idx[src_idx]
            if isinstance(cand, dict):
                return cand
        return None

    def _join_preserve_folder(sub_dir: str) -> str:
        clean_sub = (sub_dir or "").replace("\\", "/").strip("/")
        if not clean_sub or clean_sub == ".":
            return base_folder
        if base_folder == "/":
            return normalize_virtual_folder_path(f"/{clean_sub}", strict=True)
        return normalize_virtual_folder_path(f"{base_folder}/{clean_sub}", strict=True)

    for idx, (fname, data) in enumerate(files):
        if not fname:
            continue
        rel_hint = ""
        if relative_paths is not None and idx < len(relative_paths) and relative_paths[idx]:
            rel_hint = str(relative_paths[idx]).replace("\\", "/").strip().lstrip("/")
        if fname.lower().endswith(".zip"):
            try:
                entry_names = validate_zip_archive(data)
            except Exception as exc:
                errors.append({"filename": fname, "error": str(exc)})
                continue
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for ename in entry_names:
                    info = zf.getinfo(ename)
                    if info.is_dir():
                        continue
                    base_name = Path(ename).name
                    if base_name.startswith(".") or base_name.startswith("__MACOSX"):
                        continue
                    sub_dir = Path(ename).parent.as_posix()
                    ov = _lookup_override(ename, base_name, idx)
                    expanded.append((base_name, zf.read(info), sub_dir, ename, ov))
        else:
            clean_name = Path(rel_hint or fname).name
            sub_dir = Path(rel_hint).parent.as_posix() if rel_hint and "/" in rel_hint else ""
            ov = _lookup_override(rel_hint or clean_name, clean_name, idx)
            expanded.append((clean_name, data, sub_dir, rel_hint or clean_name, ov))

    target_proj, target_branch, _, eff_source, eff_scope = _resolve_doc_target(
        project_id, branch=branch, source_id=source_id, scope=scope
    )
    ctx_src = _ctx_source_arg(eff_source)
    eff_folder_mapping = (
        custom_folder_mappings
        if custom_folder_mappings is not None
        else _load_project_folder_mapping(target_proj)
    )

    uploaded: List[Dict[str, Any]] = []
    skipped_unchanged: List[Dict[str, Any]] = []
    batch_used_keys: Set[str] = set()

    for fname, fbytes, sub_dir, rel_hint, ov in expanded:
        try:
            validate_upload_bytes(fname, fbytes)
        except Exception as exc:
            errors.append({"filename": rel_hint or fname, "error": str(exc)})
            continue

        # Resolve per-file doc_role & folder_path strictly per INV-DOC-07
        try:
            has_ov_role = bool(ov and ov.get("doc_role") is not None and str(ov.get("doc_role")).strip())
            has_ov_folder = bool(ov and ov.get("folder_path") is not None and str(ov.get("folder_path")).strip())

            ov_role: Optional[str] = None
            if has_ov_role:
                ov_role = normalize_doc_role(ov["doc_role"], strict=True)

            ov_folder: Optional[str] = None
            if has_ov_folder:
                ov_folder = normalize_virtual_folder_path(ov["folder_path"], strict=True)

            if eff_folder_mode == "taxonomy":
                cls = classify_document_path(
                    rel_hint or fname,
                    custom_folder_mappings=eff_folder_mapping,
                )
                if ov_role is not None:
                    eff_file_role = ov_role
                elif cls.get("matched_rule") != "fallback:general" and cls.get("suggested_doc_role") != "general":
                    eff_file_role = str(cls["suggested_doc_role"])
                elif default_role != "general":
                    eff_file_role = default_role
                else:
                    eff_file_role = str(cls.get("suggested_doc_role") or "general")

                if ov_folder is not None:
                    f_folder = ov_folder
                elif ov_role is not None:
                    f_folder = default_folder_for_role(eff_file_role)
                elif cls.get("matched_rule") != "fallback:general":
                    f_folder = str(cls["suggested_folder_path"])
                else:
                    f_folder = default_folder_for_role(eff_file_role)
            elif eff_folder_mode == "preserve":
                eff_file_role = ov_role if ov_role is not None else default_role
                f_folder = ov_folder if ov_folder is not None else _join_preserve_folder(sub_dir)
            else:  # flat
                eff_file_role = ov_role if ov_role is not None else default_role
                f_folder = ov_folder if ov_folder is not None else base_folder
        except Exception as exc:
            errors.append({"filename": rel_hint or fname, "error": str(exc)})
            continue

        explicit_key = (
            str(ov["doc_key"]).strip()
            if (ov and ov.get("doc_key") is not None and str(ov.get("doc_key")).strip())
            else None
        )
        d_key = derive_doc_key(fname, explicit_doc_key=explicit_key)
        if explicit_key is None and d_key in batch_used_keys and "/" in (rel_hint or ""):
            rel_no_ext = str(Path(rel_hint).with_suffix("")).replace("/", "_")
            disambig = derive_doc_key(fname, explicit_doc_key=rel_no_ext)[:128].strip("_-")
            if disambig:
                d_key = disambig
        batch_used_keys.add(d_key)
        f_sha = hashlib.sha256(fbytes).hexdigest()
        eff_file_group = resolve_group_from_folder_path(f_folder) or resolve_doc_group(eff_file_role)

        # Skip if identical file_sha256 is already active on target
        already_same = False
        if eff_source in ("__default__", "__shared__") or tenant_manager.has_branch(
            target_proj, target_branch, source_id=ctx_src
        ):
            with tenant_context(target_proj, target_branch, source_id=ctx_src):
                existing = db.fetchone(
                    "SELECT version, file_sha256 FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                    (target_proj, eff_source, target_branch, d_key),
                )
            if existing and existing.get("file_sha256") == f_sha:
                already_same = True
                skipped_unchanged.append(
                    {
                        "filename": rel_hint or fname,
                        "doc_key": d_key,
                        "version": existing["version"],
                        "folder_path": f_folder,
                        "doc_role": eff_file_role,
                        "doc_group": eff_file_group,
                    }
                )

        if already_same:
            continue

        try:
            res = await ingest_document_versioned(
                filename=fname,
                file_bytes=fbytes,
                project_id=target_proj,
                branch=target_branch,
                source_id=eff_source,
                scope=eff_scope,
                doc_role=eff_file_role,
                doc_key=d_key,
                folder_path=f_folder,
                title=(str(ov["title"]).strip() if (ov and ov.get("title")) else None),
                initial_status=initial_status,
                created_by_username=actor_username,
                author=actor_username,
                auth_method=auth_method,
                strict_doc_role=has_ov_role,
                strict_folder_path=has_ov_folder,
            )
            uploaded.append(
                {
                    "filename": rel_hint or fname,
                    "doc_key": res["doc_key"],
                    "doc_version": res["doc_version"],
                    "status": res["status"],
                    "folder_path": f_folder,
                    "doc_role": eff_file_role,
                    "doc_group": eff_file_group,
                }
            )
        except Exception as exc:
            errors.append({"filename": rel_hint or fname, "error": str(exc)})

    return {
        "status": "completed" if not errors else "partial",
        "uploaded": uploaded,
        "skipped_unchanged": skipped_unchanged,
        "errors": errors,
    }


# =====================================================================
# Pre-Drop Reversible Branch Document Promotion (AC-DMS-07)
# =====================================================================


async def _capture_memories_snapshot(
    target_proj: str, target_branch: str, ctx_src: Optional[str], memory_ids: List[str]
) -> List[Dict[str, Any]]:
    """Capture complete `memories` rows + `vectors` for zero-reembed rollback restoration."""
    captured: List[Dict[str, Any]] = []
    if not memory_ids:
        return captured
    with tenant_context(target_proj, target_branch, source_id=ctx_src):
        for mid in memory_ids:
            row = q.get_mem(mid)
            if not row:
                continue
            vecs = await vector_store.getVectorsById(mid)
            captured.append(
                {
                    "mem": dict(row),
                    "vectors": [
                        {
                            "sector": vr.sector,
                            "vector": list(vr.vector) if not isinstance(vr.vector, (bytes, bytearray)) else bytes(vr.vector),
                            "dim": vr.dim,
                            "user_id": row.get("user_id") or "",
                        }
                        for vr in vecs
                    ],
                }
            )
    return captured


async def promote_branch_documents(
    project_id: str,
    source_branch: str,
    target_branch: str = "main",
    source_id: Optional[str] = None,
    dry_run: bool = False,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """
    Promote active/approved documents, explicit delete tombstones, and approved/verified
    requirements from `source_branch` to `target_branch`.

    MUST run BEFORE `GraphStore.promote_branch_to_root()` drops the source branch schema.
    Returns a complete `promotion_snapshot` so `rollback_promoted_documents()` can cleanly
    revert all target mutations if graph promotion fails.
    """
    ensure_doc_versioning_tables()
    raw_proj = (project_id or "default").strip() or "default"
    arg_src = str(source_id).strip() or None if source_id is not None else None
    target_proj, parsed_src, _ = parse_tenant_spec(
        raw_proj, default_branch=source_branch, default_source=arg_src
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src

    eff_source_filter = parsed_src.strip() if parsed_src and str(parsed_src).strip() else None
    ctx_src = _ctx_source_arg(eff_source_filter)
    is_child_src = bool(eff_source_filter and eff_source_filter not in ("__default__", "__shared__"))

    if source_branch == target_branch:
        raise ValueError("source_branch and target_branch must differ for document promotion")

    # 1. Read candidate active/approved docs + explicit delete tombstones from source_branch
    src_docs: List[Dict[str, Any]] = []
    src_units_map: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}  # (src_id, doc_key, ver) -> units
    explicit_deletes: Set[Tuple[str, str]] = set()  # (src_id, doc_key)

    has_src_branch = (
        tenant_manager.has_branch(target_proj, source_branch, source_id=ctx_src)
        if is_child_src
        else True
    )

    if has_src_branch:
        with tenant_context(target_proj, source_branch, source_id=ctx_src):
            clauses = ["project_id=?", "branch=?", "status IN ('active', 'approved')"]
            params: List[Any] = [target_proj, source_branch]
            if eff_source_filter:
                clauses.append("COALESCE(source_id, '__default__')=?")
                params.append(eff_source_filter)
            rows = db.fetchall(
                f"SELECT * FROM document_versions WHERE {' AND '.join(clauses)} ORDER BY created_at DESC",
                tuple(params),
            )
            seen_keys: Set[Tuple[str, str]] = set()
            for r in rows:
                tagged = _tag_doc_row(r, default_source=eff_source_filter or "__default__")
                k = (tagged["source_id"], tagged["doc_key"])
                if k in seen_keys:
                    continue
                seen_keys.add(k)
                src_docs.append(tagged)
                units = [
                    dict(u)
                    for u in db.fetchall(
                        "SELECT * FROM document_units "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                        (target_proj, tagged["source_id"], source_branch, tagged["doc_key"], tagged["version"]),
                    )
                ]
                src_units_map[(tagged["source_id"], tagged["doc_key"], tagged["version"])] = units

            # Collect ONLY explicit delete tombstones (`target_type='doc_delete'`), ignoring shadow `target_type='doc'`!
            tomb_map = get_memory_tombstones(target_proj, source_branch)
            for del_token in tomb_map.get("doc_delete", set()):
                if "::" in del_token:
                    d_src, d_key = del_token.split("::", 1)
                else:
                    d_src, d_key = (eff_source_filter or "__default__"), del_token
                if eff_source_filter and d_src != eff_source_filter:
                    continue
                if (d_src, d_key) not in seen_keys:
                    explicit_deletes.add((d_src, d_key))

    # Collect approved/verified requirements on source_branch (from _PROJECT_ROOT_TABLES)
    src_reqs: List[Dict[str, Any]] = []
    root_br = _resolve_project_root_branch(target_proj)
    try:
        with tenant_context(target_proj, root_br, source_id=None):
            req_rows = db.fetchall(
                "SELECT * FROM requirements "
                "WHERE project_id=? AND branch=? AND status IN ('approved', 'verified')",
                (target_proj, source_branch),
            )
            src_reqs = [dict(r) for r in req_rows]
    except Exception:
        src_reqs = []

    # 2. Plan promotions & deletions against target_branch
    planned_promotions: List[Dict[str, Any]] = []
    skipped_unchanged: List[Dict[str, Any]] = []
    planned_deletions: List[Dict[str, Any]] = []

    for sdoc in src_docs:
        d_src = sdoc["source_id"]
        d_key = sdoc["doc_key"]
        d_ctx = _ctx_source_arg(d_src)
        target_active: Optional[Dict[str, Any]] = None
        if d_src in ("__default__", "__shared__") or tenant_manager.has_branch(
            target_proj, target_branch, source_id=d_ctx
        ):
            with tenant_context(target_proj, target_branch, source_id=d_ctx):
                row_ta = db.fetchone(
                    "SELECT * FROM document_versions "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                    (target_proj, d_src, target_branch, d_key),
                )
                if row_ta:
                    target_active = _tag_doc_row(row_ta, default_source=d_src)

        if target_active and target_active.get("file_sha256") == sdoc.get("file_sha256"):
            skipped_unchanged.append(
                {
                    "source_id": d_src,
                    "doc_key": d_key,
                    "source_version": sdoc["version"],
                    "target_version": target_active["version"],
                }
            )
            continue

        # Determine target version (reuse source version if unused on target, else next_doc_version)
        cand_ver = sdoc["version"]
        with tenant_context(target_proj, target_branch, source_id=d_ctx):
            ver_collision = db.fetchone(
                "SELECT id FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND doc_key=? AND version=?",
                (target_proj, d_src, target_branch, d_key, cand_ver),
            )
        if ver_collision:
            cand_ver = next_doc_version(
                target_proj, target_branch, d_key, source_id=d_src, scope=sdoc["scope"]
            )

        req_approval = _should_require_doc_approval(
            target_proj, sdoc["scope"], sdoc["doc_role"], auth_method=auth_method
        )
        planned_status = "draft" if req_approval else "active"
        planned_promotions.append(
            {
                "source_id": d_src,
                "doc_key": d_key,
                "source_version": sdoc["version"],
                "target_version": cand_ver,
                "target_status": planned_status,
                "supersedes_version": target_active["version"] if (target_active and planned_status == "active") else None,
                "_src_doc": sdoc,
                "_target_active": target_active,
            }
        )

    for del_src, del_key in sorted(explicit_deletes):
        d_ctx = _ctx_source_arg(del_src)
        with tenant_context(target_proj, target_branch, source_id=d_ctx):
            row_ta = db.fetchone(
                "SELECT * FROM document_versions "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND doc_key=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                (target_proj, del_src, target_branch, del_key),
            )
        if row_ta:
            planned_deletions.append(
                {
                    "source_id": del_src,
                    "doc_key": del_key,
                    "target_version": row_ta["version"],
                    "_target_active": _tag_doc_row(row_ta, default_source=del_src),
                }
            )

    if dry_run:
        return {
            "status": "dry_run",
            "dry_run": True,
            "project_id": target_proj,
            "source_branch": source_branch,
            "target_branch": target_branch,
            "source_id": eff_source_filter,
            "planned_promotions": [
                {k: v for k, v in p.items() if not k.startswith("_")}
                for p in planned_promotions
            ],
            "planned_deletions": [
                {k: v for k, v in d.items() if not k.startswith("_")}
                for d in planned_deletions
            ],
            "skipped_unchanged": skipped_unchanged,
            "planned_requirements": [
                {"id": r["id"], "req_code": r["req_code"], "status": r["status"]}
                for r in src_reqs
            ],
        }

    # 3. Execute promotions and build complete rollback snapshot
    promotion_snapshot: Dict[str, Any] = {
        "project_id": target_proj,
        "source_branch": source_branch,
        "target_branch": target_branch,
        "source_id": eff_source_filter,
        "created_doc_versions": [],
        "superseded_target_docs": [],
        "promoted_requirements": [],
    }
    promoted_docs_out: List[Dict[str, Any]] = []
    deleted_docs_out: List[Dict[str, Any]] = []
    now_ms = int(time.time() * 1000)

    for plan in planned_promotions:
        sdoc = plan["_src_doc"]
        target_active = plan["_target_active"]
        d_src = plan["source_id"]
        d_key = plan["doc_key"]
        d_ver = plan["target_version"]
        d_status = plan["target_status"]
        d_ctx = _ctx_source_arg(d_src)
        s_units = src_units_map.get((d_src, d_key, sdoc["version"]), [])

        _, _, tgt_uid, _, eff_scope = _resolve_doc_target(
            target_proj, branch=target_branch, source_id=d_src, scope=sdoc["scope"]
        )

        # Ensure target branch schema exists
        if d_src not in ("__default__", "__shared__"):
            tenant_manager.ensure_source_branch_schema(
                target_proj, d_src, target_branch, author=actor_username, has_doc=True
            )
        else:
            tenant_manager.ensure_branch_schema(
                target_proj, target_branch, author=actor_username, has_doc=True
            )

        with tenant_context(target_proj, target_branch, source_id=d_ctx):
            ensure_doc_versioning_tables()

        created_mids: List[str] = []
        cloned_unit_records: List[Dict[str, Any]] = []

        if d_status == "active":
            # Clone vectors from source_branch BEFORE mutating target_branch
            for idx, su in enumerate(s_units):
                s_mids = [str(m) for m in _parse_json_list(su.get("memory_ids_json")) if m]
                u_mids: List[str] = []
                for old_mid in s_mids:
                    new_meta = {
                        "source": "document_versioning",
                        "filename": sdoc["filename"],
                        "doc_key": d_key,
                        "doc_version": d_ver,
                        "unit_index": idx,
                        "unit_title": su.get("unit_title") or f"Unit {idx + 1}",
                        "unit_type": su.get("unit_type") or "section",
                        "project_id": target_proj,
                        "branch": target_branch,
                        "source_id": d_src,
                        "scope": eff_scope,
                        "doc_role": sdoc["doc_role"],
                        "promoted_from_branch": source_branch,
                    }
                    cloned_id = await clone_memory_with_vectors(
                        old_mid,
                        tgt_uid,
                        new_meta,
                        source_project_id=target_proj,
                        source_branch=source_branch,
                        source_id=d_ctx,
                        scope=eff_scope,
                        doc_role=sdoc["doc_role"],
                    )
                    if cloned_id:
                        u_mids.append(cloned_id)

                if not u_mids and (su.get("markdown_text") or "").strip():
                    with tenant_context(target_proj, target_branch, source_id=d_ctx):
                        u_mids = await _embed_unit_text(
                            unit_md=su.get("markdown_text") or "",
                            unit_index=idx,
                            unit_title=su.get("unit_title") or f"Unit {idx + 1}",
                            unit_type=su.get("unit_type") or "section",
                            filename=sdoc["filename"],
                            file_sha256=sdoc["file_sha256"],
                            doc_key=d_key,
                            doc_version=d_ver,
                            target_proj=target_proj,
                            target_branch=target_branch,
                            effective_user_id=tgt_uid,
                            effective_source=d_src,
                            effective_scope=eff_scope,
                            eff_doc_role=sdoc["doc_role"],
                            tag_json=str(sdoc.get("tags_json") or '["document"]'),
                            author=actor_username,
                        )

                created_mids.extend(u_mids)
                cloned_unit_records.append(
                    {
                        "unit_index": idx,
                        "unit_type": su.get("unit_type") or "section",
                        "unit_title": su.get("unit_title") or f"Unit {idx + 1}",
                        "unit_sha256": su["unit_sha256"],
                        "markdown_text": su.get("markdown_text") or "",
                        "memory_ids": u_mids,
                    }
                )

            # Capture & supersede target_active
            if target_active:
                with tenant_context(target_proj, target_branch, source_id=d_ctx):
                    ta_units = [
                        dict(u)
                        for u in db.fetchall(
                            "SELECT id, memory_ids_json FROM document_units "
                            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                            "AND branch=? AND doc_key=? AND version=?",
                            (target_proj, d_src, target_branch, d_key, target_active["version"]),
                        )
                    ]
                ta_mids = [
                    str(m)
                    for u in ta_units
                    for m in _parse_json_list(u.get("memory_ids_json"))
                    if m
                ]
                mem_snap = await _capture_memories_snapshot(target_proj, target_branch, d_ctx, ta_mids)
                promotion_snapshot["superseded_target_docs"].append(
                    {
                        "id": target_active["id"],
                        "project_id": target_proj,
                        "source_id": d_src,
                        "branch": target_branch,
                        "doc_key": d_key,
                        "version": target_active["version"],
                        "previous_status": target_active["status"],
                        "previous_archived_at": target_active.get("archived_at"),
                        "unit_memory_map": {u["id"]: u["memory_ids_json"] for u in ta_units},
                        "captured_memories": mem_snap,
                    }
                )
                with tenant_context(target_proj, target_branch, source_id=d_ctx):
                    for old_mid in ta_mids:
                        await vector_store.deleteVectors(old_mid)
                        q.del_mem(old_mid)
                    db.execute(
                        "UPDATE document_versions SET status='superseded', updated_at=? WHERE id=?",
                        (now_ms, target_active["id"]),
                    )
                    db.commit()
                _delete_doc_fts_safe(
                    target_proj, target_branch, d_src, d_key, version=target_active["version"]
                )
        else:
            for idx, su in enumerate(s_units):
                cloned_unit_records.append(
                    {
                        "unit_index": idx,
                        "unit_type": su.get("unit_type") or "section",
                        "unit_title": su.get("unit_title") or f"Unit {idx + 1}",
                        "unit_sha256": su["unit_sha256"],
                        "markdown_text": su.get("markdown_text") or "",
                        "memory_ids": [],
                    }
                )

        # Insert promoted document version & units on target_branch
        new_ver_id = str(uuid.uuid4())
        d_approval = "draft" if d_status == "draft" else str(sdoc.get("approval_status") or "auto_approved")
        with tenant_context(target_proj, target_branch, source_id=d_ctx):
            _upsert_document_version_row(
                ver_id=new_ver_id,
                project_id=target_proj,
                branch=target_branch,
                doc_key=d_key,
                version=d_ver,
                parent_version=target_active["version"] if target_active else sdoc.get("parent_version"),
                base_branch=None,
                filename=sdoc["filename"],
                file_sha256=sdoc["file_sha256"],
                total_units=len(cloned_unit_records),
                reused_units=len(cloned_unit_records),
                new_units=0,
                deleted_units=0,
                status=d_status,
                created_at=now_ms,
                source_id=d_src,
                scope=eff_scope,
                doc_role=sdoc["doc_role"],
                title=sdoc.get("title"),
                author=str(sdoc.get("author") or actor_username),
                created_by_username=str(sdoc.get("created_by_username") or actor_username),
                change_summary=str(sdoc.get("change_summary") or f"Promoted from branch '{source_branch}'"),
                tags_json=str(sdoc.get("tags_json") or '["document"]'),
                folder_path=str(sdoc.get("folder_path") or "/"),
                owner=sdoc.get("owner") or actor_username,
                approval_status=d_approval,
                approved_by=sdoc.get("approved_by"),
                approved_at=sdoc.get("approved_at"),
                rollback_from_version=sdoc.get("rollback_from_version"),
                content_mime=str(sdoc.get("content_mime") or "text/markdown"),
                raw_blob_path=sdoc.get("raw_blob_path"),
                language=str(sdoc.get("language") or "en"),
                translation_source_ref=sdoc.get("translation_source_ref"),
                supersedes_doc_keys_json=str(sdoc.get("supersedes_doc_keys_json") or "[]"),
                archived_at=None,
                updated_at=now_ms,
            )
            for cu in cloned_unit_records:
                _upsert_document_unit_row(
                    unit_id=str(uuid.uuid4()),
                    project_id=target_proj,
                    branch=target_branch,
                    doc_key=d_key,
                    version=d_ver,
                    unit_index=cu["unit_index"],
                    unit_type=cu["unit_type"],
                    unit_title=cu["unit_title"],
                    unit_sha256=cu["unit_sha256"],
                    markdown_text=cu["markdown_text"],
                    memory_ids_json=json.dumps(cu["memory_ids"]),
                    source_id=d_src,
                    scope=eff_scope,
                    doc_role=sdoc["doc_role"],
                )
            db.commit()

        if d_status == "active":
            _sync_doc_fts_safe(
                target_proj,
                target_branch,
                d_src,
                d_key,
                d_ver,
                sdoc["filename"],
                sdoc.get("title"),
                cloned_unit_records,
            )

        promotion_snapshot["created_doc_versions"].append(
            {
                "id": new_ver_id,
                "project_id": target_proj,
                "source_id": d_src,
                "branch": target_branch,
                "doc_key": d_key,
                "version": d_ver,
                "memory_ids": created_mids,
            }
        )
        promoted_docs_out.append(
            {
                "source_id": d_src,
                "doc_key": d_key,
                "source_version": sdoc["version"],
                "target_version": d_ver,
                "status": d_status,
                "superseded_version": target_active["version"] if (target_active and d_status == "active") else None,
            }
        )

        if d_status == "active":
            await _notify_document_mutated(
                project_id=target_proj,
                doc_key=d_key,
                source_id=d_src,
                branch=target_branch,
                changed_unit_sha256s=[cu["unit_sha256"] for cu in cloned_unit_records],
                reason="branch_promoted",
            )

    # 4. Apply explicit delete tombstones to target_branch
    for del_plan in planned_deletions:
        d_src = del_plan["source_id"]
        d_key = del_plan["doc_key"]
        target_active = del_plan["_target_active"]
        d_ctx = _ctx_source_arg(d_src)

        with tenant_context(target_proj, target_branch, source_id=d_ctx):
            ta_units = [
                dict(u)
                for u in db.fetchall(
                    "SELECT id, unit_sha256, memory_ids_json FROM document_units "
                    "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                    "AND branch=? AND doc_key=? AND version=?",
                    (target_proj, d_src, target_branch, d_key, target_active["version"]),
                )
            ]
        ta_mids = [
            str(m)
            for u in ta_units
            for m in _parse_json_list(u.get("memory_ids_json"))
            if m
        ]
        mem_snap = await _capture_memories_snapshot(target_proj, target_branch, d_ctx, ta_mids)
        promotion_snapshot["superseded_target_docs"].append(
            {
                "id": target_active["id"],
                "project_id": target_proj,
                "source_id": d_src,
                "branch": target_branch,
                "doc_key": d_key,
                "version": target_active["version"],
                "previous_status": target_active["status"],
                "previous_archived_at": target_active.get("archived_at"),
                "unit_memory_map": {u["id"]: u["memory_ids_json"] for u in ta_units},
                "captured_memories": mem_snap,
            }
        )
        with tenant_context(target_proj, target_branch, source_id=d_ctx):
            for old_mid in ta_mids:
                await vector_store.deleteVectors(old_mid)
                q.del_mem(old_mid)
            db.execute(
                "UPDATE document_units SET memory_ids_json='[]' "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND doc_key=? AND version=?",
                (target_proj, d_src, target_branch, d_key, target_active["version"]),
            )
            db.execute(
                "UPDATE document_versions SET status='archived', archived_at=?, updated_at=? WHERE id=?",
                (now_ms, now_ms, target_active["id"]),
            )
            db.commit()

        _delete_doc_fts_safe(
            target_proj, target_branch, d_src, d_key, version=target_active["version"]
        )
        deleted_docs_out.append(
            {
                "source_id": d_src,
                "doc_key": d_key,
                "archived_version": target_active["version"],
            }
        )
        await _notify_document_mutated(
            project_id=target_proj,
            doc_key=d_key,
            source_id=d_src,
            branch=target_branch,
            changed_unit_sha256s=[str(u.get("unit_sha256") or "") for u in ta_units if u.get("unit_sha256")],
            reason="branch_promote_deleted",
        )

    # 5. Promote approved/verified requirements to target_branch
    promoted_reqs_out: List[Dict[str, Any]] = []
    if src_reqs:
        try:
            with tenant_context(target_proj, root_br, source_id=None):
                for req in src_reqs:
                    existing_tgt = db.fetchone(
                        "SELECT * FROM requirements WHERE project_id=? AND branch=? AND req_code=?",
                        (target_proj, target_branch, req["req_code"]),
                    )
                    if existing_tgt:
                        promotion_snapshot["promoted_requirements"].append(
                            {
                                "id": existing_tgt["id"],
                                "action": "updated",
                                "previous_row": dict(existing_tgt),
                            }
                        )
                        db.execute(
                            "UPDATE requirements SET title=?, description=?, gherkin_ac=?, req_type=?, "
                            "priority=?, status=?, source_id=?, doc_key=?, doc_version=?, unit_index=?, "
                            "unit_sha256=?, owner=?, tags_json=?, updated_at=? WHERE id=?",
                            (
                                req["title"],
                                req.get("description", ""),
                                req.get("gherkin_ac", ""),
                                req.get("req_type", "functional"),
                                req.get("priority", "P1"),
                                req["status"],
                                req.get("source_id", "__shared__"),
                                req.get("doc_key"),
                                req.get("doc_version"),
                                req.get("unit_index"),
                                req.get("unit_sha256"),
                                req.get("owner"),
                                req.get("tags_json", "[]"),
                                now_ms,
                                existing_tgt["id"],
                            ),
                        )
                        promoted_reqs_out.append({"id": existing_tgt["id"], "req_code": req["req_code"], "action": "updated"})
                    else:
                        new_req_id = str(uuid.uuid4())
                        db.execute(
                            "INSERT INTO requirements("
                            "id, project_id, branch, req_code, title, description, gherkin_ac, req_type, "
                            "priority, status, source_id, doc_key, doc_version, unit_index, unit_sha256, "
                            "parent_req_id, superseded_by, owner, tags_json, created_by, created_at, updated_at"
                            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                new_req_id,
                                target_proj,
                                target_branch,
                                req["req_code"],
                                req["title"],
                                req.get("description", ""),
                                req.get("gherkin_ac", ""),
                                req.get("req_type", "functional"),
                                req.get("priority", "P1"),
                                req["status"],
                                req.get("source_id", "__shared__"),
                                req.get("doc_key"),
                                req.get("doc_version"),
                                req.get("unit_index"),
                                req.get("unit_sha256"),
                                req.get("parent_req_id"),
                                req.get("superseded_by"),
                                req.get("owner"),
                                req.get("tags_json", "[]"),
                                req.get("created_by", actor_username),
                                now_ms,
                                now_ms,
                            ),
                        )
                        promotion_snapshot["promoted_requirements"].append(
                            {"id": new_req_id, "action": "inserted", "previous_row": None}
                        )
                        promoted_reqs_out.append({"id": new_req_id, "req_code": req["req_code"], "action": "inserted"})
                db.commit()
        except Exception as exc:
            logger.debug("Requirements promotion skipped or failed: %s", exc)

    _hsg_mod.invalidate_query_cache()

    audit_id = _record_audit_safe(
        project_id=target_proj,
        entity_type="document",
        entity_key=f"branch:{source_branch}->{target_branch}",
        action="promote_branch_documents",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        source_id=eff_source_filter or "__default__",
        branch=target_branch,
        summary=f"Promoted {len(promoted_docs_out)} docs, archived {len(deleted_docs_out)} deleted docs from '{source_branch}' to '{target_branch}'",
        after_state={
            "promoted_count": len(promoted_docs_out),
            "deleted_count": len(deleted_docs_out),
            "requirements_count": len(promoted_reqs_out),
        },
    )

    return {
        "status": "promoted",
        "dry_run": False,
        "project_id": target_proj,
        "source_branch": source_branch,
        "target_branch": target_branch,
        "source_id": eff_source_filter,
        "promoted_docs": promoted_docs_out,
        "deleted_docs": deleted_docs_out,
        "skipped_unchanged": skipped_unchanged,
        "promoted_requirements": promoted_reqs_out,
        "promotion_snapshot": promotion_snapshot,
        "audit_id": audit_id,
    }


async def rollback_promoted_documents(
    promotion_snapshot: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Compensating rollback for `promote_branch_documents()` if subsequent graph promotion fails.

    Deletes created target versions/units/vectors, restores superseded/archived target versions
    along with their exact original memories & vectors, and reverts promoted requirements.
    """
    if not promotion_snapshot:
        return {"status": "noop", "reverted_docs": 0, "restored_target_docs": 0, "reverted_requirements": 0}

    target_proj = str(promotion_snapshot.get("project_id") or "default")
    target_branch = str(promotion_snapshot.get("target_branch") or "main")
    source_branch = str(promotion_snapshot.get("source_branch") or "")

    reverted_docs = 0
    for created in reversed(promotion_snapshot.get("created_doc_versions") or []):
        d_src = created.get("source_id") or "__default__"
        d_ctx = _ctx_source_arg(d_src)
        with tenant_context(target_proj, target_branch, source_id=d_ctx):
            for mid in created.get("memory_ids") or []:
                await vector_store.deleteVectors(mid)
                q.del_mem(mid)
            db.execute(
                "DELETE FROM document_units "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND doc_key=? AND version=?",
                (target_proj, d_src, target_branch, created["doc_key"], created["version"]),
            )
            db.execute("DELETE FROM document_versions WHERE id=?", (created["id"],))
            db.commit()
        _delete_doc_fts_safe(
            target_proj, target_branch, d_src, created["doc_key"], version=created["version"]
        )
        reverted_docs += 1

    restored_target_docs = 0
    now_ms = int(time.time() * 1000)
    for sup in reversed(promotion_snapshot.get("superseded_target_docs") or []):
        d_src = sup.get("source_id") or "__default__"
        d_ctx = _ctx_source_arg(d_src)
        with tenant_context(target_proj, target_branch, source_id=d_ctx):
            # Restore exact captured memories & vectors with 0 re-embedding
            for cap in sup.get("captured_memories") or []:
                mrow = cap["mem"]
                uid = mrow.get("user_id") or target_proj
                db.execute(
                    "INSERT INTO users(user_id, summary, reflection_count, created_at, updated_at) "
                    "VALUES (?,?,?,?,?) ON CONFLICT (user_id) DO NOTHING",
                    (uid, "User profile initializing...", 0, now_ms, now_ms),
                )
                q.ins_mem(
                    id=mrow["id"],
                    user_id=uid,
                    segment=mrow.get("segment", 0),
                    content=mrow.get("content"),
                    simhash=mrow.get("simhash"),
                    primary_sector=mrow.get("primary_sector"),
                    tags=mrow.get("tags"),
                    meta=mrow.get("meta"),
                    created_at=mrow.get("created_at") or now_ms,
                    updated_at=mrow.get("updated_at") or now_ms,
                    last_seen_at=mrow.get("last_seen_at") or now_ms,
                    salience=mrow.get("salience", 1.0),
                    decay_lambda=mrow.get("decay_lambda", 0.02),
                    version=mrow.get("version", 1),
                    mean_dim=mrow.get("mean_dim"),
                    mean_vec=mrow.get("mean_vec"),
                    compressed_vec=mrow.get("compressed_vec"),
                    feedback_score=mrow.get("feedback_score", 0),
                )
                db.execute(
                    "UPDATE memories SET source_id=?, scope=?, doc_role=? WHERE id=?",
                    (
                        mrow.get("source_id") or d_src,
                        mrow.get("scope") or ("project_shared" if d_src == "__shared__" else "source"),
                        mrow.get("doc_role") or "general",
                        mrow["id"],
                    ),
                )
                for vr in cap.get("vectors") or []:
                    await vector_store.storeVector(
                        mrow["id"], vr["sector"], vr["vector"], vr["dim"], vr["user_id"] or uid
                    )
                tenant_manager.remember_memory_id(
                    mrow["id"], target_proj, target_branch, source_id=d_ctx
                )

            for uid_key, mids_json in (sup.get("unit_memory_map") or {}).items():
                db.execute(
                    "UPDATE document_units SET memory_ids_json=? WHERE id=?",
                    (mids_json, uid_key),
                )

            db.execute(
                "UPDATE document_versions SET status=?, archived_at=?, updated_at=? WHERE id=?",
                (sup.get("previous_status") or "active", sup.get("previous_archived_at"), now_ms, sup["id"]),
            )
            db.commit()
        if (sup.get("previous_status") or "active") == "active":
            try:
                with tenant_context(target_proj, target_branch, source_id=d_ctx):
                    dv_row = db.fetchone(
                        "SELECT filename, title FROM document_versions WHERE id=?", (sup["id"],)
                    )
                    u_rows = db.fetchall(
                        "SELECT unit_index, unit_title, markdown_text FROM document_units "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                        "AND branch=? AND doc_key=? AND version=? ORDER BY unit_index ASC",
                        (target_proj, d_src, target_branch, sup["doc_key"], sup["version"]),
                    )
                if dv_row:
                    _sync_doc_fts_safe(
                        target_proj,
                        target_branch,
                        d_src,
                        sup["doc_key"],
                        sup["version"],
                        dv_row.get("filename"),
                        dv_row.get("title"),
                        u_rows,
                    )
            except Exception:
                pass
        restored_target_docs += 1

    reverted_requirements = 0
    promoted_reqs = promotion_snapshot.get("promoted_requirements") or []
    if promoted_reqs:
        root_br = _resolve_project_root_branch(target_proj)
        try:
            with tenant_context(target_proj, root_br, source_id=None):
                for pr in reversed(promoted_reqs):
                    if pr["action"] == "inserted":
                        db.execute("DELETE FROM requirements WHERE id=?", (pr["id"],))
                        reverted_requirements += 1
                    elif pr["action"] == "updated" and pr.get("previous_row"):
                        prev = pr["previous_row"]
                        db.execute(
                            "UPDATE requirements SET title=?, description=?, gherkin_ac=?, req_type=?, "
                            "priority=?, status=?, source_id=?, doc_key=?, doc_version=?, unit_index=?, "
                            "unit_sha256=?, owner=?, tags_json=?, updated_at=? WHERE id=?",
                            (
                                prev["title"],
                                prev.get("description", ""),
                                prev.get("gherkin_ac", ""),
                                prev.get("req_type", "functional"),
                                prev.get("priority", "P1"),
                                prev["status"],
                                prev.get("source_id", "__shared__"),
                                prev.get("doc_key"),
                                prev.get("doc_version"),
                                prev.get("unit_index"),
                                prev.get("unit_sha256"),
                                prev.get("owner"),
                                prev.get("tags_json", "[]"),
                                prev.get("updated_at") or now_ms,
                                prev["id"],
                            ),
                        )
                        reverted_requirements += 1
                db.commit()
        except Exception as exc:
            logger.debug("Requirement rollback skipped or failed: %s", exc)

    _hsg_mod.invalidate_query_cache()

    audit_id = _record_audit_safe(
        project_id=target_proj,
        entity_type="document",
        entity_key=f"branch:{source_branch}->{target_branch}",
        action="rollback_promoted_documents",
        source_id=str(promotion_snapshot.get("source_id") or "__default__"),
        branch=target_branch,
        summary=f"Rolled back promoted documents ({reverted_docs} removed, {restored_target_docs} restored)",
    )

    return {
        "status": "rolled_back",
        "project_id": target_proj,
        "target_branch": target_branch,
        "reverted_docs": reverted_docs,
        "restored_target_docs": restored_target_docs,
        "reverted_requirements": reverted_requirements,
        "audit_id": audit_id,
    }


# =====================================================================
# Shared Document Binding Resolution (`resolution_mode`) (AC-DMS-08)
# =====================================================================


def resolve_bound_shared_docs(
    project_id: str,
    source_id: str,
    branch: str = "main",
) -> List[Dict[str, Any]]:
    """
    Resolve project-shared documents bound to `source_id` honoring
    `master_shared_doc_bindings.resolution_mode`:
    - `pinned_version`: exact `binding.pinned_version`
    - `baseline`: version pinned for `doc_key` in `document_baselines(release_tag=binding.baseline_tag)`
    - `latest_approved`: latest version with `approval_status='approved'` (preferring `status='active'`)
    - `latest_active` (default): latest version with `status='active'`
    """
    ensure_doc_versioning_tables()
    target_proj = parse_tenant_spec(project_id)[0]
    raw_bindings = tenant_manager.list_shared_doc_bindings(
        target_proj, target_source_id=source_id, include_wildcard=True
    )
    if not raw_bindings:
        return []

    # Deduplicate by doc_key, preferring exact target_source_id match over wildcard '*'
    by_doc_key: Dict[str, Dict[str, Any]] = {}
    for b in raw_bindings:
        if b.get("status") not in (None, "", "active"):
            continue
        dk = str(b.get("doc_key") or "").strip()
        if not dk:
            continue
        existing = by_doc_key.get(dk)
        if existing is None:
            by_doc_key[dk] = b
        elif b.get("target_source_id") == source_id and existing.get("target_source_id") == "*":
            by_doc_key[dk] = b

    root_br = _resolve_project_root_branch(target_proj)
    cand_branches: List[str] = []
    if branch and branch != root_br:
        cand_branches.append(branch)
    cand_branches.append(root_br)

    resolved_list: List[Dict[str, Any]] = []
    for dk, binding in by_doc_key.items():
        mode = str(binding.get("resolution_mode") or "latest_active").strip().lower()
        doc_row: Optional[Dict[str, Any]] = None
        resolved_branch: Optional[str] = None

        if mode == "pinned_version":
            pin_ver = str(binding.get("pinned_version") or "").strip()
            if pin_ver:
                for cand_br in cand_branches:
                    doc_row = _fetch_doc_version_row(
                        target_proj, cand_br, dk, pin_ver, "__shared__", strict_source=True
                    )
                    if doc_row:
                        resolved_branch = cand_br
                        break
        elif mode == "baseline":
            b_tag = str(binding.get("baseline_tag") or "").strip()
            if b_tag:
                try:
                    with tenant_context(target_proj, root_br, source_id=None):
                        b_item = db.fetchone(
                            "SELECT bi.version, bi.branch, bi.source_id "
                            "FROM document_baseline_items bi "
                            "JOIN document_baselines b ON b.id = bi.baseline_id "
                            "WHERE b.project_id=? AND b.release_tag=? AND bi.doc_key=? "
                            "ORDER BY bi.pinned_at DESC LIMIT 1",
                            (target_proj, b_tag, dk),
                        )
                    if b_item:
                        b_src = str(b_item.get("source_id") or "__shared__")
                        b_br = str(b_item.get("branch") or root_br)
                        doc_row = _fetch_doc_version_row(
                            target_proj, b_br, dk, b_item["version"], b_src, strict_source=True
                        )
                        if doc_row:
                            resolved_branch = b_br
                except Exception:
                    doc_row = None
        elif mode == "latest_approved":
            for cand_br in cand_branches:
                if not tenant_manager.has_branch(target_proj, cand_br, source_id="__shared__"):
                    continue
                with tenant_context(target_proj, cand_br, source_id="__shared__"):
                    r = db.fetchone(
                        "SELECT * FROM document_versions "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')='__shared__' "
                        "AND branch=? AND doc_key=? AND approval_status='approved' "
                        "AND status IN ('active', 'approved') "
                        "ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END, created_at DESC LIMIT 1",
                        (target_proj, cand_br, dk),
                    )
                if r:
                    doc_row = _tag_doc_row(
                        r, default_source="__shared__", default_scope="project_shared"
                    )
                    resolved_branch = cand_br
                    break
        else:
            # Default: latest_active
            for cand_br in cand_branches:
                if not tenant_manager.has_branch(target_proj, cand_br, source_id="__shared__"):
                    continue
                with tenant_context(target_proj, cand_br, source_id="__shared__"):
                    r = db.fetchone(
                        "SELECT * FROM document_versions "
                        "WHERE project_id=? AND COALESCE(source_id, '__default__')='__shared__' "
                        "AND branch=? AND doc_key=? AND status='active' "
                        "ORDER BY created_at DESC LIMIT 1",
                        (target_proj, cand_br, dk),
                    )
                if r:
                    doc_row = _tag_doc_row(
                        r, default_source="__shared__", default_scope="project_shared"
                    )
                    resolved_branch = cand_br
                    break

        if doc_row is not None:
            doc_row["is_translation_stale"] = _compute_translation_staleness(doc_row, target_proj)

        resolved_list.append(
            {
                "doc_key": dk,
                "resolution_mode": mode,
                "pinned_version": binding.get("pinned_version"),
                "baseline_tag": binding.get("baseline_tag"),
                "binding_role": binding.get("binding_role"),
                "priority": binding.get("priority", 1.0),
                "resolved_version": doc_row["version"] if doc_row else None,
                "resolved_branch": resolved_branch,
                "document": doc_row,
                "binding": binding,
            }
        )

    return resolved_list
