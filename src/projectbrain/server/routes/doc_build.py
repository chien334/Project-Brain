# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Unified Document Build & Live SSE REST API Routes (spec §5.3, INV-BLD-02..04).

Mounted under ``/sources/doc-build``:
- ``GET    /sources/doc-build/targets``
- ``POST   /sources/doc-build/targets``
- ``PATCH  /sources/doc-build/targets/{target_id}``
- ``DELETE /sources/doc-build/targets/{target_id}``
- ``POST   /sources/doc-build/dry-run`` (alias: ``POST /sources/doc-build/preview``)
- ``GET    /sources/doc-build/jobs``
- ``POST   /sources/doc-build/jobs`` (202)
- ``GET    /sources/doc-build/jobs/{job_id}``
- ``POST   /sources/doc-build/jobs/{job_id}/cancel``
- ``GET    /sources/doc-build/jobs/{job_id}/stream`` (header/cookie auth only; rejects ``?token=``)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from ...core.tenant_manager import parse_tenant_spec, tenant_manager
from ...graphify_engine.doc_build_runner import (
    DocBuildJobAlreadyTerminalError,
    DocBuildJobForbiddenError,
    DocBuildJobNotFoundError,
    DocBuildLockConflictError,
    DocBuildTargetNotFoundError,
    get_default_preview_max_files,
    get_doc_build_runner,
    get_max_scan_docs_cap,
    redact_doc_job_for_caller,
    redact_doc_target_for_caller,
)
from ...graphify_engine.doc_taxonomy import (
    ALL_DOC_GROUP_IDS,
    FIXED_ROOT_FOLDER_IDS,
    export_taxonomy_payload,
    normalize_custom_folder_mapping,
)
from ...graphify_engine.workspace_guard import (
    ProjectWorkspaceNotBoundError,
    WorkspacePathError,
    WorkspaceRootUnconfiguredError,
    resolve_project_safe_dir,
)
from .auth import (
    _record_capability_denial,
    _require_capability,
    _resolve_token,
    ensure_auth_schema,
    extract_bearer_token,
    is_admin_account,
)

logger = logging.getLogger("server.routes.doc_build")

router = APIRouter(prefix="/sources/doc-build", tags=["doc-build"])

_QUERY_TOKEN_PARAMS: Tuple[str, ...] = ("token", "access_token", "api_key")
_VALID_FOLDER_MODES: frozenset[str] = frozenset({"taxonomy", "preserve", "flat"})


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class DocBuildTargetCreateRequest(BaseModel):
    project_id: str
    display_name: str
    root_id: Optional[str] = None
    workspace_root_id: Optional[str] = None
    rel_path: Optional[str] = None
    workspace_rel_path: Optional[str] = None
    branch: str = "main"
    folder_mode: str = "taxonomy"
    selected_groups: Optional[List[str]] = None
    target_id: Optional[str] = None


class DocBuildTargetUpdateRequest(BaseModel):
    project_id: str
    display_name: Optional[str] = None
    root_id: Optional[str] = None
    workspace_root_id: Optional[str] = None
    rel_path: Optional[str] = None
    workspace_rel_path: Optional[str] = None
    branch: Optional[str] = None
    folder_mode: Optional[str] = None
    selected_groups: Optional[List[str]] = None


class DocBuildDryRunRequest(BaseModel):
    project_id: str
    target_id: Optional[str] = None
    root_id: str = ""
    rel_path: str = ""
    branch: Optional[str] = None
    source_id: Optional[str] = None
    folder_mode: Optional[str] = None
    target_folder_path: str = "/"
    default_doc_role: str = "general"
    selected_groups: Optional[List[str]] = None
    selected_files: Optional[List[Any]] = None
    recursive: bool = True
    max_files: Optional[int] = Field(default=None, ge=1, le=100000)


class DocBuildJobCreateRequest(BaseModel):
    project_id: str
    target_id: Optional[str] = None
    target_display_name: Optional[str] = None
    root_id: str = ""
    rel_path: str = ""
    source_id: Optional[str] = None
    branch: Optional[str] = None
    folder_mode: Optional[str] = None
    target_folder_path: str = "/"
    default_doc_role: str = "general"
    selected_groups: Optional[List[str]] = None
    selected_files: Optional[List[Any]] = None
    items: Optional[List[Any]] = None
    initial_status: Optional[str] = None
    recursive: bool = True
    save_target: bool = True


class CancelDocBuildJobRequest(BaseModel):
    reason: str = ""


class DocFolderSettingsUpdateRequest(BaseModel):
    project_id: str
    strict_fixed_doc_folders: Optional[bool] = None
    folder_mapping: Optional[Dict[str, str]] = None


# ---------------------------------------------------------------------------
# Auth, Capability & Error Mapping Helpers
# ---------------------------------------------------------------------------


def _check_read_only() -> None:
    if os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes") or os.getenv(
        "OM_READ_ONLY", "false"
    ).lower() in ("true", "1", "yes"):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _reject_query_token_params(request: Optional[Request]) -> None:
    if request is None:
        return
    if any(param in request.query_params for param in _QUERY_TOKEN_PARAMS):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "query_token_forbidden",
                "message": "Use Authorization header instead of query token.",
            },
        )


def _is_client_portal_account(account: Dict[str, Any]) -> bool:
    if is_admin_account(account):
        return False
    caps = {str(c).strip() for c in (account.get("capabilities") or ())}
    persona = str(account.get("primary_persona") or "").strip().lower()
    preset = str(account.get("role_preset") or "").strip().lower()
    return "portal:only" in caps or persona == "client" or preset == "client"


def _effective_role_and_caps(account: Dict[str, Any]) -> Tuple[str, set[str], str]:
    eff_role = str(
        account.get("effective_project_role") or account.get("role") or "reader"
    ).strip().lower()
    raw_caps = account.get("effective_project_capabilities")
    if raw_caps is None:
        raw_caps = account.get("capabilities") or ()
    eff_caps = {str(c).strip() for c in raw_caps if str(c).strip()}
    membership_role = str(account.get("project_membership_role") or "").strip().lower()
    return eff_role, eff_caps, membership_role


def _authenticate_header_or_cookie(request: Optional[Request]) -> Dict[str, Any]:
    ensure_auth_schema()
    token = extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    account = _resolve_token(token, allow_suspended=True, touch_timestamps=True)
    if not account or account.get("status") == "disabled":
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    if account.get("status") == "suspended":
        raise HTTPException(status_code=403, detail="Account is suspended.")
    return account


def _parse_base_project(project_id: str) -> str:
    clean = str(project_id or "").strip()
    if not clean:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_project_id", "message": "project_id is required."},
        )
    base_proj, _, _ = parse_tenant_spec(clean)
    return base_proj


def _actor_fields(account: Dict[str, Any]) -> Tuple[str, str, str]:
    actor_username = str(account.get("username") or "system")
    actor_role = str(
        account.get("effective_project_role") or account.get("role") or "collaborator"
    )
    actor_persona = str(
        account.get("active_persona") or account.get("primary_persona") or "developer"
    )
    return actor_username, actor_role, actor_persona


def _require_target_reader(request: Request, project_id: str) -> Dict[str, Any]:
    """Allow project members holding doc:read / doc:read_approved / docs:import_server / doc:write / admin."""
    account = _require_capability(
        request,
        min_role="reader",
        project_id=project_id,
        require_auth=True,
    )
    if account is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot access doc build targets."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    eff_role, eff_caps, _ = _effective_role_and_caps(account)
    if eff_role == "admin":
        return account
    if eff_caps & {"doc:read", "doc:read_approved", "docs:import_server", "doc:write"}:
        return account

    detail = "Permission denied: Missing required capability (doc:read or docs:import_server)."
    _record_capability_denial(
        account,
        request,
        project_id=project_id,
        source_id=None,
        reason="missing_capability",
        detail=detail,
    )
    raise HTTPException(status_code=403, detail=detail)


def _require_doc_build_operator(request: Request, project_id: str) -> Dict[str, Any]:
    """Require authenticated collaborator/admin with BOTH docs:import_server AND doc:write."""
    account = _require_capability(
        request,
        min_role="collaborator",
        project_id=project_id,
        require_auth=True,
    )
    if account is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot manage document builds."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    eff_role, eff_caps, membership_role = _effective_role_and_caps(account)
    if eff_role == "admin":
        return account

    missing = [cap for cap in ("docs:import_server", "doc:write") if cap not in eff_caps]
    if missing:
        reason = (
            f"{membership_role}_restricted"
            if membership_role in ("kb_reader", "doc_reader")
            else "missing_capability"
        )
        detail = f"Permission denied: Missing required capability ({', '.join(missing)})."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason=reason,
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)
    return account


def _require_doc_build_job_viewer(request: Request, project_id: str) -> Dict[str, Any]:
    """Require docs:import_server, doc:write, or admin. Explicitly denies kb_reader & doc_reader."""
    account = _require_capability(
        request,
        min_role="reader",
        project_id=project_id,
        require_auth=True,
    )
    if account is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot access document build jobs."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    eff_role, eff_caps, membership_role = _effective_role_and_caps(account)
    if eff_role == "admin":
        return account
    if membership_role in ("kb_reader", "doc_reader"):
        detail = (
            f"Permission denied: Project membership '{membership_role}' cannot access "
            "document build jobs."
        )
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason=f"{membership_role}_restricted",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)
    if eff_caps & {"docs:import_server", "doc:write"}:
        return account

    detail = "Permission denied: Missing required capability (docs:import_server or doc:write)."
    _record_capability_denial(
        account,
        request,
        project_id=project_id,
        source_id=None,
        reason="missing_capability",
        detail=detail,
    )
    raise HTTPException(status_code=403, detail=detail)


_FOLDER_SETTINGS_BLOCKED_ROLES: frozenset[str] = frozenset(
    {"client", "auditor", "trainee", "kb_reader", "doc_reader"}
)


def _require_folder_settings_reader(request: Request, project_id: str) -> Dict[str, Any]:
    """Allow authenticated non-client project readers to view folder settings."""
    account = _require_capability(
        request,
        min_role="reader",
        project_id=project_id,
        require_auth=True,
    )
    if account is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot access folder settings."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)
    return account


def _require_folder_settings_manager(request: Request, project_id: str) -> Dict[str, Any]:
    """Require collaborator + ``docs:manage_folders`` or admin; blocks client/auditor/trainee/kb_reader/doc_reader."""
    account = _require_capability(
        request,
        min_role="collaborator",
        project_id=project_id,
        require_auth=True,
    )
    if account is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot update folder settings."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    eff_role, eff_caps, membership_role = _effective_role_and_caps(account)
    if eff_role == "admin" or is_admin_account(account):
        return account

    persona = str(account.get("primary_persona") or "").strip().lower()
    preset = str(account.get("role_preset") or "").strip().lower()
    blocked_match = next(
        (r for r in (membership_role, preset, persona) if r in _FOLDER_SETTINGS_BLOCKED_ROLES),
        None,
    )
    if blocked_match is not None:
        detail = (
            f"Permission denied: Role '{blocked_match}' cannot update project folder settings."
        )
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason=f"{blocked_match}_restricted",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    if "docs:manage_folders" not in eff_caps:
        detail = "Permission denied: Missing required capability (docs:manage_folders)."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="missing_capability",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)
    return account


def _map_doc_build_error(exc: Exception, *, is_admin: bool = False) -> HTTPException:
    # INV-JAIL-01: 503 workspace_root_unconfigured ALWAYS precedes 403 binding/escape checks.
    if isinstance(exc, WorkspaceRootUnconfiguredError):
        return HTTPException(
            status_code=503,
            detail={
                "error": "workspace_root_unconfigured",
                "message": str(exc) or "PB_PROJECT_WORKSPACE_ROOT is not configured on this server.",
            },
        )
    if isinstance(exc, ProjectWorkspaceNotBoundError):
        return HTTPException(
            status_code=403,
            detail={
                "error": "project_workspace_not_bound",
                "message": str(exc) or "Project workspace is not bound.",
            },
        )
    if isinstance(exc, WorkspacePathError):
        status = (
            403
            if exc.code in ("symlink_escape_blocked", "path_outside_root", "project_workspace_not_bound")
            or (exc.code == "unknown_root" and not is_admin)
            else 400
        )
        return HTTPException(
            status_code=status,
            detail={"error": exc.code, "message": str(exc)},
        )
    if isinstance(exc, DocBuildLockConflictError):
        return HTTPException(
            status_code=409,
            detail={
                "error": "build_lock_conflict",
                "active_job_id": exc.active_job_id,
                "message": str(exc),
            },
        )
    if isinstance(exc, DocBuildJobAlreadyTerminalError):
        return HTTPException(
            status_code=409,
            detail={"error": "build_job_already_terminal", "message": str(exc)},
        )
    if isinstance(exc, DocBuildJobForbiddenError):
        return HTTPException(
            status_code=403,
            detail={"error": "doc_build_job_forbidden", "message": str(exc)},
        )
    if isinstance(exc, DocBuildJobNotFoundError):
        return HTTPException(
            status_code=404,
            detail={"error": "doc_build_job_not_found", "message": str(exc)},
        )
    if isinstance(exc, DocBuildTargetNotFoundError):
        return HTTPException(
            status_code=404,
            detail={"error": "doc_build_target_not_found", "message": str(exc)},
        )
    return HTTPException(
        status_code=400,
        detail={"error": "invalid_request", "message": str(exc)},
    )


def _validate_folder_mode(raw_mode: Optional[str]) -> str:
    mode = str(raw_mode or "taxonomy").strip().lower()
    if mode not in _VALID_FOLDER_MODES:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_folder_mode",
                "message": f"Invalid folder_mode '{raw_mode}'. Expected 'taxonomy', 'preserve', or 'flat'.",
            },
        )
    return mode


def _validate_selected_groups(raw_groups: Optional[Sequence[str]]) -> List[str]:
    if not raw_groups:
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in raw_groups:
        gid = str(item or "").strip().lower()
        if not gid:
            continue
        if gid not in ALL_DOC_GROUP_IDS:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_doc_group",
                    "message": f"Unknown taxonomy group '{gid}'; expected one of {list(FIXED_ROOT_FOLDER_IDS)}.",
                },
            )
        if gid not in seen:
            seen.add(gid)
            out.append(gid)
    return out


def _canonical_root_id_for_db(project_id: str, resolved_root_id: str) -> str:
    rid = str(resolved_root_id or "").strip()
    if rid and rid != "project":
        return rid
    binding = tenant_manager.get_project_workspace_binding(project_id)
    if binding:
        bound_rid = str(binding.get("workspace_root_id") or "").strip()
        if bound_rid:
            return bound_rid
    return "primary"


# ---------------------------------------------------------------------------
# Saved Document Build Targets CRUD (INV-BLD-02)
# ---------------------------------------------------------------------------


@router.get("/targets")
async def list_doc_build_targets(
    request: Request,
    project_id: str = Query(...),
):
    """List saved document build targets for ``project_id`` (prefix-redacted for non-admin)."""
    base_proj = _parse_base_project(project_id)
    account = _require_target_reader(request, base_proj)
    caller_is_admin = is_admin_account(account)

    rows = await asyncio.to_thread(tenant_manager.list_doc_build_targets, base_proj)
    redacted = [
        redact_doc_target_for_caller(row, base_proj, is_admin=caller_is_admin)
        for row in rows
    ]
    return {"status": "ok", "project_id": base_proj, "targets": redacted}


@router.post("/targets")
async def create_or_upsert_doc_build_target(
    req: DocBuildTargetCreateRequest,
    request: Request,
):
    """Create or upsert a reusable document build target after jailed docs validation."""
    _check_read_only()
    base_proj = _parse_base_project(req.project_id)
    account = _require_doc_build_operator(request, base_proj)
    caller_is_admin = is_admin_account(account)

    disp_name = str(req.display_name or "").strip()
    if not disp_name:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request", "message": "display_name is required."},
        )

    eff_mode = _validate_folder_mode(req.folder_mode)
    eff_groups = _validate_selected_groups(req.selected_groups)
    eff_branch = str(req.branch or "main").strip() or "main"
    eff_root_id = (
        req.root_id
        if req.root_id is not None
        else (req.workspace_root_id if req.workspace_root_id is not None else "")
    ).strip()
    if not eff_root_id:
        eff_root_id = "primary" if caller_is_admin else "project"
    eff_rel_path = (
        req.rel_path
        if req.rel_path is not None
        else (req.workspace_rel_path if req.workspace_rel_path is not None else "")
    ).strip()

    try:
        eff_root, _target_dir, canon_root_rel = await asyncio.to_thread(
            resolve_project_safe_dir,
            base_proj,
            eff_root_id,
            eff_rel_path,
            is_admin=caller_is_admin,
            scope_kind="docs",
        )
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_doc_build_error(exc, is_admin=caller_is_admin)

    db_root_id = _canonical_root_id_for_db(base_proj, eff_root.root_id)
    db_rel_path = canon_root_rel or "."
    actor_username, _, _ = _actor_fields(account)

    is_existing = False
    if req.target_id and req.target_id.strip():
        existing = await asyncio.to_thread(
            tenant_manager.get_doc_build_target, req.target_id.strip(), base_proj
        )
        is_existing = existing is not None

    try:
        saved = await asyncio.to_thread(
            tenant_manager.upsert_doc_build_target,
            base_proj,
            disp_name,
            db_rel_path,
            target_id=(req.target_id.strip() if req.target_id and req.target_id.strip() else None),
            workspace_root_id=db_root_id,
            branch=eff_branch,
            folder_mode=eff_mode,
            selected_groups=eff_groups,
            created_by=actor_username,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request", "message": str(exc)},
        )

    out_target = redact_doc_target_for_caller(saved, base_proj, is_admin=caller_is_admin)
    return JSONResponse(
        status_code=200 if is_existing else 201,
        content={"status": "ok", "target": out_target, **out_target},
    )


@router.patch("/targets/{target_id}")
async def update_doc_build_target(
    target_id: str,
    req: DocBuildTargetUpdateRequest,
    request: Request,
):
    """Update an existing saved document build target (re-validating docs jail if path changes)."""
    _check_read_only()
    base_proj = _parse_base_project(req.project_id)
    account = _require_doc_build_operator(request, base_proj)
    caller_is_admin = is_admin_account(account)

    existing = await asyncio.to_thread(
        tenant_manager.get_doc_build_target, target_id, base_proj
    )
    if existing is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "doc_build_target_not_found",
                "message": f"Document build target '{target_id}' not found.",
            },
        )

    disp_name = (
        str(req.display_name).strip()
        if req.display_name is not None
        else str(existing.get("display_name") or "").strip()
    )
    if not disp_name:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request", "message": "display_name cannot be empty."},
        )

    eff_branch = (
        str(req.branch).strip() or "main"
        if req.branch is not None
        else str(existing.get("branch") or "main")
    )
    eff_mode = (
        _validate_folder_mode(req.folder_mode)
        if req.folder_mode is not None
        else str(existing.get("folder_mode") or "taxonomy")
    )
    eff_groups = (
        _validate_selected_groups(req.selected_groups)
        if req.selected_groups is not None
        else list(existing.get("selected_groups") or [])
    )

    path_changed = any(
        val is not None
        for val in (req.root_id, req.workspace_root_id, req.rel_path, req.workspace_rel_path)
    )
    if path_changed:
        eff_root_id = (
            req.root_id
            if req.root_id is not None
            else (req.workspace_root_id if req.workspace_root_id is not None else "")
        ).strip()
        if not eff_root_id:
            eff_root_id = (
                str(existing.get("workspace_root_id") or "primary")
                if caller_is_admin
                else "project"
            )
        eff_rel_path = (
            req.rel_path
            if req.rel_path is not None
            else (req.workspace_rel_path if req.workspace_rel_path is not None else "")
        ).strip()
        try:
            eff_root, _target_dir, canon_root_rel = await asyncio.to_thread(
                resolve_project_safe_dir,
                base_proj,
                eff_root_id,
                eff_rel_path,
                is_admin=caller_is_admin,
                scope_kind="docs",
            )
        except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
            raise _map_doc_build_error(exc, is_admin=caller_is_admin)
        db_root_id = _canonical_root_id_for_db(base_proj, eff_root.root_id)
        db_rel_path = canon_root_rel or "."
    else:
        db_root_id = str(existing.get("workspace_root_id") or "primary")
        db_rel_path = str(existing.get("workspace_rel_path") or ".")

    updated = await asyncio.to_thread(
        tenant_manager.upsert_doc_build_target,
        base_proj,
        disp_name,
        db_rel_path,
        target_id=target_id,
        workspace_root_id=db_root_id,
        branch=eff_branch,
        folder_mode=eff_mode,
        selected_groups=eff_groups,
        created_by=existing.get("created_by"),
    )
    out_target = redact_doc_target_for_caller(updated, base_proj, is_admin=caller_is_admin)
    return {"status": "ok", "target": out_target, **out_target}


@router.delete("/targets/{target_id}")
async def delete_doc_build_target(
    target_id: str,
    request: Request,
    project_id: str = Query(...),
):
    """Delete a saved document build target metadata row (never deletes disk files or docs)."""
    _check_read_only()
    base_proj = _parse_base_project(project_id)
    _require_doc_build_operator(request, base_proj)

    deleted = await asyncio.to_thread(
        tenant_manager.delete_doc_build_target, target_id, base_proj
    )
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "doc_build_target_not_found",
                "message": f"Document build target '{target_id}' not found.",
            },
        )
    return {"status": "deleted", "project_id": base_proj, "target_id": target_id}


# ---------------------------------------------------------------------------
# Project Folder Mode & Custom Alias Mapping Settings
# ---------------------------------------------------------------------------


def _extract_kb_layout_summary(
    project_id: str,
    binding: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Best-effort extraction of saved ``kb_layout_json`` summary from binding or ``master_projects``."""
    raw: Any = None
    if isinstance(binding.get("kb_layout"), dict) and binding["kb_layout"]:
        raw = binding["kb_layout"]
    elif binding.get("kb_layout_json"):
        raw = binding["kb_layout_json"]
    else:
        try:
            with tenant_manager._lock:
                tenant_manager._get_master_context()
                if tenant_manager._master_table_exists("master_projects"):
                    row = tenant_manager._master_fetchone(
                        "SELECT * FROM master_projects WHERE project_id = ?",
                        (project_id,),
                    )
                    if isinstance(row, dict) and row.get("kb_layout_json"):
                        raw = row.get("kb_layout_json")
        except Exception:
            raw = None

    if raw is None:
        return None
    parsed: Any = raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped or stripped == "{}":
            return None
        try:
            parsed = json.loads(stripped)
        except Exception:
            return None
    if not isinstance(parsed, dict) or not parsed:
        return None
    return parsed


@router.get("/folder-settings")
async def get_doc_folder_settings(
    request: Request,
    project_id: str = Query(...),
):
    """Return ``strict_fixed_doc_folders``, ``folder_mapping``, and taxonomy groups."""
    base_proj = _parse_base_project(project_id)
    _require_folder_settings_reader(request, base_proj)

    binding = await asyncio.to_thread(tenant_manager.get_project_workspace_binding, base_proj)
    if binding is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "project_not_found", "message": f"Project '{base_proj}' not found."},
        )

    taxonomy_payload = export_taxonomy_payload()
    resp: Dict[str, Any] = {
        "project_id": base_proj,
        "strict_fixed_doc_folders": bool(int(binding.get("strict_fixed_doc_folders", 1))),
        "folder_mapping": dict(binding.get("folder_mapping") or {}),
        "taxonomy_groups": taxonomy_payload["groups"],
    }
    kb_layout = await asyncio.to_thread(_extract_kb_layout_summary, base_proj, binding)
    if kb_layout is not None:
        resp["kb_layout"] = kb_layout
    return resp


@router.put("/folder-settings")
async def update_doc_folder_settings(
    req: DocFolderSettingsUpdateRequest,
    request: Request,
):
    """Update ``strict_fixed_doc_folders`` and/or custom ``folder_mapping`` on ``master_projects``."""
    _check_read_only()
    base_proj = _parse_base_project(req.project_id)
    _require_folder_settings_manager(request, base_proj)

    existing = await asyncio.to_thread(tenant_manager.get_project_workspace_binding, base_proj)
    if existing is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "project_not_found", "message": f"Project '{base_proj}' not found."},
        )

    fields_set = getattr(req, "model_fields_set", set())
    updates: Dict[str, Any] = {}
    if "strict_fixed_doc_folders" in fields_set and req.strict_fixed_doc_folders is not None:
        updates["strict_fixed_doc_folders"] = 1 if req.strict_fixed_doc_folders else 0
    if "folder_mapping" in fields_set:
        if req.folder_mapping is None:
            updates["folder_mapping_json"] = "{}"
        else:
            try:
                clean_fm = normalize_custom_folder_mapping(req.folder_mapping)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"error": "invalid_folder_mapping", "message": str(exc)},
                ) from exc
            updates["folder_mapping_json"] = json.dumps(
                clean_fm, ensure_ascii=False, separators=(",", ":")
            )

    updated = (
        await asyncio.to_thread(
            tenant_manager.update_project_workspace_binding, base_proj, **updates
        )
        if updates
        else existing
    )
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "project_not_found", "message": f"Project '{base_proj}' not found."},
        )

    taxonomy_payload = export_taxonomy_payload()
    resp: Dict[str, Any] = {
        "project_id": base_proj,
        "strict_fixed_doc_folders": bool(int(updated.get("strict_fixed_doc_folders", 1))),
        "folder_mapping": dict(updated.get("folder_mapping") or {}),
        "taxonomy_groups": taxonomy_payload["groups"],
    }
    kb_layout = await asyncio.to_thread(_extract_kb_layout_summary, base_proj, updated)
    if kb_layout is not None:
        resp["kb_layout"] = kb_layout
    return resp


# ---------------------------------------------------------------------------
# Dry-Run Preview Grouped by 11 Fixed Taxonomy Folders (INV-BLD-04)
# ---------------------------------------------------------------------------


async def _run_dry_run(req: DocBuildDryRunRequest, request: Request) -> Dict[str, Any]:
    base_proj = _parse_base_project(req.project_id)
    account = _require_doc_build_operator(request, base_proj)
    caller_is_admin = is_admin_account(account)

    eff_root_id = str(req.root_id or "").strip()
    if not eff_root_id and not (req.target_id and req.target_id.strip()):
        eff_root_id = "primary" if caller_is_admin else "project"

    scan_cap = get_max_scan_docs_cap()
    if req.max_files is not None and req.max_files > scan_cap:
        raise HTTPException(
            status_code=422,
            detail=f"max_files ({req.max_files}) exceeds PB_MAX_SCAN_DOCS_CAP ({scan_cap})",
        )
    eff_max_files = (
        req.max_files if req.max_files is not None else get_default_preview_max_files()
    )

    runner = get_doc_build_runner()
    try:
        return await asyncio.to_thread(
            runner.dry_run_doc_build,
            project_id=base_proj,
            root_id=eff_root_id,
            rel_path=req.rel_path,
            target_id=req.target_id,
            branch=req.branch,
            source_id=req.source_id,
            folder_mode=req.folder_mode,
            target_folder_path=req.target_folder_path,
            default_doc_role=req.default_doc_role,
            selected_groups=req.selected_groups,
            selected_files=req.selected_files,
            recursive=req.recursive,
            max_files=eff_max_files,
            is_admin=caller_is_admin,
        )
    except (
        WorkspaceRootUnconfiguredError,
        WorkspacePathError,
        DocBuildTargetNotFoundError,
        ValueError,
    ) as exc:
        raise _map_doc_build_error(exc, is_admin=caller_is_admin)


@router.post("/dry-run")
async def dry_run_doc_build(req: DocBuildDryRunRequest, request: Request):
    """Fail-closed dry-run preview grouped strictly by the 11 canonical taxonomy folders."""
    return await _run_dry_run(req, request)


@router.post("/preview")
async def preview_doc_build(req: DocBuildDryRunRequest, request: Request):
    """Alias of ``POST /sources/doc-build/dry-run`` matching spec §5.3."""
    return await _run_dry_run(req, request)


# ---------------------------------------------------------------------------
# Async 5-Phase Jobs & Live SSE Streaming (INV-BLD-03)
# ---------------------------------------------------------------------------


@router.get("/jobs")
async def list_doc_build_jobs(
    request: Request,
    project_id: str = Query(...),
    source_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
):
    """List recent document build jobs for ``project_id`` (blocks kb_reader/doc_reader)."""
    base_proj = _parse_base_project(project_id)
    account = _require_doc_build_job_viewer(request, base_proj)
    caller_is_admin = is_admin_account(account)

    runner = get_doc_build_runner()
    jobs = await asyncio.to_thread(
        runner.list_jobs,
        base_proj,
        limit=limit,
        source_id=source_id,
        status=status,
        is_admin=caller_is_admin,
    )
    return {"status": "ok", "project_id": base_proj, "jobs": jobs}


@router.post("/jobs", status_code=202)
async def create_doc_build_job(req: DocBuildJobCreateRequest, request: Request):
    """Submit an async 5-phase Live SSE document build job."""
    _check_read_only()
    base_proj = _parse_base_project(req.project_id)
    account = _require_doc_build_operator(request, base_proj)
    caller_is_admin = is_admin_account(account)
    actor_username, actor_role, actor_persona = _actor_fields(account)

    # Prevent non-approvers from bypassing document approval governance via initial_status='active'.
    req_init_status = str(req.initial_status or "").strip().lower()
    if req_init_status == "active" and not caller_is_admin:
        eff_role, eff_caps, _ = _effective_role_and_caps(account)
        if eff_role != "admin" and "doc:approve" not in eff_caps:
            from ...graphify_engine.doc_governance import get_governance_policy

            gov_policy = await asyncio.to_thread(get_governance_policy, base_proj)
            if gov_policy.get("require_doc_approval"):
                detail = {
                    "error": "doc_approve_required",
                    "message": (
                        "Permission denied: Missing required capability 'doc:approve' "
                        "to submit initial_status='active' on a governed project."
                    ),
                }
                _record_capability_denial(
                    account,
                    request,
                    project_id=base_proj,
                    source_id=None,
                    reason="doc_approve_required",
                    detail=detail["message"],
                )
                raise HTTPException(status_code=403, detail=detail)

    eff_root_id = str(req.root_id or "").strip()
    if not eff_root_id and not (req.target_id and req.target_id.strip()):
        eff_root_id = "primary" if caller_is_admin else "project"

    runner = get_doc_build_runner()
    try:
        job = await runner.submit_job(
            project_id=base_proj,
            root_id=eff_root_id,
            rel_path=req.rel_path,
            target_id=req.target_id,
            target_display_name=req.target_display_name,
            source_id=req.source_id,
            branch=req.branch,
            folder_mode=req.folder_mode,
            target_folder_path=req.target_folder_path,
            default_doc_role=req.default_doc_role,
            selected_groups=req.selected_groups,
            selected_files=req.selected_files,
            items=req.items,
            initial_status=req.initial_status,
            recursive=req.recursive,
            save_target=req.save_target,
            is_admin=caller_is_admin,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
        )
        return JSONResponse(status_code=202, content=job)
    except (
        WorkspaceRootUnconfiguredError,
        WorkspacePathError,
        DocBuildLockConflictError,
        DocBuildTargetNotFoundError,
        ValueError,
    ) as exc:
        raise _map_doc_build_error(exc, is_admin=caller_is_admin)


@router.get("/jobs/{job_id}")
async def get_doc_build_job(job_id: str, request: Request):
    """Fetch full status metadata for a document build job (prefix-redacted for non-admin)."""
    account = _authenticate_header_or_cookie(request)
    if _is_client_portal_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access document build jobs.",
        )

    runner = get_doc_build_runner()
    job = await asyncio.to_thread(runner.get_job, job_id, is_admin=True)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "doc_build_job_not_found", "message": f"Document build job not found: {job_id}"},
        )

    viewer = _require_doc_build_job_viewer(request, job["project_id"])
    return redact_doc_job_for_caller(
        job,
        job["project_id"],
        is_admin=is_admin_account(viewer),
    )


@router.post("/jobs/{job_id}/cancel")
async def cancel_doc_build_job(
    job_id: str,
    request: Request,
    req: Optional[CancelDocBuildJobRequest] = None,
):
    """Cooperatively cancel a queued or running document build job (409 if terminal)."""
    account = _authenticate_header_or_cookie(request)
    if _is_client_portal_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot cancel document build jobs.",
        )

    runner = get_doc_build_runner()
    job = await asyncio.to_thread(runner.get_job, job_id, is_admin=True)
    if job is None:
        eff_role, eff_caps, _ = _effective_role_and_caps(account)
        if eff_role != "admin" and not ({"docs:import_server", "doc:write"} <= eff_caps):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Missing required capability (docs:import_server, doc:write).",
            )
        raise HTTPException(
            status_code=404,
            detail={"error": "doc_build_job_not_found", "message": f"Document build job not found: {job_id}"},
        )

    operator = _require_doc_build_operator(request, job["project_id"])
    _check_read_only()
    actor_username, _, _ = _actor_fields(operator)
    reason = req.reason if req is not None else ""
    try:
        return await runner.cancel_job(
            job_id,
            project_id=job["project_id"],
            actor_username=actor_username,
            reason=reason,
        )
    except (
        DocBuildJobNotFoundError,
        DocBuildJobForbiddenError,
        DocBuildJobAlreadyTerminalError,
    ) as exc:
        raise _map_doc_build_error(exc, is_admin=is_admin_account(operator))


@router.get("/jobs/{job_id}/stream")
async def stream_doc_build_job(job_id: str, request: Request):
    """Stream live 5-phase document build events via SSE (header/cookie auth only; no ?token=)."""
    _reject_query_token_params(request)
    account = _authenticate_header_or_cookie(request)
    if _is_client_portal_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access document build streams.",
        )

    runner = get_doc_build_runner()
    job = await asyncio.to_thread(runner.get_job, job_id, is_admin=True)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "doc_build_job_not_found", "message": f"Document build job not found: {job_id}"},
        )

    _require_doc_build_job_viewer(request, job["project_id"])

    raw_last_id = (request.headers.get("Last-Event-ID") or "").strip()
    last_seq = 0
    if raw_last_id:
        try:
            last_seq = max(0, int(raw_last_id))
        except ValueError:
            last_seq = 0

    return StreamingResponse(
        runner.stream_job_events(job_id, last_event_id=last_seq),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
