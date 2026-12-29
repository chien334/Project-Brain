# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""M9 Document-Level ACL, Fast Discovery Triage & Scoped Working Sets REST Routes.

Mounted dynamically by `server.api._include_optional_v31_routers(app)` with no extra prefix
(router defines `prefix="/dms"`):
  GET    /dms/acl
  POST   /dms/acl
  DELETE /dms/acl/{rule_id}
  GET    /dms/my-accessible-docs
  POST   /dms/discover
  GET    /dms/working-sets
  POST   /dms/working-sets
  GET    /dms/working-sets/{ws_id}
  PATCH  /dms/working-sets/{ws_id}
  POST   /dms/working-sets/deactivate
  POST   /dms/working-sets/{ws_id}/activate
  POST   /dms/working-sets/{ws_id}/deactivate
  DELETE /dms/working-sets/{ws_id}
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import Any, Dict, List, Optional, Tuple, Union

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core.tenant_manager import parse_tenant_spec
from ...graphify_engine.doc_governance import (
    ConflictError as GovConflictError,
    GovernancePermissionError,
    NotFoundError as GovNotFoundError,
    ValidationError as GovValidationError,
)
from ...graphify_engine.doc_scope_engine import (
    ABSOLUTE_MAX_DOCS_LIMIT,
    DEFAULT_MAX_DOCS_LIMIT,
    activate_working_set,
    create_working_set,
    deactivate_working_set,
    delete_working_set,
    discover_relevant_documents,
    filter_docs_by_scope_criteria,
    get_working_set,
    grant_document_access,
    list_document_access_rules,
    list_working_sets,
    resolve_authorized_doc_keys,
    revoke_document_access,
    update_working_set,
)
from .auth import _require_capability

logger = logging.getLogger("server.routes.doc_scope")

router = APIRouter(prefix="/dms", tags=["doc-scope"])

_ACL_MANAGER_PERSONAS = frozenset({"admin", "pm"})


def _check_read_only() -> None:
    if os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes") or os.getenv(
        "OM_READ_ONLY", "false"
    ).lower() in ("true", "1", "yes"):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _sanitized_500_response(
    exc: Exception,
    message: str = "Internal server error.",
) -> JSONResponse:
    correlation_id = uuid.uuid4().hex[:12]
    logger.exception(f"{message} [correlation_id={correlation_id}]: {exc}")
    return JSONResponse(
        status_code=500,
        content={
            "detail": message,
            "correlation_id": correlation_id,
        },
    )


def _is_client_account(account: Optional[Dict[str, Any]]) -> bool:
    if not account:
        return False
    if (account.get("role") or "").strip().lower() == "admin":
        return False
    caps = set(account.get("capabilities") or [])
    persona = (account.get("primary_persona") or "").strip().lower()
    return ("portal:only" in caps) or (persona == "client")


def _extract_actor(
    account: Optional[Dict[str, Any]],
    *,
    anonymous_username: str = "anonymous",
) -> Dict[str, Any]:
    if account:
        return {
            "username": str(account.get("username") or anonymous_username).strip() or anonymous_username,
            "role": str(account.get("role") or "reader").strip().lower(),
            "persona": str(account.get("primary_persona") or "developer").strip().lower(),
            "auth_method": str(account.get("auth_method") or "internal").strip().lower(),
            "has_default_token": bool(account.get("has_default_token")),
            "is_client": _is_client_account(account),
        }
    return {
        "username": anonymous_username,
        "role": "collaborator",
        "persona": "developer",
        "auth_method": "internal",
        "has_default_token": False,
        "is_client": False,
    }


def _require_acl_manager(account: Optional[Dict[str, Any]]) -> None:
    """Restrict Document ACL inspection & mutations to `admin` role or `pm` persona."""
    if not account:
        return
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access document ACL rules.",
        )
    role = (account.get("role") or "").strip().lower()
    persona = (account.get("primary_persona") or "").strip().lower()
    if role == "admin" or persona in _ACL_MANAGER_PERSONAS:
        return
    raise HTTPException(
        status_code=403,
        detail="Permission denied: Document ACL management requires admin role or pm persona.",
    )


def _require_project_id(
    raw_project_id: Optional[str],
    request: Optional[Request] = None,
) -> str:
    candidate = (raw_project_id or "").strip()
    if not candidate and request is not None:
        candidate = (
            request.query_params.get("project_id")
            or request.headers.get("X-PB-Project-Id")
            or ""
        ).strip()
    if not candidate:
        raise HTTPException(status_code=400, detail="project_id is required.")
    return candidate


def _parse_scope_spec(
    raw_project_id: str,
    branch: Optional[str] = "main",
    source_id: Optional[str] = None,
) -> Tuple[str, str, Optional[str]]:
    raw_br = (branch or "").strip()
    arg_src = str(source_id).strip() or None if source_id is not None else None
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_project_id,
        default_branch=raw_br or "main",
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_project_id:
        parsed_src = arg_src
    eff_branch = raw_br if (":" in raw_project_id and raw_br and raw_br != "main") else parsed_br
    return base_proj, eff_branch, parsed_src


def _normalize_subject_type(subject_type: Optional[str]) -> Optional[str]:
    if subject_type is None:
        return None
    norm = str(subject_type).strip().lower()
    if not norm:
        return None
    if norm == "user":
        return "username"
    return norm


# =====================================================================
# Request Models
# =====================================================================


class GrantDocAclRequest(BaseModel):
    project_id: str
    subject_type: str
    subject_value: str = "*"
    target_type: str
    target_value: str
    effect: str = "allow"
    access_level: str = "read"
    notes: str = ""
    expires_at: Optional[int] = None


class DiscoverDocumentsRequest(BaseModel):
    project_id: str
    query: str = ""
    branch: str = "main"
    source_id: Optional[str] = None
    doc_role: Optional[str] = None
    doc_roles: Optional[List[str]] = None
    doc_group: Optional[str] = None
    doc_groups: Optional[List[str]] = None
    folder_prefix: Optional[str] = None
    top_k: int = Field(20, ge=1, le=200)
    limit: Optional[int] = Field(None, ge=1, le=200)


class CreateWorkingSetRequest(BaseModel):
    project_id: str
    name: str
    description: str = ""
    doc_keys: List[Union[str, Dict[str, Any]]] = Field(default_factory=list)
    source_id: Optional[str] = None
    branch: str = "main"
    activate: bool = True
    is_shared: bool = False
    max_docs_limit: int = Field(DEFAULT_MAX_DOCS_LIMIT, ge=1, le=ABSOLUTE_MAX_DOCS_LIMIT)


class UpdateWorkingSetRequest(BaseModel):
    project_id: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    doc_keys: Optional[List[Union[str, Dict[str, Any]]]] = None
    is_shared: Optional[bool] = None
    max_docs_limit: Optional[int] = Field(None, ge=1, le=ABSOLUTE_MAX_DOCS_LIMIT)


class WorkingSetProjectRequest(BaseModel):
    project_id: Optional[str] = None


# =====================================================================
# 1. Document-Level ACL Routes (`admin` / `pm` only)
# =====================================================================


@router.get("/acl")
async def get_doc_acl_rules(
    project_id: Optional[str] = Query(None),
    subject_type: Optional[str] = None,
    subject_value: Optional[str] = None,
    target_type: Optional[str] = None,
    target_value: Optional[str] = None,
    include_expired: bool = False,
    request: Request = None,
):
    raw_proj = _require_project_id(project_id, request)
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    _require_acl_manager(account)

    try:
        rules = list_document_access_rules(
            base_proj,
            subject_type=_normalize_subject_type(subject_type),
            subject_value=subject_value,
            target_type=target_type,
            target_value=target_value,
            include_expired=include_expired,
        )
        return {
            "project_id": base_proj,
            "total": len(rules),
            "rules": rules,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to list document ACL rules.")


@router.post("/acl")
async def post_doc_acl_rule(
    req: GrantDocAclRequest,
    request: Request = None,
):
    _check_read_only()
    raw_proj = _require_project_id(req.project_id, request)
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="collaborator",
        project_id=base_proj,
        block_default_seed_token=False,
    )
    _require_acl_manager(account)
    actor = _extract_actor(account, anonymous_username="system")

    try:
        rule = grant_document_access(
            base_proj,
            subject_type=_normalize_subject_type(req.subject_type) or "",
            subject_value=req.subject_value,
            target_type=req.target_type,
            target_value=req.target_value,
            effect=req.effect,
            access_level=req.access_level,
            granted_by_username=actor["username"],
            notes=req.notes,
            expires_at=req.expires_at,
        )
        return {
            "status": "saved",
            **rule,
            "rule": rule,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to grant document ACL rule.")


@router.delete("/acl/{rule_id}")
async def delete_doc_acl_rule(
    rule_id: str,
    project_id: Optional[str] = Query(None),
    request: Request = None,
):
    _check_read_only()
    raw_proj = _require_project_id(project_id, request)
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="collaborator",
        project_id=base_proj,
        block_default_seed_token=False,
    )
    _require_acl_manager(account)
    actor = _extract_actor(account, anonymous_username="system")

    try:
        return revoke_document_access(
            base_proj,
            rule_id,
            actor_username=actor["username"],
        )
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to revoke document ACL rule.")


# =====================================================================
# 2. User Accessible Pool & Fast Discovery Triage (All Personas)
# =====================================================================


@router.get("/my-accessible-docs")
async def get_my_accessible_docs(
    project_id: Optional[str] = Query(None),
    branch: str = "main",
    source_id: Optional[str] = None,
    doc_group: Optional[str] = None,
    doc_groups: Optional[List[str]] = Query(None),
    doc_role: Optional[str] = None,
    doc_roles: Optional[List[str]] = Query(None),
    folder_prefix: Optional[str] = None,
    request: Request = None,
):
    raw_proj = _require_project_id(project_id, request)
    base_proj, eff_branch, eff_source_id = _parse_scope_spec(
        raw_proj, branch=branch, source_id=source_id
    )

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)

    try:
        res = await asyncio.to_thread(
            resolve_authorized_doc_keys,
            base_proj,
            username=actor["username"],
            role=actor["role"],
            persona=actor["persona"],
            branch=eff_branch,
            source_id=eff_source_id,
            approved_only=actor["is_client"],
        )
        docs = res["authorized_docs"]
        if any(
            v is not None and (bool(v) if isinstance(v, list) else bool(str(v).strip()))
            for v in (doc_group, doc_groups, doc_role, doc_roles, folder_prefix)
        ):
            docs = filter_docs_by_scope_criteria(
                docs,
                doc_role=doc_role,
                doc_roles=doc_roles,
                doc_group=doc_group,
                doc_groups=doc_groups,
                folder_prefix=folder_prefix,
            )
        return {
            "project_id": res["project_id"],
            "branch": res["branch"],
            "total_project_docs": res["total_project_docs"],
            "authorized_docs_count": res["authorized_count"],
            "filtered_docs_count": len(docs),
            "restricted": res["restricted"],
            "acl_mode": res["acl_mode"],
            "enforce_doc_acl": res["enforce_doc_acl"],
            "documents": docs,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to resolve accessible documents.")


@router.post("/discover")
async def post_discover_documents(
    req: DiscoverDocumentsRequest,
    request: Request = None,
):
    raw_proj = _require_project_id(req.project_id, request)
    base_proj, eff_branch, eff_source_id = _parse_scope_spec(
        raw_proj, branch=req.branch, source_id=req.source_id
    )

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)
    eff_top_k = req.limit if req.limit is not None else req.top_k

    try:
        res = await asyncio.to_thread(
            discover_relevant_documents,
            base_proj,
            req.query,
            username=actor["username"],
            role=actor["role"],
            persona=actor["persona"],
            branch=eff_branch,
            source_id=eff_source_id,
            doc_role=req.doc_role,
            doc_roles=req.doc_roles,
            doc_group=req.doc_group,
            doc_groups=req.doc_groups,
            folder_prefix=req.folder_prefix,
            approved_only=actor["is_client"],
            top_k=eff_top_k,
        )
        return {
            "project_id": base_proj,
            "branch": eff_branch,
            **res,
            "matches": res["candidates"],
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to discover relevant documents.")


# =====================================================================
# 3. Scoped Working Sets CRUD (All Personas on Own Sets & Authorized Docs)
# =====================================================================


@router.get("/working-sets")
async def get_working_sets(
    project_id: Optional[str] = Query(None),
    include_shared: bool = True,
    request: Request = None,
):
    raw_proj = _require_project_id(project_id, request)
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    actor = _extract_actor(account)
    eff_include_shared = False if actor["is_client"] else bool(include_shared)

    try:
        sets = list_working_sets(
            base_proj,
            username=actor["username"],
            role=actor["role"],
            persona=actor["persona"],
            include_shared=eff_include_shared,
            approved_only=actor["is_client"],
        )
        active_ws_id = next((s["id"] for s in sets if s.get("is_active")), None)
        return {
            "project_id": base_proj,
            "total": len(sets),
            "active_working_set_id": active_ws_id,
            "working_sets": sets,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to list working sets.")


@router.post("/working-sets")
async def post_working_set(
    req: CreateWorkingSetRequest,
    request: Request = None,
):
    _check_read_only()
    raw_proj = _require_project_id(req.project_id, request)
    base_proj, eff_branch, eff_source_id = _parse_scope_spec(
        raw_proj, branch=req.branch, source_id=req.source_id
    )

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)
    eff_is_shared = False if actor["is_client"] else bool(req.is_shared)

    try:
        ws = create_working_set(
            base_proj,
            req.name,
            owner_username=actor["username"],
            role=actor["role"],
            persona=actor["persona"],
            description=req.description,
            doc_keys=req.doc_keys,
            source_id=eff_source_id,
            branch=eff_branch,
            activate=req.activate,
            is_shared=eff_is_shared,
            max_docs_limit=req.max_docs_limit,
            approved_only=actor["is_client"],
        )
        return {
            "status": "created",
            **ws,
            "working_set": ws,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to create working set.")


# Registered BEFORE `/working-sets/{ws_id}` so literal path matches first.
@router.post("/working-sets/deactivate")
async def post_deactivate_active_working_set(
    req: Optional[WorkingSetProjectRequest] = None,
    project_id: Optional[str] = Query(None),
    request: Request = None,
):
    _check_read_only()
    raw_proj = _require_project_id(
        (req.project_id if req and req.project_id else project_id),
        request,
    )
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    actor = _extract_actor(account)

    try:
        return deactivate_working_set(
            base_proj,
            username=actor["username"],
        )
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to deactivate working set.")


@router.get("/working-sets/{ws_id}")
async def get_working_set_detail(
    ws_id: str,
    project_id: Optional[str] = Query(None),
    request: Request = None,
):
    raw_proj = _require_project_id(project_id, request)
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    actor = _extract_actor(account)

    try:
        ws = get_working_set(
            base_proj,
            ws_id,
            username=actor["username"],
            role=actor["role"],
            persona=actor["persona"],
            approved_only=actor["is_client"],
        )
        if actor["is_client"] and ws.get("owner_username") != actor["username"]:
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client accounts can only access their own working sets.",
            )
        return {
            **ws,
            "working_set": ws,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to fetch working set.")


@router.patch("/working-sets/{ws_id}")
async def patch_working_set(
    ws_id: str,
    req: UpdateWorkingSetRequest,
    project_id: Optional[str] = Query(None),
    request: Request = None,
):
    _check_read_only()
    raw_proj = _require_project_id(req.project_id or project_id, request)
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    actor = _extract_actor(account)
    eff_is_shared = False if actor["is_client"] else req.is_shared

    try:
        ws = update_working_set(
            base_proj,
            ws_id,
            username=actor["username"],
            role=actor["role"],
            persona=actor["persona"],
            name=req.name,
            description=req.description,
            doc_keys=req.doc_keys,
            is_shared=eff_is_shared,
            max_docs_limit=req.max_docs_limit,
            approved_only=actor["is_client"],
        )
        return {
            "status": "updated",
            **ws,
            "working_set": ws,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to update working set.")


@router.post("/working-sets/{ws_id}/activate")
async def post_activate_working_set(
    ws_id: str,
    req: Optional[WorkingSetProjectRequest] = None,
    project_id: Optional[str] = Query(None),
    request: Request = None,
):
    _check_read_only()
    raw_proj = _require_project_id(
        (req.project_id if req and req.project_id else project_id),
        request,
    )
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    actor = _extract_actor(account)

    try:
        ws = activate_working_set(
            base_proj,
            ws_id,
            username=actor["username"],
            role=actor["role"],
            persona=actor["persona"],
        )
        return {
            "status": "activated",
            **ws,
            "working_set": ws,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to activate working set.")


@router.post("/working-sets/{ws_id}/deactivate")
async def post_deactivate_working_set_by_id(
    ws_id: str,
    req: Optional[WorkingSetProjectRequest] = None,
    project_id: Optional[str] = Query(None),
    request: Request = None,
):
    _check_read_only()
    raw_proj = _require_project_id(
        (req.project_id if req and req.project_id else project_id),
        request,
    )
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    actor = _extract_actor(account)

    try:
        res = deactivate_working_set(
            base_proj,
            username=actor["username"],
        )
        return {
            **res,
            "working_set_id": ws_id,
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to deactivate working set.")


@router.delete("/working-sets/{ws_id}")
async def delete_working_set_route(
    ws_id: str,
    project_id: Optional[str] = Query(None),
    request: Request = None,
):
    _check_read_only()
    raw_proj = _require_project_id(project_id, request)
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    actor = _extract_actor(account)

    try:
        return delete_working_set(
            base_proj,
            ws_id,
            username=actor["username"],
            role=actor["role"],
        )
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to delete working set.")
