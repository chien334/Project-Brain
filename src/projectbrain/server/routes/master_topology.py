# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ...core.config import env
from ...core.tenant_manager import (
    _effective_root_branch,
    parse_tenant_from_user_id,
    sanitize_branch_schema_for_project,
    tenant_manager,
)
from ...graphify_engine import doc_folders, doc_governance
from ...graphify_engine.doc_taxonomy import normalize_custom_folder_mapping
from ...graphify_engine.store import get_graph_store
from ...graphify_engine.workspace_guard import (
    ProjectWorkspaceNotBoundError,
    WorkspacePathError,
    WorkspaceRootUnconfiguredError,
    _validate_and_split_rel_segments,
    get_allowed_workspace_roots,
    resolve_safe_dir,
)
from . import auth

router = APIRouter(prefix="/master", tags=["master"])


def _check_read_only() -> None:
    if getattr(env, "read_only", False):
        raise HTTPException(
            status_code=403,
            detail="Server is running in read-only mode",
        )


def _normalize_backend_type(raw_backend: Any) -> str:
    val = str(raw_backend or "sqlite").strip().lower()
    if val.startswith("postgres"):
        return "postgres"
    return "sqlite"


def _normalize_project_id(raw_project_id: str) -> str:
    cleaned = (raw_project_id or "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="project_id is required")
    if ":" in cleaned:
        proj, _ = parse_tenant_from_user_id(cleaned, default_branch=_effective_root_branch())
        return proj
    return cleaned


class CreateMasterProjectRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    name: Optional[str] = None
    description: Optional[str] = None
    root_branch: str = "main"


class UpdateMasterProjectRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    parent_program: Optional[str] = None
    workspace_root_id: Optional[str] = None
    workspace_rel_path: Optional[str] = None
    source_rel_path: Optional[str] = None
    docs_rel_path: Optional[str] = None
    strict_fixed_doc_folders: Optional[bool] = None
    sync_uploads_to_disk: Optional[bool] = None
    folder_mapping: Optional[Dict[str, str]] = None


class ScaffoldWorkspaceRequest(BaseModel):
    workspace_root_id: Optional[str] = None
    workspace_rel_path: Optional[str] = None
    source_rel_path: Optional[str] = None
    docs_rel_path: Optional[str] = None
    branch: str = "main"
    source_id: Optional[str] = None
    groups: Optional[List[str]] = None
    sub_modules: Optional[List[str]] = None
    save_doc_target: bool = True
    doc_target_display_name: Optional[str] = None


class CreateMasterBranchRequest(BaseModel):
    branch_name: str = Field(..., min_length=1)
    base_branch: str = "main"
    author: str = "system"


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
            detail={
                "error": exc.code,
                "message": str(exc),
            },
        )
    if isinstance(exc, doc_folders.FolderValidationError):
        return HTTPException(
            status_code=400,
            detail={"error": exc.code, "message": str(exc)},
        )
    return HTTPException(status_code=400, detail={"error": "invalid_request", "message": str(exc)})


def _require_admin_actor(request: Optional[Request]) -> Optional[Dict[str, Any]]:
    """Enforce Admin-only access (403 non-admin, 401 unauth when auth required or invalid token)."""
    auth.ensure_auth_schema()
    token = auth.extract_bearer_token(request)
    account = auth.get_authenticated_account(request)
    if token and account is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    if auth._is_rest_auth_required():
        if not account:
            raise HTTPException(
                status_code=401,
                detail="Authentication required: Valid admin token required.",
            )
        if not auth.is_admin_account(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Admin role required.",
            )
    elif account is not None and not auth.is_admin_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Admin role required.",
        )
    return account


def _strip_workspace_prefix(raw_rel: Optional[str], prefixes: List[str]) -> Optional[str]:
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


def _redact_topology_source(source: Dict[str, Any], binding_info: Dict[str, Any]) -> Dict[str, Any]:
    """Redact parent/host prefixes from source descriptors for non-admin callers (INV-JAIL-05)."""
    out = dict(source)
    prefixes: List[str] = []
    for key in ("source_rel_path", "docs_rel_path", "workspace_rel_path", "parent_program"):
        val = str(binding_info.get(key) or "").strip().replace("\\", "/").strip("/")
        if val and val not in prefixes:
            prefixes.append(val)
    prefixes.sort(key=len, reverse=True)

    is_bound = bool(binding_info.get("workspace_bound"))
    out["workspace_root_id"] = "project" if is_bound else None
    out["workspace_rel_path"] = (
        _strip_workspace_prefix(out.get("workspace_rel_path"), prefixes) if is_bound else None
    )
    raw_sub = out.get("workspace_subpath")
    if isinstance(raw_sub, str) and raw_sub.strip():
        sub_clean = raw_sub.strip().replace("\\", "/")
        if sub_clean.startswith("/") or (len(sub_clean) >= 2 and sub_clean[1] == ":"):
            out["workspace_subpath"] = None
        else:
            stripped_sub = _strip_workspace_prefix(sub_clean, prefixes)
            if stripped_sub is not None:
                out["workspace_subpath"] = stripped_sub
    if isinstance(out.get("metadata"), dict) and "workspace_path" in out["metadata"]:
        meta_copy = dict(out["metadata"])
        meta_copy.pop("workspace_path", None)
        out["metadata"] = meta_copy
    return out


def _format_binding_payload(
    binding: Dict[str, Any],
    *,
    is_admin: Optional[bool],
    include_full_keys: bool = True,
) -> Dict[str, Any]:
    """Format workspace binding payload, redacting parent/host prefixes for non-admins (INV-JAIL-05)."""
    ws_rel = binding.get("workspace_rel_path")
    ws_rel_clean = str(ws_rel).strip() if ws_rel is not None and str(ws_rel).strip() else None
    src_rel = binding.get("source_rel_path")
    src_rel_clean = str(src_rel).strip() if src_rel is not None and str(src_rel).strip() else None
    docs_rel = binding.get("docs_rel_path")
    docs_rel_clean = str(docs_rel).strip() if docs_rel is not None and str(docs_rel).strip() else None
    parent_prog = binding.get("parent_program")
    parent_prog_clean = (
        str(parent_prog).strip() if parent_prog is not None and str(parent_prog).strip() else None
    )
    root_id = str(binding.get("workspace_root_id") or "primary").strip() or "primary"
    strict_val = 1 if binding.get("strict_fixed_doc_folders") is None else (
        1 if int(binding.get("strict_fixed_doc_folders")) else 0
    )
    sync_val = 1 if binding.get("sync_uploads_to_disk") is None else (
        1 if int(binding.get("sync_uploads_to_disk")) else 0
    )
    fm_raw = binding.get("folder_mapping")
    fm_dict: Dict[str, str] = {}
    if isinstance(fm_raw, dict):
        try:
            fm_dict = normalize_custom_folder_mapping(fm_raw)
        except ValueError:
            fm_dict = {}
    elif binding.get("folder_mapping_json"):
        try:
            fm_dict = normalize_custom_folder_mapping(binding.get("folder_mapping_json"))
        except ValueError:
            fm_dict = {}
    ws_bound = bool(ws_rel_clean and ws_rel_clean not in (".", "..", "/"))
    has_src = bool(src_rel_clean)
    has_docs = bool(docs_rel_clean)

    if is_admin is False:
        payload: Dict[str, Any] = {
            "workspace_bound": ws_bound,
            "workspace_root_id": "project" if ws_bound else None,
            "strict_fixed_doc_folders": strict_val,
            "sync_uploads_to_disk": sync_val,
            "folder_mapping": fm_dict,
            "has_source_subdir": has_src,
            "has_docs_subdir": has_docs,
            "has_source_dir": has_src,
            "has_docs_dir": has_docs,
        }
        if include_full_keys:
            payload["parent_program"] = None
            payload["workspace_rel_path"] = None
            payload["source_rel_path"] = None
            payload["docs_rel_path"] = None
        return payload

    return {
        "parent_program": parent_prog_clean,
        "workspace_root_id": root_id,
        "workspace_rel_path": ws_rel_clean,
        "source_rel_path": src_rel_clean,
        "docs_rel_path": docs_rel_clean,
        "strict_fixed_doc_folders": strict_val,
        "sync_uploads_to_disk": sync_val,
        "folder_mapping": fm_dict,
        "workspace_bound": ws_bound,
        "has_source_subdir": has_src,
        "has_docs_subdir": has_docs,
        "has_source_dir": has_src,
        "has_docs_dir": has_docs,
    }


def collect_master_topology(
    project_id: Optional[str] = None,
    *,
    is_admin: Optional[bool] = None,
    allowed_projects: Optional[str] = None,
) -> Dict[str, Any]:
    """Return the Master -> Project DB -> Branch Schema topology summary."""
    raw = tenant_manager.get_master_topology()
    master_info = raw.get("master", {}) if isinstance(raw, dict) else {}
    raw_projects: List[Dict[str, Any]] = list(raw.get("projects", []))

    filter_proj: Optional[str] = None
    if project_id is not None and str(project_id).strip():
        raw_filter = str(project_id).strip()
        filter_proj = (
            parse_tenant_from_user_id(raw_filter, default_branch=_effective_root_branch())[0]
            if ":" in raw_filter
            else raw_filter
        )

    master_backend = _normalize_backend_type(master_info.get("backend", "sqlite"))
    multi_db_enabled = bool(master_info.get("multi_db_enabled", False))

    fallback_store = None
    if not multi_db_enabled:
        try:
            fallback_store = get_graph_store()
        except Exception:
            fallback_store = None

    scoped_filter_active = (
        is_admin is False
        and allowed_projects is not None
        and str(allowed_projects).strip() not in ("", "*")
    )

    formatted_projects: List[Dict[str, Any]] = []
    try:
        for p in raw_projects:
            pid = str(p.get("project_id") or "")
            if filter_proj is not None and pid != filter_proj:
                continue
            if scoped_filter_active and not auth.is_project_allowed(pid, allowed_projects):
                continue

            p_backend = _normalize_backend_type(p.get("backend_type", master_backend))
            p_root = str(p.get("root_branch") or _effective_root_branch())
            p_root_schema = str(p.get("root_schema") or "pb_root")

            formatted_branches: List[Dict[str, Any]] = []
            for b in p.get("branches", []) or []:
                b_name = str(b.get("branch_name") or "")
                counts = b.get("counts", {}) if isinstance(b.get("counts"), dict) else {}
                node_count = int(counts.get("graph_nodes", 0) or 0)
                if node_count == 0 and fallback_store is not None and b_name:
                    try:
                        stats = fallback_store.get_stats(pid, b_name)
                        if isinstance(stats, dict):
                            node_count = int(
                                stats.get("effective_nodes")
                                or stats.get("node_count")
                                or stats.get("total_nodes")
                                or 0
                            )
                    except Exception:
                        pass

                formatted_branches.append(
                    {
                        "branch_name": b_name,
                        "schema_name": str(
                            b.get("schema_name")
                            or sanitize_branch_schema_for_project(b_name, p_root)
                        ),
                        "base_branch": str(b.get("base_branch") or p_root),
                        "is_root": bool(b.get("is_root", False)),
                        "has_graph_schema": bool(b.get("has_graph_schema", False)),
                        "has_doc_schema": bool(b.get("has_doc_schema", False)),
                        "author": str(b.get("author") or "system"),
                        "node_count": node_count,
                        "doc_count": int(counts.get("documents", 0) or 0),
                        "memory_count": int(counts.get("memories", 0) or 0),
                        "updated_at": b.get("updated_at"),
                    }
                )

            binding_fields = _format_binding_payload(
                p,
                is_admin=is_admin,
                include_full_keys=True,
            )
            raw_sources = list(p.get("sources") or [])
            if is_admin is False:
                raw_binding_for_redact = {
                    "parent_program": p.get("parent_program"),
                    "workspace_rel_path": p.get("workspace_rel_path"),
                    "source_rel_path": p.get("source_rel_path"),
                    "docs_rel_path": p.get("docs_rel_path"),
                    "workspace_bound": binding_fields["workspace_bound"],
                }
                formatted_sources = [
                    _redact_topology_source(s, raw_binding_for_redact)
                    for s in raw_sources
                ]
            else:
                formatted_sources = raw_sources

            formatted_projects.append(
                {
                    "project_id": pid,
                    "name": p.get("name") or pid,
                    "description": p.get("description"),
                    "db_name": str(p.get("db_name") or ""),
                    "backend_type": p_backend,
                    "db_descriptor": (
                        p_backend
                        if is_admin is False
                        else str(p.get("db_descriptor") or "")
                    ),
                    "root_branch": p_root,
                    "root_schema": p_root_schema,
                    "status": str(p.get("status") or "active"),
                    **binding_fields,
                    "created_at": p.get("created_at"),
                    "updated_at": p.get("updated_at"),
                    "branches": formatted_branches,
                    "sources": formatted_sources,
                    "shared_doc_count": int(p.get("shared_doc_count", 0) or 0),
                    "relation_count": int(p.get("relation_count", 0) or 0),
                }
            )
    finally:
        if fallback_store is not None:
            try:
                fallback_store.close()
            except Exception:
                pass

    total_branches = sum(len(p["branches"]) for p in formatted_projects)
    is_filtered = filter_proj is not None or scoped_filter_active
    return {
        "status": "ok",
        "multi_db_enabled": multi_db_enabled,
        "backend_type": master_backend,
        "master_database": {
            "descriptor": (
                master_backend
                if is_admin is False
                else str(master_info.get("url") or "")
            ),
            "project_count": (
                len(formatted_projects)
                if is_filtered
                else int(master_info.get("projects_count", len(formatted_projects)))
            ),
            "branch_schema_count": (
                total_branches
                if is_filtered
                else int(master_info.get("branches_count", total_branches))
            ),
        },
        "projects": formatted_projects,
    }


@router.get("/topology")
async def get_master_topology(
    project_id: Optional[str] = Query(default=None),
    request: Request = None,
):
    try:
        account = auth.get_authenticated_account(request) if request is not None else None
        caller_is_admin: Optional[bool] = (
            auth.is_admin_account(account) if account is not None else None
        )
        caller_allowed_projects: Optional[str] = (
            str(account.get("allowed_projects") or "*") if account is not None else None
        )
        return collect_master_topology(
            project_id=project_id,
            is_admin=caller_is_admin,
            allowed_projects=caller_allowed_projects,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


def _is_env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


@router.post("/projects")
async def create_master_project(req: CreateMasterProjectRequest, request: Request = None):
    _check_read_only()
    clean_proj = _normalize_project_id(req.project_id)
    account = auth._require_capability(
        request,
        min_role="collaborator",
        project_id=clean_proj,
    )
    caller_is_admin = auth.is_admin_account(account) if account is not None else None
    root_br = (req.root_branch or "").strip() or _effective_root_branch()
    try:
        proj_meta = tenant_manager.ensure_project_database(
            clean_proj,
            name=req.name,
            description=req.description,
            root_branch=root_br,
        )
        effective_root = str(proj_meta.get("root_branch") or root_br)
        root_branch_meta = tenant_manager.ensure_branch_schema(
            clean_proj,
            effective_root,
            base_branch=effective_root,
            author="system",
            has_graph=True,
            has_doc=True,
            record_lineage=False,
        )

        store = get_graph_store(project_id=clean_proj)
        try:
            if hasattr(store, "_get_project_store"):
                delegate, _ = store._get_project_store(clean_proj)
                delegate.ensure_root_schema()
            elif hasattr(store, "ensure_root_schema"):
                store.ensure_root_schema()
        finally:
            store.close()

        # Q1 Conditional Governance Auto-Seed (preserves unauthenticated baseline tests)
        if account is not None:
            is_authenticated = True
            auth_method = str(account.get("auth_method") or "internal")
            actor_username = str(account.get("username") or "system")
        else:
            ctx = auth.get_current_request_auth_context() or {}
            ctx_user = str(ctx.get("username") or "").strip()
            is_authenticated = bool(ctx_user)
            auth_method = str(ctx.get("auth_method") or "internal")
            actor_username = ctx_user or "system"

        if (
            _is_env_flag("PB_REQUIRE_REST_AUTH")
            or _is_env_flag("PB_REQUIRE_DOC_APPROVAL")
            or is_authenticated
            or auth_method == "session"
        ):
            doc_governance.auto_seed_governance_policy_if_needed(
                clean_proj,
                auth_method=auth_method,
                is_authenticated=is_authenticated,
                actor_username=actor_username,
            )

        p_backend = _normalize_backend_type(proj_meta.get("backend_type"))
        return {
            "status": "ok",
            "project": {
                "project_id": clean_proj,
                "name": proj_meta.get("name") or req.name or clean_proj,
                "description": proj_meta.get("description", req.description),
                "db_name": proj_meta["db_name"],
                "backend_type": p_backend,
                "db_descriptor": (
                    p_backend
                    if caller_is_admin is False
                    else proj_meta.get("db_descriptor", "")
                ),
                "root_branch": effective_root,
                "root_schema": str(root_branch_meta.get("schema_name") or "pb_root"),
            },
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/projects/{project_id:path}/branches")
async def create_master_branch(
    project_id: str,
    req: CreateMasterBranchRequest,
    request: Request = None,
):
    _check_read_only()
    clean_proj = _normalize_project_id(project_id)
    auth._require_capability(
        request,
        min_role="collaborator",
        project_id=clean_proj,
    )
    br_name = (req.branch_name or "").strip()
    if not br_name:
        raise HTTPException(status_code=400, detail="branch_name is required")
    author = (req.author or "").strip() or "system"

    try:
        proj_meta = tenant_manager.ensure_project_database(clean_proj)
        proj_root = str(proj_meta.get("root_branch") or _effective_root_branch())
        base_br = (req.base_branch or "").strip() or proj_root
        is_root = br_name == proj_root or sanitize_branch_schema_for_project(br_name, proj_root) == "pb_root"

        store = get_graph_store(project_id=clean_proj)
        try:
            if is_root:
                if hasattr(store, "_get_project_store"):
                    delegate, _ = store._get_project_store(clean_proj)
                    delegate.ensure_root_schema()
                elif hasattr(store, "ensure_root_schema"):
                    store.ensure_root_schema()
            elif hasattr(store, "ensure_branch_schema"):
                store.ensure_branch_schema(
                    clean_proj,
                    br_name,
                    author=author,
                    base_branch=base_br,
                )
        finally:
            store.close()

        branch_meta = tenant_manager.ensure_branch_schema(
            clean_proj,
            br_name,
            base_branch=br_name if is_root else base_br,
            author=author,
            has_graph=True,
            has_doc=True,
            record_lineage=not is_root,
        )

        return {
            "status": "ok",
            "project_id": clean_proj,
            "db_name": branch_meta["db_name"],
            "branch": {
                "branch_name": branch_meta["branch_name"],
                "schema_name": branch_meta["schema_name"],
                "base_branch": branch_meta["base_branch"],
                "is_root": bool(branch_meta.get("is_root", is_root)),
                "has_graph_schema": True,
                "has_doc_schema": True,
                "author": author,
            },
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.delete("/projects/{project_id:path}/branches/{branch_name:path}")
async def delete_master_branch(
    project_id: str,
    branch_name: str,
    request: Request = None,
):
    _check_read_only()
    clean_proj = _normalize_project_id(project_id)
    auth._require_capability(
        request,
        min_role="collaborator",
        project_id=clean_proj,
    )
    br_name = (branch_name or "").strip()
    if not br_name:
        raise HTTPException(status_code=400, detail="branch_name is required")

    try:
        proj_row = tenant_manager._master_fetchone(
            "SELECT root_branch FROM master_projects WHERE project_id = ?",
            (clean_proj,),
        )
        proj_root = (
            str(proj_row["root_branch"])
            if proj_row and proj_row.get("root_branch")
            else _effective_root_branch()
        )
        if br_name == proj_root or sanitize_branch_schema_for_project(br_name, proj_root) == "pb_root":
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete root branch '{proj_root}'",
            )

        graph_deleted = False
        store = get_graph_store(project_id=clean_proj)
        try:
            if hasattr(store, "delete_branch"):
                graph_deleted = bool(store.delete_branch(clean_proj, br_name))
        finally:
            store.close()

        doc_drop_res = tenant_manager.drop_branch_schema(clean_proj, br_name)
        return {
            "status": "ok",
            "deleted": True,
            "project_id": clean_proj,
            "branch_name": br_name,
            "graph_deleted": graph_deleted,
            "schema_dropped": doc_drop_res.get("schema_name"),
            "db_name": doc_drop_res.get("db_name"),
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/projects/{project_id:path}/workspace-binding")
async def get_project_workspace_binding(project_id: str, request: Request):
    """Return workspace binding status for `project_id` (prefix-redacted for non-admins)."""
    clean_proj = _normalize_project_id(project_id)
    account = auth._require_capability(
        request,
        min_role="reader",
        project_id=clean_proj,
    )
    caller_is_admin: Optional[bool] = (
        auth.is_admin_account(account) if account is not None else None
    )

    binding = tenant_manager.get_project_workspace_binding(clean_proj)
    if binding is None:
        raise HTTPException(
            status_code=404,
            detail=f"Project '{clean_proj}' not found",
        )

    payload = _format_binding_payload(
        binding,
        is_admin=caller_is_admin,
        include_full_keys=(caller_is_admin is not False),
    )
    return {
        "status": "ok",
        "project_id": clean_proj,
        **payload,
        "updated_at": binding.get("updated_at"),
    }


@router.post("/projects/{project_id:path}/scaffold-workspace")
async def scaffold_project_workspace_endpoint(
    project_id: str,
    request: Request,
    req: Optional[ScaffoldWorkspaceRequest] = None,
):
    """Admin-only 1-click workspace scaffolding: source/ + document/01..11 + virtual folders + doc target."""
    _check_read_only()
    actor = _require_admin_actor(request)
    clean_proj = _normalize_project_id(project_id)

    existing = tenant_manager.get_project_workspace_binding(clean_proj)
    if existing is None:
        raise HTTPException(
            status_code=404,
            detail=f"Project '{clean_proj}' not found",
        )

    body = req or ScaffoldWorkspaceRequest()
    actor_name = str((actor or {}).get("username") or "admin")
    try:
        result = doc_folders.scaffold_project_workspace_structure(
            clean_proj,
            workspace_root_id=body.workspace_root_id,
            workspace_rel_path=body.workspace_rel_path,
            source_rel_path=body.source_rel_path,
            docs_rel_path=body.docs_rel_path,
            branch=body.branch,
            source_id=body.source_id,
            groups=body.groups,
            sub_modules=body.sub_modules,
            created_by=actor_name,
            save_doc_target=body.save_doc_target,
            doc_target_display_name=body.doc_target_display_name,
        )
    except (
        WorkspaceRootUnconfiguredError,
        ProjectWorkspaceNotBoundError,
        WorkspacePathError,
        doc_folders.FolderValidationError,
    ) as exc:
        raise _map_workspace_error(exc) from exc
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    auth._log_audit(
        "project_workspace_scaffolded",
        "success",
        actor_username=actor_name,
        request=request,
        details={
            "project_id": clean_proj,
            "workspace_root_id": result.get("workspace_root_id"),
            "workspace_rel_path": result.get("workspace_rel_path"),
            "source_rel_path": result.get("source_rel_path"),
            "docs_rel_path": result.get("docs_rel_path"),
            "created_physical_count": len(result.get("created_physical") or []),
            "created_virtual_count": len(result.get("created_virtual") or []),
        },
    )
    return result


@router.patch("/projects/{project_id:path}")
async def update_master_project(
    project_id: str,
    req: UpdateMasterProjectRequest,
    request: Request,
):
    """Admin-only update of project workspace binding and taxonomy/disk-sync settings."""
    _check_read_only()
    actor = _require_admin_actor(request)
    clean_proj = _normalize_project_id(project_id)

    existing = tenant_manager.get_project_workspace_binding(clean_proj)
    if existing is None:
        raise HTTPException(
            status_code=404,
            detail=f"Project '{clean_proj}' not found",
        )

    fields_set = getattr(req, "model_fields_set", set())
    binding_updates: Dict[str, Any] = {}

    if "parent_program" in fields_set:
        raw_pp = req.parent_program
        if raw_pp is None or not str(raw_pp).strip():
            binding_updates["parent_program"] = None
        else:
            clean_pp = str(raw_pp).strip()
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in clean_pp):
                raise HTTPException(
                    status_code=400,
                    detail={"error": "invalid_path", "message": "parent_program contains control characters."},
                )
            binding_updates["parent_program"] = clean_pp

    if "strict_fixed_doc_folders" in fields_set and req.strict_fixed_doc_folders is not None:
        binding_updates["strict_fixed_doc_folders"] = 1 if req.strict_fixed_doc_folders else 0

    if "sync_uploads_to_disk" in fields_set and req.sync_uploads_to_disk is not None:
        binding_updates["sync_uploads_to_disk"] = 1 if req.sync_uploads_to_disk else 0

    if "folder_mapping" in fields_set:
        if req.folder_mapping is None:
            binding_updates["folder_mapping_json"] = "{}"
        else:
            try:
                clean_fm = normalize_custom_folder_mapping(req.folder_mapping)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"error": "invalid_folder_mapping", "message": str(exc)},
                ) from exc
            binding_updates["folder_mapping_json"] = json.dumps(
                clean_fm, ensure_ascii=False, separators=(",", ":")
            )

    if "workspace_root_id" in fields_set:
        if req.workspace_root_id is None or not str(req.workspace_root_id).strip():
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_path", "message": "workspace_root_id must be a non-empty root identifier."},
            )
        eff_root_id = str(req.workspace_root_id).strip()
        binding_updates["workspace_root_id"] = eff_root_id
    else:
        eff_root_id = str(existing.get("workspace_root_id") or "primary").strip() or "primary"

    ws_path_touched = (
        ("workspace_rel_path" in fields_set and req.workspace_rel_path is not None)
        or ("source_rel_path" in fields_set and req.source_rel_path is not None)
        or ("docs_rel_path" in fields_set and req.docs_rel_path is not None)
        or ("workspace_root_id" in fields_set and bool(existing.get("workspace_rel_path")))
    )

    try:
        if "workspace_rel_path" in fields_set and req.workspace_rel_path is None:
            # Explicit JSON null unbinds the workspace.
            if ("source_rel_path" in fields_set and req.source_rel_path is not None) or (
                "docs_rel_path" in fields_set and req.docs_rel_path is not None
            ):
                raise WorkspacePathError(
                    "source_rel_path and docs_rel_path cannot be set while unbinding workspace_rel_path",
                    code="invalid_path",
                )
            binding_updates["workspace_rel_path"] = None
            binding_updates["source_rel_path"] = None
            binding_updates["docs_rel_path"] = None
        elif ws_path_touched:
            # Enforce 503 workspace_root_unconfigured BEFORE path validation (INV-JAIL-01).
            if not get_allowed_workspace_roots():
                raise WorkspaceRootUnconfiguredError("PB_PROJECT_WORKSPACE_ROOT is not configured")

            if "workspace_rel_path" in fields_set:
                raw_ws_rel = req.workspace_rel_path
            else:
                raw_ws_rel = existing.get("workspace_rel_path")

            if not isinstance(raw_ws_rel, str) or not raw_ws_rel.strip():
                raise WorkspacePathError(
                    "workspace_rel_path must be a non-empty relative subdirectory inside workspace root",
                    code="invalid_path",
                )

            ws_segs, _ = _validate_and_split_rel_segments(
                raw_ws_rel,
                allow_empty=False,
                escape_code="path_outside_root",
                allow_leading_slash=False,
            )
            ws_root, ws_resolved = resolve_safe_dir(eff_root_id, "/".join(ws_segs))
            if ws_resolved == ws_root.path:
                raise WorkspacePathError(
                    "workspace_rel_path must point to a subdirectory below workspace root",
                    code="invalid_path",
                )
            canon_ws_rel = ws_resolved.relative_to(ws_root.path).as_posix()
            canon_ws_segs = [s for s in canon_ws_rel.split("/") if s]
            if "workspace_rel_path" in fields_set or "workspace_root_id" in fields_set:
                binding_updates["workspace_root_id"] = ws_root.root_id
                binding_updates["workspace_rel_path"] = canon_ws_rel

            def _validate_child_rel(field_name: str, raw_child: str) -> str:
                child_segs, _ = _validate_and_split_rel_segments(
                    raw_child,
                    allow_empty=False,
                    escape_code="path_outside_root",
                    allow_leading_slash=False,
                )
                if child_segs[: len(canon_ws_segs)] != canon_ws_segs:
                    raise WorkspacePathError(
                        f"{field_name} must reside strictly inside workspace_rel_path '{canon_ws_rel}'",
                        code="path_outside_root",
                    )
                _, child_resolved = resolve_safe_dir(eff_root_id, "/".join(child_segs))
                if not child_resolved.is_relative_to(ws_resolved):
                    raise WorkspacePathError(
                        f"{field_name} escapes bound project workspace directory",
                        code="path_outside_root",
                    )
                return child_resolved.relative_to(ws_root.path).as_posix()

            if "source_rel_path" in fields_set:
                if req.source_rel_path is None:
                    binding_updates["source_rel_path"] = None
                else:
                    binding_updates["source_rel_path"] = _validate_child_rel(
                        "source_rel_path", req.source_rel_path
                    )
            elif "workspace_rel_path" in fields_set:
                prev_src = str(existing.get("source_rel_path") or "").strip().strip("/")
                if prev_src and prev_src != canon_ws_rel and not prev_src.startswith(canon_ws_rel + "/"):
                    binding_updates["source_rel_path"] = None

            if "docs_rel_path" in fields_set:
                if req.docs_rel_path is None:
                    binding_updates["docs_rel_path"] = None
                else:
                    binding_updates["docs_rel_path"] = _validate_child_rel(
                        "docs_rel_path", req.docs_rel_path
                    )
            elif "workspace_rel_path" in fields_set:
                prev_docs = str(existing.get("docs_rel_path") or "").strip().strip("/")
                if prev_docs and prev_docs != canon_ws_rel and not prev_docs.startswith(canon_ws_rel + "/"):
                    binding_updates["docs_rel_path"] = None
        else:
            if "source_rel_path" in fields_set and req.source_rel_path is None:
                binding_updates["source_rel_path"] = None
            if "docs_rel_path" in fields_set and req.docs_rel_path is None:
                binding_updates["docs_rel_path"] = None
    except (
        WorkspaceRootUnconfiguredError,
        ProjectWorkspaceNotBoundError,
        WorkspacePathError,
    ) as exc:
        raise _map_workspace_error(exc) from exc

    updated = tenant_manager.update_project_workspace_binding(clean_proj, **binding_updates)
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail=f"Project '{clean_proj}' not found",
        )

    if "name" in fields_set or "description" in fields_set:
        meta_clauses: List[str] = []
        meta_params: List[Any] = []
        if "name" in fields_set and req.name is not None and req.name.strip():
            meta_clauses.append("name = ?")
            meta_params.append(req.name.strip())
        if "description" in fields_set:
            meta_clauses.append("description = ?")
            meta_params.append(req.description)
        if meta_clauses:
            meta_params.append(clean_proj)
            tenant_manager._master_execute(
                f"UPDATE master_projects SET {', '.join(meta_clauses)} WHERE project_id = ?",
                tuple(meta_params),
            )
            updated = tenant_manager.get_project_workspace_binding(clean_proj) or updated

    payload = _format_binding_payload(updated, is_admin=True, include_full_keys=True)
    auth._log_audit(
        "project_workspace_binding_updated",
        "success",
        actor_username=str((actor or {}).get("username") or "admin"),
        request=request,
        details={
            "project_id": clean_proj,
            "fields": sorted(binding_updates.keys()),
            "workspace_bound": payload["workspace_bound"],
        },
    )
    return {
        "status": "ok",
        "project_id": clean_proj,
        **payload,
        "updated_at": updated.get("updated_at"),
        "binding": {
            "project_id": clean_proj,
            **payload,
            "updated_at": updated.get("updated_at"),
        },
    }
