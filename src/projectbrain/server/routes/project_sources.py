# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""REST routes for multi-source project registry, source upgrades, cross-source relations, and shared doc bindings."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ...core.config import env
from ...core.tenant_manager import (
    _effective_root_branch,
    parse_tenant_from_user_id,
    tenant_manager,
)
from ...graphify_engine.workspace_guard import (
    ProjectWorkspaceNotBoundError,
    WorkspacePathError,
    WorkspaceRootUnconfiguredError,
    _validate_and_split_rel_segments,
    resolve_project_safe_dir,
)
from . import auth

router = APIRouter(tags=["project-sources"])

_VALID_DEFAULT_MODES = frozenset({"full", "delta", "git_dirty"})


def _check_read_only() -> None:
    if (
        getattr(env, "read_only", False)
        or os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes")
        or os.getenv("OM_READ_ONLY", "false").lower() in ("true", "1", "yes")
    ):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _normalize_project_id(raw_project_id: Optional[str]) -> str:
    cleaned = (raw_project_id or "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="project_id is required")
    proj, _ = parse_tenant_from_user_id(cleaned, default_branch=_effective_root_branch())
    return proj


class RegisterSourceRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    display_name: Optional[str] = None
    source_type: str = "service"
    tech_stack: Optional[Any] = None
    repo_url: Optional[str] = None
    workspace_subpath: Optional[str] = None
    workspace_root_id: Optional[str] = None
    workspace_rel_path: Optional[str] = None
    default_mode: Optional[str] = None
    auto_split_docs: Optional[bool] = None
    auto_link_sources: Optional[bool] = None
    root_branch: str = "main"
    current_version: str = "1.0.0"
    inherit_shared_docs: bool = True
    metadata: Optional[Dict[str, Any]] = None


class UpdateSourceRequest(BaseModel):
    project_id: Optional[str] = None
    display_name: Optional[str] = None
    source_type: Optional[str] = None
    tech_stack: Optional[Any] = None
    repo_url: Optional[str] = None
    workspace_subpath: Optional[str] = None
    workspace_root_id: Optional[str] = None
    workspace_rel_path: Optional[str] = None
    default_mode: Optional[str] = None
    auto_split_docs: Optional[bool] = None
    auto_link_sources: Optional[bool] = None
    last_job_id: Optional[str] = None
    last_built_at: Optional[int] = None
    root_branch: Optional[str] = None
    current_version: Optional[str] = None
    inherit_shared_docs: Optional[bool] = None
    status: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class UpgradeSourceRequest(BaseModel):
    project_id: Optional[str] = None
    branch_name: str = "main"
    to_version: str = Field(..., min_length=1)
    upgrade_mode: str = "delta"
    commit_sha: Optional[str] = None
    actor: str = "system"
    from_version: Optional[str] = None
    nodes_delta: int = 0
    edges_delta: int = 0
    docs_updated: int = 0
    affected_relations: int = 0
    drifted_relations: int = 0


class CreateRelationRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    src_source_id: str = Field(..., min_length=1)
    dst_source_id: str = Field(..., min_length=1)
    relation_type: str = Field(..., min_length=1)
    src_branch: str = "main"
    dst_branch: str = "main"
    src_node_id: str = ""
    dst_node_id: str = ""
    src_file_path: Optional[str] = None
    dst_doc_key: Optional[str] = None
    contract_key: str = ""
    contract_metadata: Optional[Dict[str, Any]] = None
    is_bidirectional: bool = False
    pin: bool = True
    created_by: str = "user"


class UpdateRelationRequest(BaseModel):
    project_id: Optional[str] = None
    status: Optional[str] = None
    contract_metadata: Optional[Dict[str, Any]] = None
    pin: Optional[bool] = None


class BindSharedDocRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    doc_key: str = Field(..., min_length=1)
    target_source_id: str = "*"
    pinned_version: Optional[str] = None
    binding_role: str = "reference"
    priority: float = 1.0


class AutoLinkRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    source_id: Optional[str] = None
    branch: str = "main"
    workspace_map: Optional[Dict[str, str]] = None


class HubDiscoverRequest(BaseModel):
    workspace_root: str = "."
    project_id: Optional[str] = None


class HubBootstrapRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    workspace_root: str = "."
    sources: Optional[List[Dict[str, Any]]] = None
    shared_docs: Optional[List[Dict[str, Any]]] = None
    relations: Optional[List[Dict[str, Any]]] = None
    auto_discover: bool = True
    sync_graphs: bool = True
    auto_link: bool = True
    upgrade_mode: str = "delta"
    root_branch: str = "main"
    author: str = "agent"
    description: Optional[str] = None


def _validate_hub_workspace_root(workspace_root: str) -> str:
    """Validate hub workspace_root against path traversal and sensitive host paths."""
    from ...graphify_engine.hub_bootstrap import _validate_safe_workspace_dir

    p_str = str(workspace_root or "").strip()
    if not p_str:
        raise HTTPException(status_code=400, detail="workspace_root is required")
    try:
        cwd = Path.cwd().resolve()
        raw_p = Path(p_str)
        if not raw_p.is_absolute():
            # Ensure relative path stays inside cwd before resolving
            if ".." in raw_p.parts or ".." in p_str.replace("\\", "/").split("/"):
                raise ValueError(f"Path traversal ('..') is not allowed in workspace_root: {workspace_root}")
            cand = (cwd / raw_p).resolve()
            if not cand.is_relative_to(cwd):
                raise ValueError(f"workspace_root '{workspace_root}' escapes cwd")
            resolved = _validate_safe_workspace_dir(str(cand))
        else:
            resolved = _validate_safe_workspace_dir(p_str)
        return str(resolved)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _validate_workspace_map(
    project_id: str,
    workspace_map: Optional[Dict[str, str]],
) -> Optional[Dict[str, str]]:
    """Validate that every path in workspace_map resolves inside cwd or a registered source workspace."""
    if workspace_map is None:
        return None

    cwd = Path.cwd().resolve()
    allowed_roots: List[Path] = [cwd]

    try:
        for src in tenant_manager.list_project_sources(project_id):
            for raw_sub in (
                src.get("workspace_subpath"),
                (src.get("metadata") or {}).get("workspace_path"),
            ):
                if not raw_sub:
                    continue
                sub_p = Path(str(raw_sub).strip())
                resolved_sub = sub_p.resolve() if sub_p.is_absolute() else (cwd / sub_p).resolve()
                allowed_roots.append(resolved_sub)
    except Exception:
        pass

    validated: Dict[str, str] = {}
    for raw_sid, raw_path in workspace_map.items():
        sid = str(raw_sid or "").strip()
        if not sid:
            raise HTTPException(status_code=400, detail="workspace_map keys must be non-empty source_ids")
        p_str = str(raw_path or "").strip()
        if not p_str or "\x00" in p_str:
            raise HTTPException(status_code=400, detail=f"Invalid path for source '{sid}' in workspace_map")
        try:
            p_obj = Path(p_str)
            resolved = p_obj.resolve() if p_obj.is_absolute() else (cwd / p_obj).resolve()
            if not any(resolved.is_relative_to(root) for root in allowed_roots):
                raise ValueError("outside allowed workspace roots")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or out-of-workspace workspace_map path for '{sid}': path traversal detected",
            )
        validated[sid] = str(resolved)
    return validated


def _map_workspace_error(exc: Exception) -> HTTPException:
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
            else 400
        )
        return HTTPException(
            status_code=status,
            detail={"error": exc.code, "message": str(exc)},
        )
    return HTTPException(status_code=400, detail=str(exc))


def _validate_default_mode(raw_mode: Optional[str]) -> Optional[str]:
    if raw_mode is None:
        return None
    cleaned = str(raw_mode).strip().lower()
    if not cleaned:
        return None
    if cleaned not in _VALID_DEFAULT_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid default_mode '{raw_mode}'. Allowed values: full, delta, git_dirty.",
        )
    return cleaned


def _strip_prefix_for_non_admin(raw_rel: Optional[str], prefixes: List[str]) -> Optional[str]:
    if raw_rel is None:
        return None
    cleaned = str(raw_rel).strip().replace("\\", "/")
    if not cleaned:
        return None
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        return None
    norm = cleaned.strip("/")
    for pref in prefixes:
        if not pref:
            continue
        if norm == pref:
            return ""
        if norm.startswith(pref + "/"):
            return norm[len(pref) + 1 :]
    return None


def redact_source_for_caller(
    source: Dict[str, Any],
    project_id: str,
    *,
    is_admin: Optional[bool],
    binding: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Strip bound project/parent workspace prefixes for non-admin callers (INV-JAIL-05)."""
    if is_admin is not False:
        return source

    out = dict(source)
    eff_binding = (
        binding
        if binding is not None
        else tenant_manager.get_project_workspace_binding(project_id)
    )
    prefixes: List[str] = []
    if eff_binding:
        for key in ("source_rel_path", "docs_rel_path", "workspace_rel_path", "parent_program"):
            val = str(eff_binding.get(key) or "").strip().replace("\\", "/").strip("/")
            if val and val not in prefixes:
                prefixes.append(val)
    prefixes.sort(key=len, reverse=True)

    is_bound = bool(eff_binding and eff_binding.get("workspace_bound"))
    out["workspace_root_id"] = "project" if is_bound else None
    out["workspace_rel_path"] = (
        _strip_prefix_for_non_admin(out.get("workspace_rel_path"), prefixes)
        if is_bound
        else None
    )

    raw_sub = out.get("workspace_subpath")
    if isinstance(raw_sub, str) and raw_sub.strip():
        sub_clean = raw_sub.strip().replace("\\", "/")
        if sub_clean.startswith("/") or (len(sub_clean) >= 2 and sub_clean[1] == ":"):
            out["workspace_subpath"] = None
        else:
            stripped_sub = _strip_prefix_for_non_admin(sub_clean, prefixes)
            if stripped_sub is not None:
                out["workspace_subpath"] = stripped_sub

    if isinstance(out.get("metadata"), dict) and "workspace_path" in out["metadata"]:
        meta_copy = dict(out["metadata"])
        meta_copy.pop("workspace_path", None)
        out["metadata"] = meta_copy

    return out


def _resolve_source_binding_for_write(
    base_proj: str,
    *,
    workspace_root_id: Optional[str],
    workspace_rel_path: Optional[str],
    account: Optional[Dict[str, Any]],
) -> tuple[Optional[str], Optional[str]]:
    """Validate and canonicalize source build-binding path for POST/PATCH /master/sources."""
    if workspace_rel_path is None:
        return workspace_root_id, None

    cleaned_rel = str(workspace_rel_path).strip()
    if not cleaned_rel:
        return workspace_root_id, None

    is_admin_caller = account is None or auth.is_admin_account(account)
    try:
        if not is_admin_caller:
            _root, _resolved_dir, canon_root_rel = resolve_project_safe_dir(
                base_proj,
                workspace_root_id or "project",
                cleaned_rel,
                is_admin=False,
                scope_kind="source",
            )
            binding = tenant_manager.get_project_workspace_binding(base_proj) or {}
            canon_root_id = str(binding.get("workspace_root_id") or "primary").strip() or "primary"
            return canon_root_id, canon_root_rel

        segs, _ = _validate_and_split_rel_segments(
            cleaned_rel,
            allow_empty=False,
            escape_code="path_outside_root",
            allow_leading_slash=False,
        )
        return workspace_root_id, "/".join(segs)
    except (
        WorkspaceRootUnconfiguredError,
        ProjectWorkspaceNotBoundError,
        WorkspacePathError,
    ) as exc:
        raise _map_workspace_error(exc) from exc


def _enforce_source_read_access(
    request: Optional[Request],
    project_id: str,
) -> Optional[Dict[str, Any]]:
    """Allow kb_reader/member/lead/admin on source/relation reads; deny doc_reader & unauthorized projects."""
    from ...gateway.project_memberships import resolve_membership_role

    account = auth._require_capability(
        request,
        min_role="reader",
        project_id=project_id,
    )
    if account is None or auth.is_admin_account(account):
        return account
    mem_role = str(
        account.get("project_membership_role")
        or resolve_membership_role(account, project_id)
        or ""
    ).strip().lower()
    if mem_role == "doc_reader":
        detail = (
            "Permission denied: Project membership 'doc_reader' cannot access "
            "source or relation metadata."
        )
        auth._record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="doc_reader_restricted",
            detail=detail,
        )
        raise HTTPException(
            status_code=403,
            detail={"error": "doc_reader_restricted", "message": detail},
        )
    return account


def _authorize_and_resolve_hub_root(
    request: Optional[Request],
    workspace_root: str,
    project_id: Optional[str],
) -> str:
    """Enforce graph:build RBAC and jailed workspace resolution for /master/hub/* routes."""
    token = auth.extract_bearer_token(request) if request is not None else None
    raw_account = auth.get_authenticated_account(request) if request is not None else None
    auth_active = (raw_account is not None) or bool(token) or auth._is_rest_auth_required()
    if not auth_active:
        return _validate_hub_workspace_root(workspace_root)

    account = auth._require_capability(
        request,
        min_role="collaborator",
        capability="graph:build",
        project_id=project_id,
    )
    if auth.is_admin_account(account):
        return _validate_hub_workspace_root(workspace_root)

    if not project_id:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "project_id_required",
                "message": "project_id is required for non-admin hub operations.",
            },
        )
    raw_ws = str(workspace_root or "").strip()
    if raw_ws.startswith("/") or (len(raw_ws) >= 2 and raw_ws[1] == ":"):
        raise HTTPException(
            status_code=403,
            detail={
                "error": "path_outside_root",
                "message": "Absolute host paths are forbidden for non-admin callers.",
            },
        )
    rel_arg = "" if raw_ws in ("", ".") else raw_ws
    try:
        _root, resolved_dir, _canon = resolve_project_safe_dir(
            project_id,
            "project",
            rel_arg,
            is_admin=False,
            scope_kind="source",
        )
        return str(resolved_dir)
    except (
        WorkspaceRootUnconfiguredError,
        ProjectWorkspaceNotBoundError,
        WorkspacePathError,
    ) as exc:
        raise _map_workspace_error(exc) from exc


def _resolve_relation_guard_project(
    relation_id: str,
    eff_proj: Optional[str],
    request: Optional[Request],
) -> Optional[str]:
    """Resolve owning project_id for a relation before mutation to prevent cross-project IDOR."""
    actual_proj: Optional[str] = None
    try:
        actual_proj = tenant_manager._resolve_project_for_relation(relation_id, None)
    except Exception:
        actual_proj = None

    target_proj = actual_proj or eff_proj
    if target_proj is not None:
        auth._require_capability(
            request,
            min_role="collaborator",
            project_id=target_proj,
        )
        if eff_proj is not None and actual_proj is not None and eff_proj != actual_proj:
            auth._require_capability(
                request,
                min_role="collaborator",
                project_id=eff_proj,
            )
            raise HTTPException(
                status_code=404,
                detail=f"Relation '{relation_id}' not found",
            )
        return target_proj

    auth._require_capability(
        request,
        min_role="collaborator",
        project_id=None,
    )
    return None


@router.get("/master/sources")
async def list_project_sources(
    project_id: str = Query(..., min_length=1),
    request: Request = None,
):
    base_proj = _normalize_project_id(project_id)
    account = _enforce_source_read_access(request, base_proj)
    caller_is_admin: Optional[bool] = (
        auth.is_admin_account(account) if account is not None else None
    )
    try:
        sources = tenant_manager.list_project_sources(base_proj)
        if caller_is_admin is False:
            binding = tenant_manager.get_project_workspace_binding(base_proj)
            sources = [
                redact_source_for_caller(s, base_proj, is_admin=False, binding=binding)
                for s in sources
            ]
        return {
            "status": "ok",
            "project_id": base_proj,
            "sources": sources,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/master/sources/{source_id}")
async def get_project_source(
    source_id: str,
    project_id: str = Query(..., min_length=1),
    request: Request = None,
):
    base_proj = _normalize_project_id(project_id)
    account = _enforce_source_read_access(request, base_proj)
    caller_is_admin: Optional[bool] = (
        auth.is_admin_account(account) if account is not None else None
    )
    try:
        source = tenant_manager.get_project_source(base_proj, source_id)
        if source is None:
            raise HTTPException(
                status_code=404,
                detail=f"Source '{source_id}' not found in project '{base_proj}'",
            )
        if caller_is_admin is False:
            source = redact_source_for_caller(source, base_proj, is_admin=False)
        return {
            "status": "ok",
            "project_id": base_proj,
            "source": source,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/master/sources")
async def register_project_source(req: RegisterSourceRequest, request: Request = None):
    _check_read_only()
    base_proj = _normalize_project_id(req.project_id)
    account = auth.get_authenticated_account(request) if request is not None else None
    caller_is_admin: Optional[bool] = (
        auth.is_admin_account(account) if account is not None else None
    )
    if account is not None and caller_is_admin is False:
        auth._require_capability(
            request,
            min_role="collaborator",
            project_id=base_proj,
        )

    eff_mode = _validate_default_mode(req.default_mode)
    eff_ws_root, eff_ws_rel = _resolve_source_binding_for_write(
        base_proj,
        workspace_root_id=req.workspace_root_id,
        workspace_rel_path=req.workspace_rel_path,
        account=account,
    )

    try:
        source = tenant_manager.register_project_source(
            project_id=base_proj,
            source_id=req.source_id,
            display_name=req.display_name,
            source_type=req.source_type,
            tech_stack=req.tech_stack,
            repo_url=req.repo_url,
            workspace_subpath=req.workspace_subpath,
            workspace_root_id=eff_ws_root,
            workspace_rel_path=eff_ws_rel,
            default_mode=eff_mode,
            auto_split_docs=req.auto_split_docs,
            auto_link_sources=req.auto_link_sources,
            root_branch=req.root_branch,
            current_version=req.current_version,
            inherit_shared_docs=req.inherit_shared_docs,
            metadata=req.metadata,
        )
        if caller_is_admin is False:
            source = redact_source_for_caller(source, base_proj, is_admin=False)
        return {
            "status": "ok",
            "source": source,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



@router.patch("/master/sources/{source_id}")
async def update_project_source(
    source_id: str,
    req: UpdateSourceRequest,
    project_id: Optional[str] = Query(default=None),
    request: Request = None,
):
    _check_read_only()
    base_proj = _normalize_project_id(project_id or req.project_id)
    account = auth.get_authenticated_account(request) if request is not None else None
    caller_is_admin: Optional[bool] = (
        auth.is_admin_account(account) if account is not None else None
    )
    if account is not None and caller_is_admin is False:
        auth._require_capability(
            request,
            min_role="collaborator",
            project_id=base_proj,
        )

    updates = req.model_dump(exclude_unset=True, exclude={"project_id"})
    if "default_mode" in updates:
        validated_mode = _validate_default_mode(updates["default_mode"])
        if validated_mode is None:
            updates.pop("default_mode", None)
        else:
            updates["default_mode"] = validated_mode

    if "workspace_rel_path" in updates:
        eff_ws_root, eff_ws_rel = _resolve_source_binding_for_write(
            base_proj,
            workspace_root_id=updates.get("workspace_root_id"),
            workspace_rel_path=updates.get("workspace_rel_path"),
            account=account,
        )
        updates["workspace_rel_path"] = eff_ws_rel
        if eff_ws_root is not None:
            updates["workspace_root_id"] = eff_ws_root

    try:
        updated = tenant_manager.update_project_source(base_proj, source_id, **updates)
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail=f"Source '{source_id}' not found in project '{base_proj}'",
            )
        if caller_is_admin is False:
            updated = redact_source_for_caller(updated, base_proj, is_admin=False)
        return {
            "status": "ok",
            "source": updated,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



@router.delete("/master/sources/{source_id}")
async def delete_project_source(
    source_id: str,
    project_id: str = Query(..., min_length=1),
    request: Request = None,
):
    _check_read_only()
    base_proj = _normalize_project_id(project_id)
    auth._require_capability(
        request,
        min_role="collaborator",
        project_id=base_proj,
    )
    try:
        res = tenant_manager.drop_project_source(base_proj, source_id)
        return {
            **res,
            "status": "ok",
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



@router.post("/master/sources/{source_id}/upgrade")
async def upgrade_project_source(
    source_id: str,
    req: UpgradeSourceRequest,
    project_id: Optional[str] = Query(default=None),
    request: Request = None,
):
    _check_read_only()
    base_proj = _normalize_project_id(project_id or req.project_id)
    auth._require_capability(
        request,
        min_role="collaborator",
        project_id=base_proj,
    )
    try:
        upgrade = tenant_manager.record_source_upgrade(
            project_id=base_proj,
            source_id=source_id,
            branch_name=req.branch_name,
            to_version=req.to_version,
            from_version=req.from_version,
            upgrade_mode=req.upgrade_mode,
            nodes_delta=req.nodes_delta,
            edges_delta=req.edges_delta,
            docs_updated=req.docs_updated,
            affected_relations=req.affected_relations,
            drifted_relations=req.drifted_relations,
            commit_sha=req.commit_sha,
            actor=req.actor,
        )
        source = tenant_manager.get_project_source(base_proj, source_id)
        return {
            "status": "ok",
            "project_id": base_proj,
            "source_id": source_id,
            "upgrade": upgrade,
            "source": source,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



@router.get("/master/sources/{source_id}/upgrades")
async def list_project_source_upgrades(
    source_id: str,
    project_id: str = Query(..., min_length=1),
    limit: int = Query(default=50, ge=1, le=1000),
    request: Request = None,
):
    base_proj = _normalize_project_id(project_id)
    _enforce_source_read_access(request, base_proj)
    try:
        upgrades = tenant_manager.list_source_upgrades(
            base_proj,
            source_id=source_id,
            limit=limit,
        )
        return {
            "status": "ok",
            "project_id": base_proj,
            "source_id": source_id,
            "upgrades": upgrades,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/master/relations")
async def list_relations(
    project_id: str = Query(..., min_length=1),
    source_id: Optional[str] = Query(default=None),
    branch: Optional[str] = Query(default=None),
    relation_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    request: Request = None,
):
    base_proj = _normalize_project_id(project_id)
    _enforce_source_read_access(request, base_proj)
    try:
        relations = tenant_manager.list_cross_source_relations(
            base_proj,
            source_id=source_id,
            branch=branch,
            relation_type=relation_type,
            status=status,
        )
        return {
            "status": "ok",
            "project_id": base_proj,
            "relations": relations,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/master/relations")
async def create_relation(req: CreateRelationRequest, request: Request = None):
    _check_read_only()
    base_proj = _normalize_project_id(req.project_id)
    auth._require_capability(
        request,
        min_role="collaborator",
        project_id=base_proj,
    )
    try:
        relation = tenant_manager.upsert_cross_source_relation(
            project_id=base_proj,
            src_source_id=req.src_source_id,
            dst_source_id=req.dst_source_id,
            relation_type=req.relation_type,
            src_branch=req.src_branch,
            dst_branch=req.dst_branch,
            src_node_id=req.src_node_id,
            dst_node_id=req.dst_node_id,
            src_file_path=req.src_file_path,
            dst_doc_key=req.dst_doc_key,
            origin="manual",
            confidence="MANUAL",
            contract_key=req.contract_key,
            contract_metadata=req.contract_metadata,
            status="pinned" if req.pin else "active",
            is_bidirectional=req.is_bidirectional,
            created_by=req.created_by,
        )
        return {
            "status": "ok",
            "relation": relation,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



@router.post("/master/relations/auto-link")
async def auto_link_relations(req: AutoLinkRequest, request: Request = None):
    _check_read_only()
    base_proj = _normalize_project_id(req.project_id)
    auth._require_capability(
        request,
        min_role="collaborator",
        project_id=base_proj,
    )
    validated_map = _validate_workspace_map(base_proj, req.workspace_map)
    try:
        from ...graphify_engine.cross_source_linker import CrossSourceLinker

        linker = CrossSourceLinker()
        result = linker.auto_link_project(
            project_id=base_proj,
            source_id=req.source_id,
            branch=req.branch,
            workspace_map=validated_map,
        )
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



@router.patch("/master/relations/{relation_id}")
async def update_relation(
    relation_id: str,
    req: UpdateRelationRequest,
    project_id: Optional[str] = Query(default=None),
    request: Request = None,
):
    _check_read_only()
    raw_proj = project_id or req.project_id
    eff_proj = _normalize_project_id(raw_proj) if raw_proj and raw_proj.strip() else None
    guard_proj = _resolve_relation_guard_project(relation_id, eff_proj, request)
    if eff_proj is None and guard_proj is not None:
        eff_proj = guard_proj
    updates: Dict[str, Any] = {}
    if req.status is not None:
        updates["status"] = req.status
    elif req.pin is not None:
        updates["status"] = "pinned" if req.pin else "active"
    if req.contract_metadata is not None:
        updates["contract_metadata"] = req.contract_metadata
    try:
        updated = tenant_manager.update_cross_source_relation(
            relation_id,
            project_id=eff_proj,
            **updates,
        )
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail=f"Relation '{relation_id}' not found",
            )
        return {
            "status": "ok",
            "relation": updated,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



@router.delete("/master/relations/{relation_id}")
async def delete_relation(
    relation_id: str,
    project_id: Optional[str] = Query(default=None),
    request: Request = None,
):
    _check_read_only()
    eff_proj = (
        _normalize_project_id(project_id)
        if project_id is not None and project_id.strip()
        else None
    )
    guard_proj = _resolve_relation_guard_project(relation_id, eff_proj, request)
    if eff_proj is None and guard_proj is not None:
        eff_proj = guard_proj
    try:
        deleted = tenant_manager.delete_cross_source_relation(
            relation_id,
            project_id=eff_proj,
        )
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail=f"Relation '{relation_id}' not found",
            )
        return {
            "status": "ok",
            "deleted": True,
            "relation_id": relation_id,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



@router.get("/sources/shared-bindings")
async def list_shared_bindings(
    project_id: str = Query(..., min_length=1),
    target_source_id: Optional[str] = Query(default=None),
    include_wildcard: bool = Query(default=False),
):
    base_proj = _normalize_project_id(project_id)
    try:
        bindings = tenant_manager.list_shared_doc_bindings(
            base_proj,
            target_source_id=target_source_id,
            include_wildcard=include_wildcard,
        )
        return {
            "status": "ok",
            "project_id": base_proj,
            "bindings": bindings,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/sources/shared-bindings")
async def bind_shared_document(req: BindSharedDocRequest, request: Request = None):
    _check_read_only()
    base_proj = _normalize_project_id(req.project_id)
    auth._require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
    )
    try:
        binding = tenant_manager.bind_shared_doc(
            project_id=base_proj,
            doc_key=req.doc_key,
            target_source_id=req.target_source_id,
            pinned_version=req.pinned_version,
            binding_role=req.binding_role,
            priority=req.priority,
        )
        return {
            "status": "ok",
            "binding": binding,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/master/hub/discover")
async def discover_hub_sources(req: HubDiscoverRequest, request: Request = None):
    target_proj = _normalize_project_id(req.project_id) if (req.project_id and req.project_id.strip()) else None
    safe_root = _authorize_and_resolve_hub_root(request, req.workspace_root, target_proj)
    try:
        from ...graphify_engine.hub_bootstrap import discover_workspace_sources

        return discover_workspace_sources(safe_root)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/master/hub/bootstrap")
async def bootstrap_hub(req: HubBootstrapRequest, request: Request = None):
    _check_read_only()
    base_proj = _normalize_project_id(req.project_id)
    safe_root = _authorize_and_resolve_hub_root(request, req.workspace_root, base_proj)
    try:
        from ...graphify_engine.hub_bootstrap import bootstrap_project_hub

        return await bootstrap_project_hub(
            project_id=base_proj,
            workspace_root=safe_root,
            sources=req.sources,
            shared_docs=req.shared_docs,
            relations=req.relations,
            auto_discover=req.auto_discover,
            sync_graphs=req.sync_graphs,
            auto_link=req.auto_link,
            upgrade_mode=req.upgrade_mode,
            root_branch=req.root_branch,
            author=req.author,
            description=req.description,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

