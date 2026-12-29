# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Knowledge Base REST API Routes for Unified Code-Doc Knowledge Base Engine.

Provides endpoints for complete KB synthesis (/kb/build) with background job tracking,
cancellation, and progress (/kb/build/jobs*), flexible per-project KB layout management
(/kb/layout*), cross-layer traceability (/kb/trace), repository-wide coverage analytics
(/kb/coverage), and multimodal artifact exports (/kb/export).
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import inspect
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import unicodedata
import uuid

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ...ai.runtime_settings import sanitize_secret
from ...core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_manager,
)
from ...graphify_engine import (
    doc_governance,
    doc_scope_engine,
    doc_taxonomy,
    doc_versioning,
    kb_linker as kb_linker_mod,
    workspace_guard,
)
from ...graphify_engine.blind_spot_analyzer import (
    analyze_blind_spots,
    synthesize_module_doc,
    validate_module_name,
)
from ...graphify_engine.doc_synthesizer import ProjectDocSynthesizer
from ...graphify_engine.kb_linker import UnifiedKBBuilder
from ...graphify_engine.store import GraphStore, get_graph_store
from ...graphify_engine.v31_contracts import get_audit_hook
from ..security_guards import (
    resolve_project_jailed_path,
    sanitize_download_filename,
    sanitize_project_slug,
)
from . import auth

logger = logging.getLogger("server.routes.kb")

router = APIRouter(prefix="/kb", tags=["kb"])

_ALLOWED_EXPORT_EXTENSIONS: frozenset[str] = frozenset({".docx", ".xlsx", ".pptx", ".md"})
_EXPORT_MEDIA_TYPES: Dict[str, str] = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".md": "text/markdown; charset=utf-8",
}

_WIN_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_KB_LAYOUT_DISCOVER_TIMEOUT_SECONDS = 10.0
_DEFAULT_KB_BUILD_TIMEOUT_SECONDS = 300.0
_MIN_KB_BUILD_TIMEOUT_SECONDS = 0.1
_MAX_KB_BUILD_TIMEOUT_SECONDS = 3600.0

# Thread-safe LRU background KB build job registry (matches translate.py / qa_uat.py).
_KB_BUILD_JOBS_MAX = 100
_KB_BUILD_JOBS_LOCK = threading.Lock()
_KB_BUILD_JOBS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_KB_BUILD_JOB_TASKS: Set[asyncio.Task[Any]] = set()
_TERMINAL_JOB_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


def _get_store() -> GraphStore:
    """Retrieve GraphStore instance configured with shared database path if SQLite."""
    db_path = (
        os.getenv("PB_GRAPH_DB_PATH")
        or os.getenv("OM_GRAPH_DB_PATH")
        or os.getenv("PB_DB_PATH")
        or os.getenv("OM_DB_PATH")
    )
    if not db_path:
        try:
            from ...core.config import env
            db_url = getattr(env, "database_url", "")
            if db_url.startswith("sqlite:///"):
                db_path = db_url.replace("sqlite:///", "")
        except Exception:
            pass
    return get_graph_store(db_path=db_path)


def _get_db_path() -> Optional[str]:
    """Retrieve raw database path for SQLite isolation."""
    db_path = (
        os.getenv("PB_GRAPH_DB_PATH")
        or os.getenv("OM_GRAPH_DB_PATH")
        or os.getenv("PB_DB_PATH")
        or os.getenv("OM_DB_PATH")
    )
    if not db_path:
        try:
            from ...core.config import env
            db_url = getattr(env, "database_url", "")
            if db_url.startswith("sqlite:///"):
                db_path = db_url.replace("sqlite:///", "")
        except Exception:
            pass
    return db_path


def _check_read_only() -> None:
    """Raise 403 Forbidden if server is configured in Read-Only mode."""
    if (
        os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes")
        or os.getenv("OM_READ_ONLY", "false").lower() in ("true", "1", "yes")
    ):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _is_admin_account(account: Optional[Dict[str, Any]]) -> bool:
    if not account:
        return False
    role = str(account.get("effective_project_role") or account.get("role") or "").strip().lower()
    base_role = str(account.get("role") or "").strip().lower()
    return base_role == "admin" or role == "admin"


def _has_traversal_segment(raw_str: str) -> bool:
    norm = raw_str.replace("\\", "/")
    nfkc_norm = unicodedata.normalize("NFKC", norm)
    if "\\" in nfkc_norm:
        return True
    if _WIN_DRIVE_PREFIX_RE.match(norm) or _WIN_DRIVE_PREFIX_RE.match(nfkc_norm):
        return True
    if norm.startswith("//") or nfkc_norm.startswith("//"):
        return True
    for raw_seg in norm.split("/"):
        seg = raw_seg.strip()
        if not seg:
            continue
        seg_nfkc = unicodedata.normalize("NFKC", seg).strip()
        if seg == ".." or seg_nfkc in ("..",) or "/" in seg_nfkc or "\\" in seg_nfkc:
            return True
    return False


def _is_sensitive_or_blocked_segment(seg: str) -> bool:
    seg_nfkc = unicodedata.normalize("NFKC", seg)
    seg_lower = seg.lower()
    seg_nfkc_lower = seg_nfkc.lower()
    return (
        seg_lower in workspace_guard._BLOCKED_DIRECT_SEGMENTS
        or seg_nfkc_lower in workspace_guard._BLOCKED_DIRECT_SEGMENTS
        or workspace_guard.is_sensitive_filename(seg)
        or workspace_guard.is_sensitive_filename(seg_nfkc)
    )


def _find_containing_root(target: Path, roots: List[Path]) -> Optional[Path]:
    best: Optional[Path] = None
    for root in roots:
        try:
            target.relative_to(root)
        except ValueError:
            continue
        if best is None or len(root.parts) > len(best.parts):
            best = root
    return best


def _resolve_bound_project_dir(project_id: Optional[str]) -> Optional[Path]:
    """Return the bound project directory under configured roots, or None if unbound/unconfigured."""
    if not project_id or not str(project_id).strip():
        return None
    if not workspace_guard.get_allowed_workspace_roots():
        return None
    binding = workspace_guard.get_project_workspace_binding(project_id)
    if not binding or not binding.get("workspace_rel_path"):
        return None
    try:
        _jailed_root, resolved_dir, _canon_rel = workspace_guard.resolve_project_safe_dir(
            project_id,
            "project",
            "",
            is_admin=False,
            scope_kind="any",
        )
        return resolved_dir.resolve()
    except workspace_guard.WorkspaceRootUnconfiguredError:
        return None
    except workspace_guard.ProjectWorkspaceNotBoundError:
        return None
    except workspace_guard.WorkspacePathError as exc:
        status = 403 if exc.code in ("symlink_escape_blocked", "path_outside_root") else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc


def _check_relative_segments_safe(
    root: Path,
    candidate: Path,
    *,
    must_exist: bool,
    field_name: str,
) -> Path:
    """Validate every path segment under `root` for sensitive names, symlinks, and escapes."""
    root_resolved = root.resolve()
    try:
        rel = candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
        ) from exc

    cur = root_resolved
    for seg in rel.parts:
        if seg in ("", "."):
            continue
        if seg == ".." or _is_sensitive_or_blocked_segment(seg):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or out-of-workspace {field_name}: restricted path segment '{seg}'",
            )
        cur = cur / seg
        try:
            if cur.is_symlink():
                raise HTTPException(
                    status_code=403,
                    detail=f"Forbidden {field_name}: symlink escape blocked at '{seg}'",
                )
        except HTTPException:
            raise
        except OSError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid {field_name}: unable to inspect path segment '{seg}'",
            ) from exc

    try:
        resolved = cur.resolve(strict=must_exist)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: directory does not exist",
        ) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
        ) from exc

    if not resolved.is_relative_to(root_resolved) or workspace_guard._is_forbidden_system_path(resolved):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
        )

    if must_exist and (not resolved.exists() or not resolved.is_dir()):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: target path is not an existing directory",
        )
    return resolved


def _validate_safe_path(
    path_str: Optional[str],
    field_name: str = "workspace_path",
    allow_none: bool = False,
    *,
    project_id: Optional[str] = None,
    is_admin: bool = False,
    must_exist: bool = True,
    base_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Validate path against configured workspace roots (and cwd fallback for legacy tests).

    When `workspace_path` is empty/omitted (or '.' for a bound project), auto-resolves from
    `master_projects.workspace_rel_path` under `PB_PROJECT_WORKSPACE_ROOT` /
    `PB_EXTRA_WORKSPACE_ROOTS`, falling back to `Path.cwd()` only when no workspace root
    is configured. Rejects traversal (`..`), NUL/control/BiDi chars, sensitive files (`.env`),
    symlinks escaping allowed roots, forbidden system paths, and missing directories (when
    `must_exist=True`).
    """
    if path_str is None:
        if allow_none:
            return None
        raw_str = ""
    else:
        raw_str = str(path_str)

    if workspace_guard._has_forbidden_unicode_or_control(raw_str):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
        )

    clean_str = raw_str.strip()
    configured_roots = [r.path.resolve() for r in workspace_guard.get_allowed_workspace_roots()]
    cwd_root = Path.cwd().resolve()

    if clean_str in ("", "."):
        if base_dir is not None:
            resolved_base = base_dir.resolve()
            if workspace_guard._is_forbidden_system_path(resolved_base):
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
                )
            return resolved_base
        bound_dir = _resolve_bound_project_dir(project_id)
        if bound_dir is not None:
            return bound_dir
        if clean_str == "":
            if not configured_roots:
                if workspace_guard._is_forbidden_system_path(cwd_root):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
                    )
                return cwd_root
            raise HTTPException(
                status_code=403,
                detail=f"Project '{project_id or ''}' workspace is not bound under configured workspace roots",
            )
        # Explicit "." for unbound project retains legacy cwd behavior.
        if workspace_guard._is_forbidden_system_path(cwd_root):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
            )
        return cwd_root

    if _has_traversal_segment(clean_str):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
        )

    all_roots: List[Path] = []
    for root in configured_roots:
        if root not in all_roots:
            all_roots.append(root)
    if cwd_root not in all_roots and not workspace_guard._is_forbidden_system_path(cwd_root):
        all_roots.append(cwd_root)

    # Non-admin users on a bound project are strictly jailed to that project's directory.
    bound_jail: Optional[Path] = None
    if not is_admin and project_id and configured_roots:
        bound_jail = _resolve_bound_project_dir(project_id)
    effective_roots = [bound_jail] if bound_jail is not None else all_roots

    raw_path = Path(clean_str)
    if raw_path.is_absolute():
        abs_cand = Path(os.path.abspath(str(raw_path)))
        matched_root = _find_containing_root(abs_cand, effective_roots)
        if matched_root is None:
            if bound_jail is not None and _find_containing_root(abs_cand, all_roots) is not None:
                raise HTTPException(
                    status_code=403,
                    detail=f"Permission denied: {field_name} escapes bound project workspace",
                )
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
            )
        return _check_relative_segments_safe(
            matched_root,
            abs_cand,
            must_exist=must_exist,
            field_name=field_name,
        )

    # Relative path: check segments before resolving against base_dir or allowed roots.
    for raw_seg in clean_str.replace("\\", "/").split("/"):
        seg = raw_seg.strip()
        if seg and seg != "." and _is_sensitive_or_blocked_segment(seg):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or out-of-workspace {field_name}: restricted path segment '{seg}'",
            )

    if base_dir is not None:
        resolved_base = base_dir.resolve()
        matched_root = _find_containing_root(resolved_base, effective_roots)
        if matched_root is None:
            if bound_jail is not None and _find_containing_root(resolved_base, all_roots) is not None:
                raise HTTPException(
                    status_code=403,
                    detail=f"Permission denied: {field_name} escapes bound project workspace",
                )
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
            )
        cand = Path(os.path.abspath(str(resolved_base / clean_str)))
        return _check_relative_segments_safe(
            matched_root,
            cand,
            must_exist=must_exist,
            field_name=field_name,
        )

    if not effective_roots:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
        )

    chosen_root: Optional[Path] = None
    chosen_cand: Optional[Path] = None
    for root in effective_roots:
        cand = Path(os.path.abspath(str(root / clean_str)))
        if os.path.lexists(str(cand)):
            chosen_root = root
            chosen_cand = cand
            break
    if chosen_root is None or chosen_cand is None:
        if must_exist:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid {field_name}: directory does not exist",
            )
        chosen_root = effective_roots[0]
        chosen_cand = Path(os.path.abspath(str(chosen_root / clean_str)))

    return _check_relative_segments_safe(
        chosen_root,
        chosen_cand,
        must_exist=must_exist,
        field_name=field_name,
    )


def _is_portal_only(account: Optional[Dict[str, Any]]) -> bool:
    if not account:
        return False
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    caps = set(account.get("capabilities") or ())
    persona = str(account.get("primary_persona") or "").strip().lower()
    return ("portal:only" in caps) or (persona == "client")


def _authorize_kb(
    request: Optional[Request],
    *,
    min_role: str = "reader",
    capability: Optional[str] = None,
    any_capabilities: Optional[Tuple[str, ...]] = None,
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    eff_source = source_id.strip() if isinstance(source_id, str) and source_id.strip() else None
    account = auth._require_capability(
        request,
        min_role=min_role,
        capability=capability,
        project_id=project_id,
        source_id=eff_source,
    )
    if _is_portal_only(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access internal KB exports.",
        )
    if account is not None and any_capabilities:
        eff_role = str(
            account.get("effective_project_role") or account.get("role") or "reader"
        ).strip().lower()
        raw_caps = account.get("effective_project_capabilities")
        if raw_caps is None:
            raw_caps = account.get("capabilities") or ()
        eff_caps = {str(c).strip() for c in raw_caps if str(c).strip()}
        if eff_role != "admin" and not any(cap in eff_caps for cap in any_capabilities):
            detail = (
                "Permission denied: Missing required capability "
                f"(one of: {', '.join(any_capabilities)})."
            )
            try:
                auth._record_capability_denial(
                    account,
                    request,
                    project_id=project_id,
                    source_id=eff_source,
                    reason="missing_capability",
                    detail=detail,
                )
            except Exception:
                pass
            raise HTTPException(status_code=403, detail=detail)
    return account


def _resolve_kb_exports_dir(workspace_root: Path, project_id: str) -> Tuple[str, Path]:
    """Resolve `docs/kb/<sanitized_project_id>/exports` strictly inside the project jail."""
    slug = sanitize_project_slug(project_id)
    kb_base = workspace_root / "docs" / "kb"
    exports_dir = resolve_project_jailed_path(
        kb_base,
        project_id,
        "exports",
        allow_subdirs=False,
    )
    return slug, exports_dir


def _resolve_kb_export_file(workspace_root: Path, project_id: str, filename: str) -> Path:
    """Resolve a strict basename inside `docs/kb/<sanitized_project_id>/exports`."""
    if not isinstance(filename, str) or not filename.strip():
        raise HTTPException(status_code=400, detail="filename is required")
    clean_name = filename.strip()
    if clean_name.startswith("."):
        raise HTTPException(status_code=400, detail="Dotfiles are not permitted in KB exports")

    slug, _ = _resolve_kb_exports_dir(workspace_root, project_id)
    kb_project_root = workspace_root / "docs" / "kb" / slug
    target = resolve_project_jailed_path(
        kb_project_root,
        "exports",
        clean_name,
        allow_subdirs=False,
    )
    if target.suffix.lower() not in _ALLOWED_EXPORT_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported KB export extension '{target.suffix or '(none)'}'",
        )
    if not target.exists() or not target.is_file() or target.is_symlink():
        raise HTTPException(status_code=404, detail=f"Export file '{clean_name}' not found")
    return target


class KBBuildRequest(BaseModel):
    project_id: str = "project-brain"
    branch: str = "main"
    source_id: Optional[str] = None
    workspace_path: Optional[str] = None
    persist_memory: bool = True
    output_dir: Optional[str] = None
    generate_office_exports: bool = True
    device: Optional[str] = None
    workers: Optional[int] = None
    semantic_engine: Optional[str] = None
    ocr_engine: Optional[str] = None
    ocr_device: Optional[str] = None
    skip_heavy_ocr: bool = True
    background: bool = False
    kb_layout: Optional[Dict[str, Any]] = None


class KBLayoutAutoDiscoverRequest(BaseModel):
    project_id: str = "project-brain"
    workspace_path: Optional[str] = None
    max_depth: int = 2


class KBLayoutUpdateRequest(BaseModel):
    project_id: str = "project-brain"
    kb_layout: Dict[str, Any]
    sync_doc_folder_mapping: bool = True
    strict_fixed_doc_folders: Optional[bool] = None


class KBExportRequest(BaseModel):
    project_id: str = "project-brain"
    branch: str = "main"
    workspace_path: Optional[str] = None
    output_dir: Optional[str] = None
    formats: List[str] = Field(default_factory=lambda: ["wiki", "docx", "xlsx", "pptx"])


class KBSynthesizeModuleDocRequest(BaseModel):
    project_id: str = "project-brain"
    branch: str = "main"
    source_id: Optional[str] = None
    module_name: str
    doc_key: Optional[str] = None
    save_to_doc_hub: bool = True
    initial_status: str = "draft"
    auto_approve: bool = False
    max_symbols: int = Field(default=40, ge=1, le=200)
    working_set_id: Optional[str] = None
    doc_keys: Optional[List[str]] = None


def _resolve_kb_doc_acl_scope(
    project_id: str,
    *,
    account: Optional[Dict[str, Any]],
    branch: str,
    source_id: Optional[str],
    working_set_id: Optional[str] = None,
    doc_keys: Optional[List[str]] = None,
) -> Tuple[Optional[List[str]], List[str]]:
    """Enforce M9 Document ACL (`effective_doc_keys = requested ∩ authorized`) when scoped or ACL-enabled."""
    eff_ws = working_set_id.strip() if working_set_id and working_set_id.strip() else None
    clean_keys = [k.strip() for k in (doc_keys or []) if str(k).strip()] or None
    has_acl = False
    try:
        eff_root = _effective_root_branch()
        if not is_multi_db_enabled() or tenant_manager.has_branch(project_id, eff_root):
            policy = doc_governance.get_governance_policy(project_id)
            if bool(policy.get("enforce_doc_acl")):
                has_acl = True
            elif len(doc_scope_engine.list_document_access_rules(project_id, include_expired=False)) > 0:
                has_acl = True
    except Exception:
        has_acl = False

    should_scope = bool(account is not None or eff_ws is not None or clean_keys or has_acl)
    if not should_scope:
        return None, []
    if is_multi_db_enabled() and not tenant_manager.has_branch(project_id, branch, source_id=source_id):
        eff_root = _effective_root_branch()
        if not tenant_manager.has_branch(project_id, eff_root):
            if eff_ws is not None:
                raise doc_scope_engine.NotFoundError(
                    f"Working set '{eff_ws}' not found in project '{project_id}'"
                )
            return ([] if clean_keys is not None else None), []

    scope = doc_scope_engine.resolve_effective_doc_scope(
        project_id,
        username=str((account or {}).get("username") or "anonymous").strip() or "anonymous",
        role=str((account or {}).get("role") or "collaborator").strip().lower() or "collaborator",
        persona=str((account or {}).get("primary_persona") or "developer").strip().lower() or "developer",
        branch=branch,
        source_id=source_id,
        working_set_id=eff_ws,
        doc_keys=clean_keys,
        use_active_working_set=False,
        approved_only=False,
    )
    return scope.get("allowed_doc_keys"), list(scope.get("denied_doc_keys") or [])


def _parse_json_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {}
    return {}


def _master_has_kb_layout_column() -> bool:
    """Check dual-dialect whether `master_projects.kb_layout_json` exists without aborting PG txn."""
    try:
        with tenant_manager._lock:
            _db, _conn, is_pg, _ = tenant_manager._get_master_context()
            if not tenant_manager._master_table_exists("master_projects"):
                return False
            if is_pg:
                row = tenant_manager._master_fetchone(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = ? AND column_name = ?",
                    ("master_projects", "kb_layout_json"),
                )
                return row is not None
            rows = tenant_manager._master_fetchall("PRAGMA table_info(master_projects)")
            return any(str(r.get("name") or "") == "kb_layout_json" for r in rows)
    except Exception:
        return False


def _load_project_kb_layout_record(project_id: str) -> Optional[Dict[str, Any]]:
    """Load KB layout and workspace binding metadata for `project_id` from `master_projects`."""
    try:
        binding = tenant_manager.get_project_workspace_binding(project_id)
    except Exception:
        logger.debug("KB layout binding lookup skipped for %s", project_id, exc_info=True)
        return None
    if binding is None:
        return None

    has_col = ("kb_layout" in binding) or ("kb_layout_json" in binding)
    kb_layout = _parse_json_dict(
        binding.get("kb_layout")
        if "kb_layout" in binding and isinstance(binding.get("kb_layout"), dict)
        else binding.get("kb_layout_json")
    )
    if not has_col and _master_has_kb_layout_column():
        has_col = True
        try:
            with tenant_manager._lock:
                row = tenant_manager._master_fetchone(
                    "SELECT kb_layout_json FROM master_projects WHERE project_id = ?",
                    (binding["project_id"],),
                )
                if row:
                    kb_layout = _parse_json_dict(row.get("kb_layout_json"))
        except Exception:
            logger.debug("kb_layout_json read skipped for %s", project_id, exc_info=True)

    folder_mapping = _parse_json_dict(
        binding.get("folder_mapping")
        if isinstance(binding.get("folder_mapping"), dict)
        else binding.get("folder_mapping_json")
    )
    strict_raw = binding.get("strict_fixed_doc_folders")
    strict_val = True if strict_raw is None else bool(int(strict_raw))
    return {
        "project_id": binding.get("project_id") or project_id,
        "workspace_rel_path": binding.get("workspace_rel_path"),
        "source_rel_path": binding.get("source_rel_path"),
        "docs_rel_path": binding.get("docs_rel_path"),
        "folder_mapping": folder_mapping,
        "strict_fixed_doc_folders": strict_val,
        "kb_layout": kb_layout,
        "has_kb_layout_col": has_col,
    }


def _extract_doc_folder_mapping_from_layout(normalized_layout: Dict[str, Any]) -> Dict[str, str]:
    """Extract valid `{folder_pattern: doc_group_id}` entries from a normalized KB layout."""
    candidates: Dict[str, str] = {}

    def _add_pair(raw_pat: Any, raw_grp: Any) -> None:
        if not isinstance(raw_pat, str) or not isinstance(raw_grp, str):
            return
        pat_clean = raw_pat.strip()
        grp_clean = raw_grp.strip().lower()
        if not pat_clean or pat_clean == "." or grp_clean not in doc_taxonomy.ALL_DOC_GROUP_IDS:
            return
        try:
            cleaned = doc_taxonomy.normalize_custom_folder_mapping({pat_clean: grp_clean})
            candidates.update(cleaned)
        except ValueError:
            return

    raw_entries = normalized_layout.get("entries")
    if isinstance(raw_entries, list):
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            if item.get("enabled") is False:
                continue
            layer = str(item.get("layer") or "").strip().lower()
            if layer != "docs":
                continue
            _add_pair(item.get("path"), item.get("doc_group"))

    for dict_key in ("folder_mapping", "doc_group_map", "doc_groups"):
        raw_map = normalized_layout.get(dict_key)
        if isinstance(raw_map, dict):
            for pat, grp in raw_map.items():
                _add_pair(pat, grp)

    return candidates


def _persist_project_kb_layout(
    project_id: str,
    normalized_layout: Dict[str, Any],
    *,
    sync_doc_folder_mapping: bool = True,
    strict_fixed_doc_folders: Optional[bool] = None,
) -> Dict[str, Any]:
    """Persist normalized `kb_layout_json` (and optional doc-folder settings) on `master_projects`."""
    existing = tenant_manager.get_project_workspace_binding(project_id)
    if existing is None:
        raise HTTPException(
            status_code=404,
            detail=f"Project '{project_id}' not found.",
        )

    has_layout_col = (
        ("kb_layout_json" in existing)
        or ("kb_layout" in existing)
        or _master_has_kb_layout_column()
    )
    if not has_layout_col:
        raise HTTPException(
            status_code=503,
            detail="KB layout storage column (kb_layout_json) is not yet migrated.",
        )

    layout_json = json.dumps(normalized_layout, ensure_ascii=False, separators=(",", ":"))
    updates: Dict[str, Any] = {"kb_layout_json": layout_json}
    if strict_fixed_doc_folders is not None:
        updates["strict_fixed_doc_folders"] = 1 if strict_fixed_doc_folders else 0

    if sync_doc_folder_mapping:
        extracted_fm = _extract_doc_folder_mapping_from_layout(normalized_layout)
        if extracted_fm:
            current_fm = _parse_json_dict(existing.get("folder_mapping") or existing.get("folder_mapping_json"))
            merged_fm = dict(current_fm)
            merged_fm.update(extracted_fm)
            clean_merged = doc_taxonomy.normalize_custom_folder_mapping(merged_fm)
            updates["folder_mapping_json"] = json.dumps(
                clean_merged, ensure_ascii=False, separators=(",", ":")
            )

    updated = tenant_manager.update_project_workspace_binding(project_id, **updates)
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail=f"Project '{project_id}' not found.",
        )

    persisted_via_tm = ("kb_layout_json" in updated) or ("kb_layout" in updated)
    if not persisted_via_tm:
        now_ms = int(time.time() * 1000)
        with tenant_manager._lock:
            tenant_manager._master_execute(
                "UPDATE master_projects SET kb_layout_json = ?, updated_at = ? WHERE project_id = ?",
                (layout_json, now_ms, updated["project_id"]),
            )
    return updated


def _get_kb_build_timeout_seconds() -> float:
    raw = os.getenv("PB_KB_BUILD_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return _DEFAULT_KB_BUILD_TIMEOUT_SECONDS
    try:
        val = float(raw)
    except ValueError:
        return _DEFAULT_KB_BUILD_TIMEOUT_SECONDS
    return max(_MIN_KB_BUILD_TIMEOUT_SECONDS, min(val, _MAX_KB_BUILD_TIMEOUT_SECONDS))


def _prune_kb_build_jobs_locked() -> None:
    while len(_KB_BUILD_JOBS) > _KB_BUILD_JOBS_MAX:
        evict_key: Optional[str] = None
        for k, v in _KB_BUILD_JOBS.items():
            if v.get("status") in _TERMINAL_JOB_STATUSES:
                evict_key = k
                break
        if evict_key is None:
            evict_key = next(iter(_KB_BUILD_JOBS))
        _KB_BUILD_JOBS.pop(evict_key, None)


def _create_kb_build_job(
    *,
    project_id: str,
    branch: str,
    source_id: Optional[str],
    created_by: str,
) -> Dict[str, Any]:
    job_id = f"kbbj_{uuid.uuid4().hex}"
    now_ms = int(time.time() * 1000)
    job: Dict[str, Any] = {
        "job_id": job_id,
        "project_id": project_id,
        "branch": branch,
        "source_id": source_id,
        "status": "queued",
        "progress": 0,
        "phase": "queued",
        "message": "Queued knowledge base build.",
        "created_by": created_by,
        "created_at": now_ms,
        "updated_at": now_ms,
        "started_at": None,
        "finished_at": None,
        "result": None,
        "error": None,
        "cancel_event": threading.Event(),
    }
    with _KB_BUILD_JOBS_LOCK:
        _KB_BUILD_JOBS[job_id] = job
        _KB_BUILD_JOBS.move_to_end(job_id)
        _prune_kb_build_jobs_locked()
    return job


def _update_kb_build_job(job_id: str, **updates: Any) -> None:
    now_ms = int(time.time() * 1000)
    with _KB_BUILD_JOBS_LOCK:
        job = _KB_BUILD_JOBS.get(job_id)
        if job is None:
            return
        cur_status = job.get("status")
        next_status = updates.get("status")
        if cur_status in _TERMINAL_JOB_STATUSES and next_status not in _TERMINAL_JOB_STATUSES:
            return
        if cur_status in ("cancelling", "cancelled") and next_status == "running":
            updates.pop("status", None)
        if cur_status == "cancelling" and next_status is None:
            updates.pop("phase", None)
            updates.pop("message", None)
        job.update(updates)
        job["updated_at"] = now_ms
        _KB_BUILD_JOBS.move_to_end(job_id)


def _serialize_kb_build_job(
    job: Dict[str, Any],
    *,
    include_result: bool = False,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "job_id": job["job_id"],
        "project_id": job["project_id"],
        "branch": job["branch"],
        "source_id": job.get("source_id"),
        "status": job["status"],
        "progress": job["progress"],
        "phase": job["phase"],
        "message": job["message"],
        "created_by": job.get("created_by") or "system",
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "error": job.get("error"),
    }
    if include_result and job.get("status") == "completed":
        out["result"] = job.get("result")
    return out


def _make_kb_progress_callback(job_id: str) -> Callable[..., None]:
    def _progress_cb(*args: Any, **kwargs: Any) -> None:
        pct_raw: Any = kwargs.get("progress", kwargs.get("pct", 0))
        phase_raw: Any = kwargs.get("phase", "")
        msg_raw: Any = kwargs.get("message", "")
        if args:
            if isinstance(args[0], dict):
                payload = args[0]
                pct_raw = payload.get("progress", payload.get("pct", pct_raw))
                phase_raw = payload.get("phase", phase_raw)
                msg_raw = payload.get("message", msg_raw)
            else:
                pct_raw = args[0]
                if len(args) >= 2:
                    phase_raw = args[1]
                if len(args) >= 3:
                    msg_raw = args[2]
        try:
            pct_int = max(0, min(99, int(pct_raw)))
        except (TypeError, ValueError):
            pct_int = 0
        eff_phase = str(phase_raw or "building")[:80]
        eff_msg = (sanitize_secret(str(msg_raw or "")) or "")[:300]
        _update_kb_build_job(
            job_id,
            status="running",
            progress=pct_int,
            phase=eff_phase,
            message=eff_msg,
        )

    return _progress_cb


def _register_kb_build_task(task: asyncio.Task[Any]) -> None:
    _KB_BUILD_JOB_TASKS.add(task)
    task.add_done_callback(_KB_BUILD_JOB_TASKS.discard)


def _is_kb_cancelled_exc(exc: BaseException) -> bool:
    if isinstance(exc, asyncio.CancelledError):
        return True
    if type(exc).__name__ == "KBBuildCancelledError":
        return True
    cancel_cls = getattr(kb_linker_mod, "KBBuildCancelledError", None)
    return isinstance(cancel_cls, type) and issubclass(cancel_cls, BaseException) and isinstance(exc, cancel_cls)


def _build_unified_kb_kwargs(
    builder: UnifiedKBBuilder,
    *,
    project_id: str,
    branch: str,
    persist_memory: bool,
    output_dir: Optional[str],
    generate_office_exports: bool,
    store: GraphStore,
    db_path: Optional[str],
    device: str,
    ocr_device: str,
    ocr_engine: str,
    workers: Optional[int],
    semantic_engine: str,
    kb_layout: Optional[Dict[str, Any]],
    folder_mapping: Optional[Dict[str, str]],
    cancel_event: threading.Event,
    progress_callback: Optional[Callable[..., None]],
    skip_heavy_ocr: bool,
) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {
        "project_id": project_id,
        "branch": branch,
        "persist_memory": persist_memory,
        "output_dir": output_dir,
        "generate_office_exports": generate_office_exports,
        "store": store,
        "db_path": db_path,
        "device": device,
        "ocr_device": ocr_device,
        "ocr_engine": ocr_engine,
        "workers": workers,
        "semantic_engine": semantic_engine,
    }
    optional_kwargs: Dict[str, Any] = {
        "kb_layout": kb_layout,
        "folder_mapping": folder_mapping,
        "cancel_event": cancel_event,
        "progress_callback": progress_callback,
        "skip_heavy_ocr": skip_heavy_ocr,
    }
    try:
        params = inspect.signature(builder.build_unified_kb).parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        for k, v in optional_kwargs.items():
            if accepts_var_kw or k in params:
                kwargs[k] = v
    except (TypeError, ValueError):
        kwargs.update(optional_kwargs)
    return kwargs


async def _execute_kb_build(
    *,
    project_id: str,
    branch: str,
    resolved_workspace: Path,
    resolved_output: Optional[Path],
    persist_memory: bool,
    generate_office_exports: bool,
    device: str,
    ocr_device: str,
    ocr_engine: str,
    workers: Optional[int],
    semantic_engine: str,
    kb_layout: Optional[Dict[str, Any]],
    folder_mapping: Optional[Dict[str, str]],
    cancel_event: threading.Event,
    progress_callback: Optional[Callable[..., None]],
    skip_heavy_ocr: bool,
    timeout_seconds: float,
) -> Dict[str, Any]:
    if cancel_event.is_set():
        cancel_cls = getattr(kb_linker_mod, "KBBuildCancelledError", None)
        if isinstance(cancel_cls, type) and issubclass(cancel_cls, Exception):
            raise cancel_cls("KB build cancelled before start")
        raise asyncio.CancelledError("KB build cancelled before start")

    store = _get_store()
    db_path = _get_db_path()
    try:
        builder = UnifiedKBBuilder(
            workspace_path=resolved_workspace,
            device=device,
            ocr_device=ocr_device,
            ocr_engine=ocr_engine,
        )
        call_kwargs = _build_unified_kb_kwargs(
            builder,
            project_id=project_id,
            branch=branch,
            persist_memory=persist_memory,
            output_dir=str(resolved_output) if resolved_output else None,
            generate_office_exports=generate_office_exports,
            store=store,
            db_path=db_path,
            device=device,
            ocr_device=ocr_device,
            ocr_engine=ocr_engine,
            workers=workers,
            semantic_engine=semantic_engine,
            kb_layout=kb_layout,
            folder_mapping=folder_mapping,
            cancel_event=cancel_event,
            progress_callback=progress_callback,
            skip_heavy_ocr=skip_heavy_ocr,
        )
        return await asyncio.wait_for(
            builder.build_unified_kb(**call_kwargs),
            timeout=timeout_seconds,
        )
    finally:
        store.close()


async def _run_kb_build_job(
    job_id: str,
    *,
    project_id: str,
    branch: str,
    resolved_workspace: Path,
    resolved_output: Optional[Path],
    persist_memory: bool,
    generate_office_exports: bool,
    device: str,
    ocr_device: str,
    ocr_engine: str,
    workers: Optional[int],
    semantic_engine: str,
    kb_layout: Optional[Dict[str, Any]],
    folder_mapping: Optional[Dict[str, str]],
    cancel_event: threading.Event,
    skip_heavy_ocr: bool,
    timeout_seconds: float,
) -> None:
    started_ms = int(time.time() * 1000)
    _update_kb_build_job(
        job_id,
        status="running",
        progress=5,
        phase="initializing",
        message="Starting knowledge base build...",
        started_at=started_ms,
    )
    progress_cb = _make_kb_progress_callback(job_id)
    try:
        res = await _execute_kb_build(
            project_id=project_id,
            branch=branch,
            resolved_workspace=resolved_workspace,
            resolved_output=resolved_output,
            persist_memory=persist_memory,
            generate_office_exports=generate_office_exports,
            device=device,
            ocr_device=ocr_device,
            ocr_engine=ocr_engine,
            workers=workers,
            semantic_engine=semantic_engine,
            kb_layout=kb_layout,
            folder_mapping=folder_mapping,
            cancel_event=cancel_event,
            progress_callback=progress_cb,
            skip_heavy_ocr=skip_heavy_ocr,
            timeout_seconds=timeout_seconds,
        )
        finished_ms = int(time.time() * 1000)
        if cancel_event.is_set():
            _update_kb_build_job(
                job_id,
                status="cancelled",
                phase="cancelled",
                message="Knowledge base build cancelled.",
                error=None,
                finished_at=finished_ms,
            )
        else:
            _update_kb_build_job(
                job_id,
                status="completed",
                progress=100,
                phase="completed",
                message="Knowledge base build completed.",
                result=res,
                error=None,
                finished_at=finished_ms,
            )
    except asyncio.TimeoutError:
        cancel_event.set()
        finished_ms = int(time.time() * 1000)
        _update_kb_build_job(
            job_id,
            status="failed",
            phase="timeout",
            message=f"Knowledge base build timed out after {int(timeout_seconds)}s.",
            error="timeout",
            finished_at=finished_ms,
        )
    except BaseException as exc:
        finished_ms = int(time.time() * 1000)
        if _is_kb_cancelled_exc(exc):
            _update_kb_build_job(
                job_id,
                status="cancelled",
                phase="cancelled",
                message="Knowledge base build cancelled.",
                error=None,
                finished_at=finished_ms,
            )
        else:
            logger.exception("Background KB build job %s failed for %s", job_id, project_id)
            err_msg = sanitize_secret(exc) or type(exc).__name__
            _update_kb_build_job(
                job_id,
                status="failed",
                phase="failed",
                message=err_msg[:300],
                error=err_msg[:500],
                finished_at=finished_ms,
            )
    finally:
        finished_ms = int(time.time() * 1000)
        with _KB_BUILD_JOBS_LOCK:
            job = _KB_BUILD_JOBS.get(job_id)
            if job is not None and job.get("status") not in _TERMINAL_JOB_STATUSES:
                terminal = "cancelled" if cancel_event.is_set() else "failed"
                job["status"] = terminal
                job["phase"] = terminal
                job["message"] = (
                    "Knowledge base build cancelled."
                    if terminal == "cancelled"
                    else "Knowledge base build terminated unexpectedly."
                )
                job["finished_at"] = finished_ms
                job["updated_at"] = finished_ms


@router.get("/layout")
async def get_kb_layout(
    project_id: str = Query("project-brain", description="Project identifier"),
    request: Request = None,
):
    """Fetch per-project flexible KB layout, doc folder mapping, and bound workspace path."""
    base_proj, _parsed_src, _parsed_br = parse_tenant_spec(project_id or "project-brain")
    _authorize_kb(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=base_proj,
    )
    record = await asyncio.to_thread(_load_project_kb_layout_record, base_proj)
    resolved_ws = _resolve_bound_project_dir(base_proj)
    if record is None:
        return {
            "status": "ok",
            "project_id": base_proj,
            "workspace_path": str(resolved_ws) if resolved_ws is not None else None,
            "workspace_rel_path": None,
            "source_rel_path": None,
            "docs_rel_path": None,
            "kb_layout": {},
            "folder_mapping": {},
            "strict_fixed_doc_folders": True,
        }

    return {
        "status": "ok",
        "project_id": base_proj,
        "workspace_path": str(resolved_ws) if resolved_ws is not None else record.get("workspace_rel_path"),
        "workspace_rel_path": record.get("workspace_rel_path"),
        "source_rel_path": record.get("source_rel_path"),
        "docs_rel_path": record.get("docs_rel_path"),
        "kb_layout": record.get("kb_layout") or {},
        "folder_mapping": record.get("folder_mapping") or {},
        "strict_fixed_doc_folders": bool(record.get("strict_fixed_doc_folders", True)),
    }


@router.post("/layout/auto-discover")
async def auto_discover_kb_layout_route(
    req: KBLayoutAutoDiscoverRequest,
    request: Request = None,
):
    """Auto-discover code, doc, test, and export layout for a project workspace."""
    base_proj, _parsed_src, _parsed_br = parse_tenant_spec(req.project_id or "project-brain")
    account = _authorize_kb(
        request,
        min_role="collaborator",
        any_capabilities=("kb:build", "docs:manage_folders"),
        project_id=base_proj,
    )
    resolved_path = _validate_safe_path(
        req.workspace_path,
        "workspace_path",
        project_id=base_proj,
        is_admin=_is_admin_account(account),
        must_exist=True,
    )
    clamped_depth = max(1, min(int(req.max_depth), 4))
    discover_fn = getattr(doc_taxonomy, "auto_discover_kb_layout", None)
    if not callable(discover_fn):
        raise HTTPException(
            status_code=501,
            detail="KB layout auto-discovery helper is not available.",
        )

    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(discover_fn, resolved_path, max_depth=clamped_depth),
            timeout=_KB_LAYOUT_DISCOVER_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail="KB layout auto-discovery timed out after 10 seconds.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "status": "ok",
        "project_id": base_proj,
        "workspace_path": str(resolved_path),
        "discovered": result,
    }


@router.put("/layout")
async def update_kb_layout(
    req: KBLayoutUpdateRequest,
    request: Request = None,
):
    """Validate and persist flexible per-project KB layout configuration on `master_projects`."""
    _check_read_only()
    base_proj, _parsed_src, _parsed_br = parse_tenant_spec(req.project_id or "project-brain")
    _authorize_kb(
        request,
        min_role="collaborator",
        any_capabilities=("kb:build", "docs:manage_folders"),
        project_id=base_proj,
    )
    normalize_fn = getattr(doc_taxonomy, "normalize_kb_layout_config", None)
    if not callable(normalize_fn):
        raise HTTPException(
            status_code=501,
            detail="KB layout normalization helper is not available.",
        )
    try:
        normalized = normalize_fn(req.kb_layout)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await asyncio.to_thread(
        _persist_project_kb_layout,
        base_proj,
        normalized,
        sync_doc_folder_mapping=req.sync_doc_folder_mapping,
        strict_fixed_doc_folders=req.strict_fixed_doc_folders,
    )
    return {
        "status": "ok",
        "project_id": base_proj,
        "kb_layout": normalized,
    }


@router.post("/build")
async def build_kb(req: KBBuildRequest, request: Request = None):
    """Trigger end-to-end Knowledge Base synthesis (sync by default, or non-blocking 202 background job)."""
    _check_read_only()
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        req.project_id or "project-brain",
        default_branch=(req.branch.strip() if req.branch and req.branch.strip() else eff_root),
        default_source=req.source_id,
    )
    eff_source = req.source_id.strip() if req.source_id and req.source_id.strip() else parsed_src
    eff_branch = (
        req.branch.strip()
        if (req.branch and req.branch.strip() and (req.branch.strip() != "main" or ":" not in (req.project_id or "")))
        else (parsed_br or eff_root)
    )
    account = _authorize_kb(
        request,
        min_role="collaborator",
        capability="kb:build",
        project_id=base_proj,
        source_id=eff_source,
    )
    is_admin = _is_admin_account(account)
    resolved_workspace = _validate_safe_path(
        req.workspace_path,
        "workspace_path",
        project_id=base_proj,
        is_admin=is_admin,
        must_exist=True,
    )
    resolved_output = _validate_safe_path(
        None if (req.output_dir is not None and req.output_dir == "") else req.output_dir,
        "output_dir",
        allow_none=True,
        project_id=base_proj,
        is_admin=is_admin,
        must_exist=False,
        base_dir=resolved_workspace,
    )

    record = await asyncio.to_thread(_load_project_kb_layout_record, base_proj)
    folder_mapping: Optional[Dict[str, str]] = (
        dict(record.get("folder_mapping") or {}) if record is not None else {}
    )
    eff_kb_layout: Optional[Dict[str, Any]] = None
    if req.kb_layout is not None:
        normalize_fn = getattr(doc_taxonomy, "normalize_kb_layout_config", None)
        if not callable(normalize_fn):
            raise HTTPException(
                status_code=501,
                detail="KB layout normalization helper is not available.",
            )
        try:
            eff_kb_layout = normalize_fn(req.kb_layout)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif record is not None and record.get("kb_layout"):
        eff_kb_layout = dict(record.get("kb_layout") or {})

    eff_device = req.device or "auto"
    eff_ocr_device = req.ocr_device or "auto"
    eff_ocr_engine = req.ocr_engine or "auto"
    eff_semantic_engine = req.semantic_engine or "auto"
    timeout_seconds = _get_kb_build_timeout_seconds()

    if req.background:
        actor_username = str((account or {}).get("username") or "system").strip() or "system"
        job = _create_kb_build_job(
            project_id=base_proj,
            branch=eff_branch,
            source_id=eff_source,
            created_by=actor_username,
        )
        task = asyncio.create_task(
            _run_kb_build_job(
                job["job_id"],
                project_id=base_proj,
                branch=eff_branch,
                resolved_workspace=resolved_workspace,
                resolved_output=resolved_output,
                persist_memory=req.persist_memory,
                generate_office_exports=req.generate_office_exports,
                device=eff_device,
                ocr_device=eff_ocr_device,
                ocr_engine=eff_ocr_engine,
                workers=req.workers,
                semantic_engine=eff_semantic_engine,
                kb_layout=eff_kb_layout,
                folder_mapping=folder_mapping,
                cancel_event=job["cancel_event"],
                skip_heavy_ocr=req.skip_heavy_ocr,
                timeout_seconds=timeout_seconds,
            )
        )
        _register_kb_build_task(task)
        return JSONResponse(
            status_code=202,
            content={
                "job_id": job["job_id"],
                "project_id": job["project_id"],
                "branch": job["branch"],
                "status": job["status"],
                "progress": job["progress"],
                "phase": job["phase"],
                "message": job["message"],
            },
        )

    sync_cancel_event = threading.Event()
    try:
        res = await _execute_kb_build(
            project_id=base_proj,
            branch=eff_branch,
            resolved_workspace=resolved_workspace,
            resolved_output=resolved_output,
            persist_memory=req.persist_memory,
            generate_office_exports=req.generate_office_exports,
            device=eff_device,
            ocr_device=eff_ocr_device,
            ocr_engine=eff_ocr_engine,
            workers=req.workers,
            semantic_engine=eff_semantic_engine,
            kb_layout=eff_kb_layout,
            folder_mapping=folder_mapping,
            cancel_event=sync_cancel_event,
            progress_callback=None,
            skip_heavy_ocr=req.skip_heavy_ocr,
            timeout_seconds=timeout_seconds,
        )
        return res
    except asyncio.TimeoutError as exc:
        sync_cancel_event.set()
        raise HTTPException(
            status_code=504,
            detail=f"Knowledge base build timed out after {int(timeout_seconds)}s.",
        ) from exc
    except BaseException as exc:
        if _is_kb_cancelled_exc(exc):
            raise HTTPException(status_code=409, detail="Knowledge base build cancelled.") from exc
        if isinstance(exc, HTTPException):
            raise
        if not isinstance(exc, Exception):
            raise
        logger.exception("POST /kb/build failed for %s", base_proj)
        raise HTTPException(
            status_code=500,
            detail=sanitize_secret(exc) or "Knowledge base build failed.",
        ) from exc


@router.get("/build/jobs")
async def list_kb_build_jobs(
    project_id: str = Query(..., description="Project identifier"),
    limit: int = Query(default=20, ge=1, le=100),
    request: Request = None,
):
    """List background KB build jobs scoped strictly to `project_id`."""
    base_proj, _parsed_src, _parsed_br = parse_tenant_spec(project_id)
    _authorize_kb(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=base_proj,
    )
    with _KB_BUILD_JOBS_LOCK:
        matching = [
            _serialize_kb_build_job(j, include_result=False)
            for j in _KB_BUILD_JOBS.values()
            if j.get("project_id") == base_proj
        ]
    matching.sort(key=lambda item: int(item.get("created_at") or 0), reverse=True)
    return {
        "status": "ok",
        "project_id": base_proj,
        "jobs": matching[:limit],
    }


@router.get("/build/jobs/{job_id}")
async def get_kb_build_job(
    job_id: str,
    project_id: str = Query(..., description="Project identifier"),
    request: Request = None,
):
    """Fetch status, progress, and terminal result of a project-scoped KB build job."""
    base_proj, _parsed_src, _parsed_br = parse_tenant_spec(project_id)
    _authorize_kb(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=base_proj,
    )
    with _KB_BUILD_JOBS_LOCK:
        job = _KB_BUILD_JOBS.get(job_id)
        if job is None or job.get("project_id") != base_proj:
            raise HTTPException(status_code=404, detail=f"KB build job '{job_id}' not found")
        return _serialize_kb_build_job(job, include_result=True)


@router.post("/build/jobs/{job_id}/cancel")
async def cancel_kb_build_job(
    job_id: str,
    project_id: str = Query(..., description="Project identifier"),
    request: Request = None,
):
    """Request cooperative cancellation of a running project-scoped KB build job."""
    _check_read_only()
    base_proj, _parsed_src, _parsed_br = parse_tenant_spec(project_id)
    _authorize_kb(
        request,
        min_role="collaborator",
        capability="kb:build",
        project_id=base_proj,
    )
    now_ms = int(time.time() * 1000)
    with _KB_BUILD_JOBS_LOCK:
        job = _KB_BUILD_JOBS.get(job_id)
        if job is None or job.get("project_id") != base_proj:
            raise HTTPException(status_code=404, detail=f"KB build job '{job_id}' not found")
        if job.get("status") not in _TERMINAL_JOB_STATUSES:
            job["cancel_event"].set()
            job["status"] = "cancelling"
            job["phase"] = "cancelling"
            job["message"] = "Cancellation requested."
            job["updated_at"] = now_ms
            _KB_BUILD_JOBS.move_to_end(job_id)
        return _serialize_kb_build_job(job, include_result=False)


@router.get("/trace")
async def trace_code_and_docs(
    project_id: str = "project-brain",
    target: str = Query(..., description="Target symbol name, route, file path, or doc heading"),
    branch: str = "main",
    workspace_path: Optional[str] = Query(default=None),
    request: Request = None,
):
    """Inspect cross-layer traceability connecting AST code nodes, documentation chunks, and verified tests."""
    base_proj, parsed_src, parsed_br = parse_tenant_spec(project_id or "project-brain", default_branch=branch)
    eff_branch = (
        branch.strip()
        if (branch and branch.strip() and (branch.strip() != "main" or ":" not in (project_id or "")))
        else (parsed_br or "main")
    )
    account = _authorize_kb(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=base_proj,
        source_id=parsed_src,
    )
    resolved_workspace = _validate_safe_path(
        workspace_path,
        "workspace_path",
        project_id=base_proj,
        is_admin=_is_admin_account(account),
        must_exist=True,
    )
    store = _get_store()
    try:
        builder = UnifiedKBBuilder(workspace_path=resolved_workspace)
        builder.store = store
        res = builder.trace_code_and_docs(
            project_id=base_proj,
            target=target,
            branch=eff_branch,
        )
        return res.model_dump()
    finally:
        store.close()


@router.get("/coverage")
async def get_kb_coverage(
    project_id: str = "project-brain",
    branch: str = "main",
    workspace_path: Optional[str] = Query(default=None),
    request: Request = None,
):
    """Fetch repository-wide documentation and test coverage metrics, gap statistics, and drift alerts."""
    base_proj, parsed_src, parsed_br = parse_tenant_spec(project_id or "project-brain", default_branch=branch)
    eff_branch = (
        branch.strip()
        if (branch and branch.strip() and (branch.strip() != "main" or ":" not in (project_id or "")))
        else (parsed_br or "main")
    )
    account = _authorize_kb(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=base_proj,
        source_id=parsed_src,
    )
    resolved_workspace = _validate_safe_path(
        workspace_path,
        "workspace_path",
        project_id=base_proj,
        is_admin=_is_admin_account(account),
        must_exist=True,
    )
    store = _get_store()
    try:
        builder = UnifiedKBBuilder(workspace_path=resolved_workspace)
        builder.store = store
        res = builder.get_kb_coverage_report(
            project_id=base_proj,
            branch=eff_branch,
        )
        return res.model_dump()
    finally:
        store.close()


@router.post("/export")
async def export_kb_artifacts(req: KBExportRequest, request: Request = None):
    """Generate on-demand Markdown Wiki and multimodal Office suite artifacts from current GraphStore."""
    _check_read_only()
    account = _authorize_kb(
        request,
        min_role="collaborator",
        capability="export:download",
        project_id=req.project_id,
    )
    is_admin = _is_admin_account(account)
    resolved_workspace = _validate_safe_path(
        req.workspace_path,
        "workspace_path",
        project_id=req.project_id,
        is_admin=is_admin,
        must_exist=True,
    )

    if req.output_dir is not None and str(req.output_dir).strip() != "":
        resolved_output = _validate_safe_path(
            req.output_dir,
            "output_dir",
            project_id=req.project_id,
            is_admin=is_admin,
            must_exist=False,
            base_dir=resolved_workspace,
        )
        wiki_dir = resolved_output / "wiki" if "wiki" not in resolved_output.parts else resolved_output
        exports_dir = resolved_output / "exports" if "exports" not in resolved_output.parts else resolved_output
    else:
        slug, exports_dir = _resolve_kb_exports_dir(resolved_workspace, req.project_id)
        kb_base = resolved_workspace / "docs" / "kb"
        wiki_dir = resolve_project_jailed_path(
            kb_base,
            req.project_id,
            "wiki",
            allow_subdirs=False,
        )
        resolved_output = (kb_base / slug).resolve()

    store = _get_store()
    try:
        subgraph = store.get_resolved_subgraph(req.project_id, req.branch, limit=100000)
    finally:
        store.close()

    synthesizer = ProjectDocSynthesizer(workspace_path=resolved_workspace)
    resolved_output.mkdir(parents=True, exist_ok=True)

    artifacts: List[Dict[str, Any]] = []
    target_formats = [f.lower().strip() for f in req.formats] if req.formats else ["wiki", "docx", "xlsx", "pptx"]

    cross_source_relations: Optional[List[Dict[str, Any]]] = None
    try:
        from ...core.tenant_manager import tenant_manager
        if getattr(tenant_manager, "_master_db", None) is not None:
            raw_rels = tenant_manager.list_cross_source_relations(req.project_id)
            cross_source_relations = [r for r in raw_rels if r.get("status") != "rejected"]
    except Exception as exc:
        logger.debug("Cross-source relations lookup skipped in /kb/export for %s: %s", req.project_id, exc)

    if "wiki" in target_formats:
        wiki_pages = synthesizer.synthesize_wiki(
            subgraph,
            output_dir=wiki_dir,
            cross_source_relations=cross_source_relations,
        )
        artifacts.append({"format": "wiki", "count": len(wiki_pages), "dir": str(wiki_dir)})

    if "docx" in target_formats:
        exports_dir.mkdir(parents=True, exist_ok=True)
        docx_file = exports_dir / "ProjectBrain_Architecture_Spec.docx"
        r = synthesizer.export_docx_specification(subgraph, output_path=docx_file)
        artifacts.append(r.model_dump())

    if "xlsx" in target_formats:
        exports_dir.mkdir(parents=True, exist_ok=True)
        xlsx_file = exports_dir / "ProjectBrain_Traceability_Matrix.xlsx"
        linker_index = {
            "links": [
                e
                for e in subgraph.get("edges", [])
                if e.get("relation")
                in (
                    "documents_symbol",
                    "documented_in",
                    "conceptually_related_to",
                    "verifies_symbol",
                    "verifies_requirement",
                    "specifies_endpoint",
                )
            ],
            "chunks": [n for n in subgraph.get("nodes", []) if n.get("file_type") == "document"],
            "coverage": {},
        }
        r = synthesizer.export_xlsx_traceability_matrix(subgraph, output_path=xlsx_file, linker_index=linker_index)
        artifacts.append(r.model_dump())

    if "pptx" in target_formats:
        exports_dir.mkdir(parents=True, exist_ok=True)
        pptx_file = exports_dir / "ProjectBrain_Architecture_Deck.pptx"
        r = synthesizer.export_pptx_architecture_deck(subgraph, output_path=pptx_file)
        artifacts.append(r.model_dump())

    return {
        "status": "success",
        "project_id": req.project_id,
        "branch": req.branch,
        "output_dir": str(resolved_output),
        "exports_dir": str(exports_dir),
        "formats": target_formats,
        "artifacts": artifacts,
    }


@router.get("/exports/list")
async def list_kb_exports(
    project_id: str = Query(..., description="Project identifier"),
    workspace_path: Optional[str] = Query(default=None),
    request: Request = None,
):
    """List downloadable KB export artifacts strictly inside `docs/kb/<sanitized_project_id>/exports`."""
    account = _authorize_kb(
        request,
        min_role="reader",
        capability="export:download",
        project_id=project_id,
    )
    resolved_workspace = _validate_safe_path(
        workspace_path,
        "workspace_path",
        project_id=project_id,
        is_admin=_is_admin_account(account),
        must_exist=True,
    )
    slug, exports_dir = _resolve_kb_exports_dir(resolved_workspace, project_id)

    files: List[Dict[str, Any]] = []
    if exports_dir.exists() and exports_dir.is_dir():
        for entry in sorted(exports_dir.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.name.startswith("."):
                continue
            ext = entry.suffix.lower()
            if ext not in _ALLOWED_EXPORT_EXTENSIONS:
                continue
            stat_res = entry.stat()
            files.append(
                {
                    "filename": entry.name,
                    "extension": ext,
                    "size_bytes": int(stat_res.st_size),
                    "modified_at": int(stat_res.st_mtime * 1000),
                }
            )

    return {
        "project_id": project_id,
        "sanitized_project_id": slug,
        "exports_dir": f"docs/kb/{slug}/exports",
        "files": files,
        "exports": files,
        "total": len(files),
    }


@router.get("/exports/download")
async def download_kb_export(
    project_id: str = Query(..., description="Project identifier"),
    filename: str = Query(..., description="Strict basename inside project exports directory"),
    workspace_path: Optional[str] = Query(default=None),
    request: Request = None,
):
    """Download a project-jailed KB export artifact with safe Content-Disposition and CSP sandbox headers."""
    account = _authorize_kb(
        request,
        min_role="reader",
        capability="export:download",
        project_id=project_id,
    )
    resolved_workspace = _validate_safe_path(
        workspace_path,
        "workspace_path",
        project_id=project_id,
        is_admin=_is_admin_account(account),
        must_exist=True,
    )
    target = _resolve_kb_export_file(resolved_workspace, project_id, filename)

    ext = target.suffix.lower()
    media_type = _EXPORT_MEDIA_TYPES.get(ext, "application/octet-stream")
    safe_name = sanitize_download_filename(target.name)

    try:
        hook = get_audit_hook()
        if hook is not None:
            hook.record_audit(
                project_id=project_id,
                entity_type="export",
                entity_key=safe_name,
                action="download_kb_export",
                actor_username=(account or {}).get("username") or "system",
                actor_role=(account or {}).get("role") or "system",
                actor_persona=(account or {}).get("primary_persona") or "pm",
                auth_method=(account or {}).get("auth_method") or "internal",
                summary=f"Downloaded KB export '{safe_name}'",
            )
    except Exception:
        pass

    return Response(
        content=target.read_bytes(),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "no-store",
        },
    )


@router.get("/blind-spots")
async def get_kb_blind_spots(
    project_id: str = Query("project-brain", description="Project identifier"),
    branch: str = Query("main", description="Branch name"),
    source_id: Optional[str] = Query(None, description="Optional sub-source identifier"),
    min_doc_mentions: int = Query(2, ge=0, le=1000),
    top_god_nodes: int = Query(15, ge=0, le=200),
    working_set_id: Optional[str] = Query(None, description="Optional M9 working set ID"),
    doc_keys: Optional[str] = Query(None, description="Optional comma-separated doc keys"),
    request: Request = None,
):
    """Audit documented vs. blind-spot code modules, God Nodes, and static stack risks without executing code."""
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "project-brain",
        default_branch=(branch.strip() if branch and branch.strip() else eff_root),
        default_source=source_id,
    )
    eff_source = source_id.strip() if source_id and source_id.strip() else parsed_src
    eff_branch = (
        branch.strip()
        if (branch and branch.strip() and (branch.strip() != "main" or ":" not in (project_id or "")))
        else (parsed_br or eff_root)
    )
    account = _authorize_kb(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source,
    )
    parsed_doc_keys = (
        [k.strip() for k in doc_keys.split(",") if k.strip()]
        if doc_keys is not None and doc_keys.strip()
        else None
    )

    try:
        allowed_doc_keys, denied_doc_keys = _resolve_kb_doc_acl_scope(
            base_proj,
            account=account,
            branch=eff_branch,
            source_id=eff_source,
            working_set_id=working_set_id,
            doc_keys=parsed_doc_keys,
        )
        store = _get_store()
        try:
            return analyze_blind_spots(
                project_id=base_proj,
                branch=eff_branch,
                source_id=eff_source,
                min_doc_mentions=min_doc_mentions,
                top_god_nodes=top_god_nodes,
                store=store,
                allowed_doc_keys=allowed_doc_keys,
                denied_doc_keys=denied_doc_keys,
            )
        finally:
            store.close()
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (doc_governance.ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("GET /kb/blind-spots failed for %s", base_proj)
        raise HTTPException(status_code=500, detail=sanitize_secret(exc) or "Blind-spot analysis failed.")


@router.post("/synthesize-module-doc")
async def synthesize_kb_module_doc(
    req: KBSynthesizeModuleDocRequest,
    request: Request = None,
):
    """Synthesize a structured Architecture & Business Flow Markdown spec for an AST module."""
    _check_read_only()
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        req.project_id or "project-brain",
        default_branch=(req.branch.strip() if req.branch and req.branch.strip() else eff_root),
        default_source=req.source_id,
    )
    eff_source = req.source_id.strip() if req.source_id and req.source_id.strip() else parsed_src
    eff_branch = (
        req.branch.strip()
        if (req.branch and req.branch.strip() and (req.branch.strip() != "main" or ":" not in (req.project_id or "")))
        else (parsed_br or eff_root)
    )

    eff_status = "approved" if req.auto_approve else str(req.initial_status or "draft").strip().lower()
    if eff_status not in ("draft", "approved", "active"):
        raise HTTPException(
            status_code=400,
            detail="Invalid initial_status: must be 'draft', 'approved', or 'active'",
        )

    if eff_status != "draft":
        account = _authorize_kb(
            request,
            min_role="collaborator",
            capability="doc:approve",
            project_id=base_proj,
            source_id=eff_source,
        )
    else:
        account = _authorize_kb(
            request,
            min_role="collaborator",
            project_id=base_proj,
            source_id=eff_source,
        )

    try:
        clean_mod = validate_module_name(req.module_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    actor_username = str((account or {}).get("username") or "system").strip() or "system"
    actor_role = str((account or {}).get("role") or "system").strip().lower() or "system"
    actor_persona = str((account or {}).get("primary_persona") or "developer").strip().lower() or "developer"
    auth_method = str((account or {}).get("auth_method") or "internal").strip().lower() or "internal"

    try:
        allowed_doc_keys, denied_doc_keys = _resolve_kb_doc_acl_scope(
            base_proj,
            account=account,
            branch=eff_branch,
            source_id=eff_source,
            working_set_id=req.working_set_id,
            doc_keys=req.doc_keys,
        )
        store = _get_store()
        try:
            return await synthesize_module_doc(
                project_id=base_proj,
                module_name=clean_mod,
                branch=eff_branch,
                source_id=eff_source,
                doc_key=req.doc_key,
                save_to_doc_hub=req.save_to_doc_hub,
                initial_status=eff_status,
                max_symbols=req.max_symbols,
                actor_username=actor_username,
                actor_role=actor_role,
                actor_persona=actor_persona,
                auth_method=auth_method,
                store=store,
                allowed_doc_keys=allowed_doc_keys,
                denied_doc_keys=denied_doc_keys,
            )
        finally:
            store.close()
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (doc_governance.ConflictError, doc_versioning.ConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except doc_versioning.QuotaExceededError as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    except (doc_governance.ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("POST /kb/synthesize-module-doc failed for %s/%s", base_proj, clean_mod)
        raise HTTPException(status_code=500, detail=sanitize_secret(exc) or "Module doc synthesis failed.")
