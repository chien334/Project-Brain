# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""FastAPI router for Cross-Project Parsed Document Reuse.

Endpoints:
  GET  /sources/cross-project/readable-projects
  GET  /sources/cross-project/documents
  POST /sources/cross-project/import
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ...core.tenant_manager import _effective_root_branch, parse_tenant_spec
from ...graphify_engine import doc_cross_project as svc
from ..security_guards import validate_doc_key
from . import auth as auth_routes
from . import sources as sources_routes

logger = logging.getLogger("server.routes.doc_cross_project")

router = APIRouter(prefix="/sources/cross-project", tags=["sources"])


class CrossProjectDocSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_key: str
    source_id: Optional[str] = None
    version: Optional[str] = None


class CrossProjectImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_project_id: str
    target_project_id: str
    doc_keys: Optional[List[str]] = None
    selected_docs: Optional[List[CrossProjectDocSelection]] = None
    import_all_filtered: bool = False
    q: Optional[str] = None
    doc_role: Optional[str] = None
    folder_path: Optional[str] = None
    source_branch: Optional[str] = None
    source_id: Optional[str] = None
    target_branch: Optional[str] = None
    target_source_id: str = "__default__"
    on_conflict: str = Field(default="skip")
    preserve_folders: bool = True
    target_folder_path: Optional[str] = None
    copy_raw_blobs: bool = True
    initial_status: Optional[str] = None


def _reject_control_chars(label: str, value: Optional[str]) -> None:
    if value is not None and any(ord(ch) < 32 or ord(ch) == 127 for ch in str(value)):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {label}: control characters are not allowed.",
        )


def _require_authenticated_non_client_account(request: Optional[Request]) -> Dict[str, Any]:
    """Authenticate caller without requiring a single explicit project_id."""
    auth_routes.ensure_auth_schema()
    token = auth_routes.extract_bearer_token(request) if request is not None else None
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")

    account = auth_routes._resolve_token(
        token, allow_suspended=True, touch_timestamps=True
    )
    if not account or account.get("status") == "disabled":
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    if account.get("status") == "suspended":
        raise HTTPException(status_code=403, detail="Account is suspended.")

    if sources_routes._is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access cross-project documents.",
        )
    sources_routes._deny_auditor_raw_doc_access(
        account,
        required_capability="doc:read",
        action="list cross-project source projects",
    )
    allowed_projects_str = (account.get("allowed_projects") or "*").strip() or "*"
    if allowed_projects_str == "__none__":
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Account has no allowed projects ('__none__').",
        )
    return account


def _account_has_full_doc_read(account: Optional[Dict[str, Any]]) -> bool:
    if account is None:
        return True
    eff_role = str(
        account.get("effective_project_role") or account.get("role") or "reader"
    ).strip().lower()
    if eff_role == "admin":
        return True
    raw_caps = account.get("effective_project_capabilities")
    if raw_caps is None:
        raw_caps = account.get("capabilities") or ()
    return "doc:read" in set(raw_caps)


def _enforce_source_and_target_auth(
    request: Optional[Request],
    *,
    src_proj: str,
    src_cap_source: Optional[str],
    tgt_proj: str,
    tgt_cap_source: Optional[str],
    action: str,
) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], bool, bool]:
    """Enforce source read + target write auth and return `(src_acc, tgt_acc, approved_only, can_dl_raw)`."""
    src_account = sources_routes._require_any_capability(
        request,
        ("doc:read", "doc:read_approved"),
        min_role="reader",
        project_id=src_proj,
        source_id=src_cap_source,
    )
    if src_account is not None:
        if sources_routes._is_client_account(src_account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client portal-only accounts cannot access cross-project documents.",
            )
        sources_routes._deny_auditor_raw_doc_access(
            src_account,
            required_capability="doc:read",
            action=action,
        )

    tgt_account = sources_routes._require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=tgt_proj,
        source_id=tgt_cap_source,
    )

    approved_only = sources_routes._is_approved_only_account(src_account) or (
        src_account is not None and not _account_has_full_doc_read(src_account)
    )

    if src_account is None:
        can_copy_raw_blobs = True
    else:
        src_eff_role = str(
            src_account.get("effective_project_role")
            or src_account.get("role")
            or "reader"
        ).strip().lower()
        src_raw_caps = src_account.get("effective_project_capabilities")
        if src_raw_caps is None:
            src_raw_caps = src_account.get("capabilities") or ()
        src_eff_caps = set(src_raw_caps)
        can_copy_raw_blobs = (src_eff_role == "admin") or (
            "export:download" in src_eff_caps
        )

    return src_account, tgt_account, approved_only, can_copy_raw_blobs


def _normalize_optional_source_cap(source_id: Optional[str]) -> Optional[str]:
    if source_id is None:
        return None
    cleaned = str(source_id).strip()
    if not cleaned or cleaned.lower() in ("all", "*"):
        return None
    if cleaned == "__default__":
        return None
    return cleaned


@router.get("/readable-projects")
async def get_readable_source_projects(
    exclude_project_id: Optional[str] = Query(default=None),
    request: Request = None,
):
    _reject_control_chars("exclude_project_id", exclude_project_id)
    account = _require_authenticated_non_client_account(request)
    projects = svc.list_readable_source_projects(
        account, exclude_project_id=exclude_project_id
    )
    return {
        "ok": True,
        "projects": projects,
    }


@router.get("/documents")
async def get_importable_source_documents(
    source_project_id: str = Query(...),
    target_project_id: str = Query(...),
    source_branch: Optional[str] = Query(default=None),
    source_id: Optional[str] = Query(default=None),
    target_branch: Optional[str] = Query(default=None),
    target_source_id: str = Query(default="__default__"),
    q: Optional[str] = Query(default=None),
    doc_role: Optional[str] = Query(default=None),
    folder_path: Optional[str] = Query(default=None),
    limit: int = Query(default=500, ge=1, le=50000),
    request: Request = None,
):
    for label, val in (
        ("source_project_id", source_project_id),
        ("target_project_id", target_project_id),
        ("source_branch", source_branch),
        ("source_id", source_id),
        ("target_branch", target_branch),
        ("target_source_id", target_source_id),
        ("q", q),
        ("doc_role", doc_role),
        ("folder_path", folder_path),
    ):
        _reject_control_chars(label, val)

    eff_root = _effective_root_branch()
    src_proj, parsed_src_src, parsed_src_br = parse_tenant_spec(
        source_project_id,
        default_branch=(source_branch or "").strip() or eff_root,
        default_source=_normalize_optional_source_cap(source_id),
    )
    tgt_proj, parsed_tgt_src, parsed_tgt_br = parse_tenant_spec(
        target_project_id,
        default_branch=(target_branch or "").strip() or eff_root,
        default_source=_normalize_optional_source_cap(target_source_id),
    )
    eff_src_br = (source_branch or "").strip() or parsed_src_br
    eff_tgt_br = (target_branch or "").strip() or parsed_tgt_br
    cap_src_source = _normalize_optional_source_cap(source_id) or _normalize_optional_source_cap(
        parsed_src_src
    )
    cap_tgt_source = _normalize_optional_source_cap(
        target_source_id
    ) or _normalize_optional_source_cap(parsed_tgt_src)

    src_account, _tgt_account, approved_only, _can_dl = _enforce_source_and_target_auth(
        request,
        src_proj=src_proj,
        src_cap_source=cap_src_source,
        tgt_proj=tgt_proj,
        tgt_cap_source=cap_tgt_source,
        action="browse cross-project source documents",
    )

    documents = svc.list_importable_source_documents(
        src_proj,
        tgt_proj,
        source_account=src_account,
        source_branch=eff_src_br,
        source_id=source_id,
        target_branch=eff_tgt_br,
        target_source_id=target_source_id,
        q=q,
        doc_role=doc_role,
        folder_path=folder_path,
        limit=limit,
        approved_only=approved_only,
    )
    return {
        "ok": True,
        "source_project_id": src_proj,
        "source_branch": eff_src_br,
        "target_project_id": tgt_proj,
        "total": len(documents),
        "documents": documents,
    }


@router.post("/import")
async def import_cross_project_documents(
    req: CrossProjectImportRequest,
    request: Request = None,
):
    sources_routes._check_read_only()

    for label, val in (
        ("source_project_id", req.source_project_id),
        ("target_project_id", req.target_project_id),
        ("source_branch", req.source_branch),
        ("source_id", req.source_id),
        ("target_branch", req.target_branch),
        ("target_source_id", req.target_source_id),
        ("q", req.q),
        ("doc_role", req.doc_role),
        ("folder_path", req.folder_path),
        ("target_folder_path", req.target_folder_path),
        ("on_conflict", req.on_conflict),
        ("initial_status", req.initial_status),
    ):
        _reject_control_chars(label, val)

    eff_root = _effective_root_branch()
    src_proj, parsed_src_src, parsed_src_br = parse_tenant_spec(
        req.source_project_id,
        default_branch=(req.source_branch or "").strip() or eff_root,
        default_source=_normalize_optional_source_cap(req.source_id),
    )
    tgt_proj, parsed_tgt_src, parsed_tgt_br = parse_tenant_spec(
        req.target_project_id,
        default_branch=(req.target_branch or "").strip() or eff_root,
        default_source=_normalize_optional_source_cap(req.target_source_id),
    )
    eff_src_br = (req.source_branch or "").strip() or parsed_src_br
    eff_tgt_br = (req.target_branch or "").strip() or parsed_tgt_br
    cap_src_source = _normalize_optional_source_cap(req.source_id) or _normalize_optional_source_cap(
        parsed_src_src
    )
    cap_tgt_source = _normalize_optional_source_cap(
        req.target_source_id
    ) or _normalize_optional_source_cap(parsed_tgt_src)

    src_account, tgt_account, approved_only, can_copy_raw_blobs = (
        _enforce_source_and_target_auth(
            request,
            src_proj=src_proj,
            src_cap_source=cap_src_source,
            tgt_proj=tgt_proj,
            tgt_cap_source=cap_tgt_source,
            action="import cross-project source documents",
        )
    )

    # Validate explicit initial_status governance (blocks non-approvers sending 'active')
    sources_routes._enforce_initial_status_governance(
        request,
        tgt_account,
        tgt_proj,
        req.initial_status,
    )

    # Determine effective initial_status (coercing omitted status to 'draft' when required)
    if req.initial_status is not None and str(req.initial_status).strip():
        eff_initial_status = str(req.initial_status).strip().lower()
    else:
        eff_initial_status = "active"
        if tgt_account is not None and not auth_routes.is_admin_account(tgt_account):
            eff_role = str(
                tgt_account.get("effective_project_role")
                or tgt_account.get("role")
                or "reader"
            ).strip().lower()
            raw_caps = tgt_account.get("effective_project_capabilities")
            if raw_caps is None:
                raw_caps = tgt_account.get("capabilities") or ()
            if eff_role != "admin" and "doc:approve" not in set(raw_caps):
                from ...graphify_engine.doc_governance import get_governance_policy

                gov_policy = get_governance_policy(tgt_proj)
                if gov_policy.get("require_doc_approval"):
                    eff_initial_status = "draft"

    # Validate doc_key format
    validated_doc_keys: Optional[List[str]] = None
    if req.doc_keys is not None:
        validated_doc_keys = [validate_doc_key(dk) for dk in req.doc_keys]

    validated_selected_docs: Optional[List[Dict[str, Any]]] = None
    if req.selected_docs is not None:
        validated_selected_docs = []
        for entry in req.selected_docs:
            _reject_control_chars("selected_docs.source_id", entry.source_id)
            _reject_control_chars("selected_docs.version", entry.version)
            validated_selected_docs.append(
                {
                    "doc_key": validate_doc_key(entry.doc_key),
                    "source_id": entry.source_id,
                    "version": entry.version,
                }
            )

    actor = sources_routes._extract_actor(tgt_account)
    try:
        result = await svc.import_parsed_documents_from_project(
            source_project_id=src_proj,
            target_project_id=tgt_proj,
            doc_keys=validated_doc_keys,
            selected_docs=validated_selected_docs,
            import_all_filtered=req.import_all_filtered,
            q=req.q,
            doc_role=req.doc_role,
            folder_path=req.folder_path,
            preserve_folders=req.preserve_folders,
            target_folder_path=req.target_folder_path,
            source_branch=eff_src_br,
            source_id=req.source_id,
            target_branch=eff_tgt_br,
            target_source_id=req.target_source_id,
            on_conflict=req.on_conflict,
            copy_raw_blobs=req.copy_raw_blobs,
            can_copy_raw_blobs=can_copy_raw_blobs,
            initial_status=eff_initial_status,
            source_account=src_account,
            approved_only=approved_only,
            actor_username=str(actor.get("created_by_username") or "system"),
            actor_role=str(actor.get("actor_role") or "system"),
            actor_persona=str(actor.get("actor_persona") or "developer"),
            auth_method=str(actor.get("auth_method") or "internal"),
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        return sources_routes._sanitized_500_response(
            exc, message="Cross-project document import failed."
        )
