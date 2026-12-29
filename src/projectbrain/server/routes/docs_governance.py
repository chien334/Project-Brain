# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Document Governance, Comments, Baselines, Templates, Audit & Notifications REST Routes.

Mounted dynamically by `server.api._include_optional_v31_routers(app)` with no router prefix:
  POST   /sources/documents/{doc_key}/versions/{version}/transition
  GET    /sources/documents/{doc_key}/versions/{version}/comments
  POST   /sources/documents/{doc_key}/versions/{version}/comments
  PATCH  /sources/documents/{doc_key}/comments/{comment_id}
  GET    /sources/documents/{doc_key}/audit
  GET    /dms/audit/verify
  GET    /dms/approval-queue
  GET    /dms/baselines
  POST   /dms/baselines
  GET    /dms/baselines/compare
  POST   /dms/baselines/{baseline_id}/items
  DELETE /dms/baselines/{baseline_id}/items/{doc_key}
  POST   /dms/baselines/{baseline_id}/freeze
  GET    /dms/templates
  POST   /dms/templates
  PUT    /dms/templates
  PUT    /dms/templates/{template_key}
  GET    /dms/governance-policy
  PUT    /dms/governance-policy
  GET    /notifications/feed
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import Any, Dict, List, Optional, Tuple, Union

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core.db import db, q
from ...core.tenant_manager import parse_tenant_spec, tenant_context
from ...core.vector_store import vector_store
from ...graphify_engine.doc_governance import (
    ConflictError as GovConflictError,
    GovernancePermissionError,
    MAX_CLIENT_COMMENT_LENGTH,
    NotFoundError as GovNotFoundError,
    ValidationError as GovValidationError,
    add_baseline_item,
    compare_baselines,
    create_baseline,
    create_comment,
    freeze_baseline,
    get_approval_queue,
    get_governance_policy,
    get_notifications_feed,
    list_audit_logs,
    list_baselines,
    list_comments,
    list_templates,
    remove_baseline_item,
    resolve_comment,
    transition_document_version,
    upsert_governance_policy,
    upsert_template,
    verify_audit_chain,
)
from ...graphify_engine.doc_versioning import (
    ConflictError as VerConflictError,
    activate_document_version,
    get_document_content,
)
from ...memory import hsg as _hsg_mod
from ..security_guards import validate_doc_key, validate_doc_version
from .auth import _client_ip, _require_capability, _user_agent

logger = logging.getLogger("server.routes.docs_governance")

router = APIRouter(tags=["docs-governance"])

_AUDIT_ALLOWED_PERSONAS = frozenset({"admin", "pm", "tech_lead"})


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


def _extract_actor(account: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if account:
        return {
            "username": str(account.get("username") or "system").strip() or "system",
            "role": str(account.get("role") or "collaborator").strip().lower(),
            "persona": str(account.get("primary_persona") or "developer").strip().lower(),
            "auth_method": str(account.get("auth_method") or "internal").strip().lower(),
            "has_default_token": bool(account.get("has_default_token")),
            "credential_id": account.get("credential_id"),
        }
    return {
        "username": "system",
        "role": "system",
        "persona": "developer",
        "auth_method": "internal",
        "has_default_token": False,
        "credential_id": None,
    }


def _parse_scope_spec(
    project_id: str,
    branch: Optional[str] = "main",
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> Tuple[str, str, Optional[str]]:
    raw_proj = (project_id or "default").strip() or "default"
    raw_br = (branch or "").strip()
    arg_src = str(source_id).strip() or None if source_id is not None else None
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=raw_br or "main",
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src
    eff_branch = raw_br if (":" in raw_proj and raw_br and raw_br != "main") else parsed_br
    if (scope or "").strip().lower() == "project_shared":
        eff_source: Optional[str] = "__shared__"
    else:
        eff_source = parsed_src
    return base_proj, eff_branch, eff_source


def _ctx_source_arg(eff_source: Optional[str]) -> Optional[str]:
    if not eff_source or eff_source == "__default__":
        return None
    return eff_source


def _get_graph_store():
    from ...graphify_engine.store import get_graph_store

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


def _require_audit_access(account: Optional[Dict[str, Any]]) -> None:
    """Restrict audit endpoints to `admin`, `pm`, or `tech_lead` (403 for `client` & other personas)."""
    if not account:
        return
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access audit logs.",
        )
    role = (account.get("role") or "").strip().lower()
    persona = (account.get("primary_persona") or "").strip().lower()
    if role == "admin" or persona in _AUDIT_ALLOWED_PERSONAS:
        return
    raise HTTPException(
        status_code=403,
        detail="Permission denied: Audit log access requires admin, pm, or tech_lead persona.",
    )


def _resolve_baseline_tag(project_id: str, baseline_ref: str) -> str:
    """Resolve either a baseline UUID (`bl_...`) or `release_tag` to canonical `release_tag`."""
    ref = str(baseline_ref or "").strip()
    if not ref:
        raise HTTPException(status_code=400, detail="baseline_id or release_tag is required.")
    db.connect()
    row = db.fetchone(
        "SELECT release_tag FROM document_baselines "
        "WHERE project_id = ? AND (id = ? OR release_tag = ?) LIMIT 1",
        (project_id, ref, ref),
    )
    if row and row.get("release_tag"):
        return str(row["release_tag"])
    return ref


async def _purge_version_memories(
    project_id: str,
    source_id: str,
    branch: str,
    doc_key: str,
    version: str,
) -> int:
    """Delete live HSG memories and vectors attached to a superseded or archived document version."""
    ctx_src = _ctx_source_arg(source_id)
    deleted = 0
    with tenant_context(project_id, branch, source_id=ctx_src):
        unit_rows = db.fetchall(
            "SELECT id, memory_ids_json FROM document_units "
            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
            "AND branch=? AND doc_key=? AND version=?",
            (project_id, source_id, branch, doc_key, version),
        )
        mids: List[str] = []
        for u in unit_rows:
            raw_mids = u.get("memory_ids_json")
            if isinstance(raw_mids, str) and raw_mids.strip():
                try:
                    parsed = json.loads(raw_mids)
                    if isinstance(parsed, list):
                        mids.extend(str(m) for m in parsed if m)
                except Exception:
                    pass
            elif isinstance(raw_mids, list):
                mids.extend(str(m) for m in raw_mids if m)
        for mid in mids:
            try:
                await vector_store.deleteVectors(mid)
                q.del_mem(mid)
                deleted += 1
            except Exception:
                continue
        if mids:
            db.execute(
                "UPDATE document_units SET memory_ids_json='[]' "
                "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
                "AND branch=? AND doc_key=? AND version=?",
                (project_id, source_id, branch, doc_key, version),
            )
            db.commit()
    if deleted > 0:
        _hsg_mod.invalidate_query_cache()
    return deleted


def _sync_published_doc_to_graph(
    project_id: str,
    source_id: str,
    branch: str,
    doc_key: str,
    version: str,
    doc_row: Dict[str, Any],
    actor_username: str,
) -> bool:
    """Best-effort sync of a newly published active document into GraphStore."""
    try:
        from ...graphify_engine.extractor import GraphifyExtractor

        content_data = get_document_content(
            project_id=project_id,
            doc_key=doc_key,
            version=version,
            branch=branch,
            source_id=source_id,
            unit_offset=0,
            unit_limit=500,
            format="markdown",
        )
        markdown_content = str(content_data.get("markdown_content") or "")
        if not markdown_content.strip():
            return False

        filename = str(doc_row.get("filename") or f"{doc_key}.md")
        eff_scope = str(doc_row.get("scope") or ("project_shared" if source_id == "__shared__" else "source"))
        eff_role = str(doc_row.get("doc_role") or "general")
        doc_meta: Dict[str, Any] = {
            "source": "publish",
            "filename": filename,
            "project_id": project_id,
            "branch": branch,
            "doc_key": doc_key,
            "doc_version": version,
            "scope": eff_scope,
            "doc_role": eff_role,
            "author": actor_username,
        }
        if source_id and source_id != "__default__":
            doc_meta["source_id"] = source_id

        extractor = GraphifyExtractor()
        delta = extractor.extract_document_graph(
            file_path=filename,
            markdown_content=markdown_content,
            project_id=project_id,
            branch=branch,
            metadata=doc_meta,
        )
        eff_graph_proj = (
            f"{project_id}@{source_id}"
            if (source_id and source_id != "__default__")
            else (f"{project_id}@__shared__" if eff_scope == "project_shared" else project_id)
        )
        store = _get_graph_store()
        try:
            store.sync_branch_delta(
                project_id=eff_graph_proj,
                branch_name=branch,
                delta=delta,
                partial=True,
                synced_files=[filename],
                author=actor_username,
                base_branch=doc_row.get("base_branch"),
            )
        finally:
            store.close()
        return True
    except Exception as exc:
        logger.debug(f"Graph sync on publish skipped for {doc_key}@{version}: {exc}")
        return False


def _remove_archived_doc_from_graph(
    project_id: str,
    source_id: str,
    branch: str,
    doc_row: Dict[str, Any],
    actor_username: str,
) -> None:
    try:
        from ...graphify_engine.models import GraphDelta

        filename = str(doc_row.get("filename") or "")
        if not filename:
            return
        eff_scope = str(doc_row.get("scope") or ("project_shared" if source_id == "__shared__" else "source"))
        eff_graph_proj = (
            f"{project_id}@{source_id}"
            if (source_id and source_id != "__default__")
            else (f"{project_id}@__shared__" if eff_scope == "project_shared" else project_id)
        )
        store = _get_graph_store()
        try:
            store.sync_branch_delta(
                project_id=eff_graph_proj,
                branch_name=branch,
                delta=GraphDelta(project_id=project_id, branch=branch),
                partial=True,
                synced_files=[],
                deleted_files=[filename],
                author=actor_username,
            )
        finally:
            store.close()
    except Exception as exc:
        logger.debug(f"Graph cleanup on archive skipped: {exc}")


# =====================================================================
# Request Models
# =====================================================================


class TransitionDocumentRequest(BaseModel):
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    scope: Optional[str] = None
    expected_state: Optional[Union[str, Dict[str, Any]]] = None
    action: str
    comment: str = ""
    reviewers: Optional[List[str]] = None
    supersedes_doc_keys: Optional[List[str]] = None


class CreateCommentRequest(BaseModel):
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    unit_index: Optional[int] = None
    parent_comment_id: Optional[str] = None
    visibility: str = "internal"
    body: str


class PatchCommentRequest(BaseModel):
    project_id: Optional[str] = None
    status: Optional[str] = None
    resolved: Optional[bool] = None


class CreateBaselineRequest(BaseModel):
    project_id: str = "default"
    release_tag: str
    title: Optional[str] = None
    description: str = ""
    client_summary: str = ""
    branch: str = "main"
    items: Optional[List[Dict[str, Any]]] = None


class AddBaselineItemRequest(BaseModel):
    project_id: str = "default"
    doc_key: str
    version: str
    source_id: str = "__default__"
    branch: str = "main"
    doc_role: Optional[str] = None
    file_sha256: Optional[str] = None
    approval_status: Optional[str] = None


class FreezeBaselineRequest(BaseModel):
    project_id: Optional[str] = None
    target_status: str = "frozen"
    readiness_score: Optional[float] = None
    client_summary: Optional[str] = None


class UpsertTemplateRequest(BaseModel):
    project_id: str = "__global__"
    template_key: str
    title: str
    markdown_template: str
    target_persona: str = "ba"
    doc_role: str = "spec"
    description: str = ""
    variables: Optional[List[str]] = None


class UpdateGovernancePolicyRequest(BaseModel):
    project_id: str = "default"
    require_doc_approval: Optional[bool] = None
    governed_roles: Optional[List[str]] = None
    prevent_self_approval: Optional[bool] = None
    require_learning_approval: Optional[bool] = None
    enforce_doc_acl: Optional[bool] = None


# =====================================================================
# Lifecycle Transitions & Approval Queue
# =====================================================================


@router.post("/sources/documents/{doc_key}/versions/{version}/transition")
async def transition_document(
    doc_key: str,
    version: str,
    req: TransitionDocumentRequest,
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(doc_key)
    validate_doc_version(version)

    act = (req.action or "").strip().lower()
    base_proj, eff_branch, eff_source_id = _parse_scope_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
        scope=req.scope,
    )

    if act in ("approve", "request_changes", "reject", "publish", "archive"):
        account = _require_capability(
            request,
            min_role="collaborator",
            capability="doc:approve",
            project_id=base_proj,
            source_id=eff_source_id,
            block_default_seed_token=True,
        )
    else:
        account = _require_capability(
            request,
            min_role="collaborator",
            capability="doc:write",
            project_id=base_proj,
            source_id=eff_source_id,
        )

    actor = _extract_actor(account)

    try:
        try:
            res = transition_document_version(
                project_id=base_proj,
                doc_key=doc_key,
                version=version,
                action=act,
                branch=eff_branch,
                source_id=eff_source_id,
                expected_state=req.expected_state,
                actor_username=actor["username"],
                actor_role=actor["role"],
                actor_persona=actor["persona"],
                auth_method=actor["auth_method"],
                has_default_token=actor["has_default_token"],
                comment=req.comment,
                reviewers=req.reviewers,
                supersedes_doc_keys=req.supersedes_doc_keys,
                credential_id=actor["credential_id"],
                ip_address=_client_ip(request),
                user_agent=_user_agent(request),
            )
        except GovNotFoundError:
            # Ergonomic fallback: if caller omitted source_id & scope, check `__shared__`
            if eff_source_id is None and req.source_id is None and req.scope is None:
                res = transition_document_version(
                    project_id=base_proj,
                    doc_key=doc_key,
                    version=version,
                    action=act,
                    branch=eff_branch,
                    source_id="__shared__",
                    expected_state=req.expected_state,
                    actor_username=actor["username"],
                    actor_role=actor["role"],
                    actor_persona=actor["persona"],
                    auth_method=actor["auth_method"],
                    has_default_token=actor["has_default_token"],
                    comment=req.comment,
                    reviewers=req.reviewers,
                    supersedes_doc_keys=req.supersedes_doc_keys,
                    credential_id=actor["credential_id"],
                    ip_address=_client_ip(request),
                    user_agent=_user_agent(request),
                )
            else:
                raise

        resolved_source = str(res.get("source_id") or eff_source_id or "__default__")
        doc_row = res.get("document") or {}

        if act == "publish":
            act_res = await activate_document_version(
                project_id=base_proj,
                doc_key=doc_key,
                version=version,
                branch=eff_branch,
                source_id=resolved_source,
                actor_username=actor["username"],
                actor_role=actor["role"],
                actor_persona=actor["persona"],
                auth_method=actor["auth_method"],
                approval_status="approved",
                approved_by=doc_row.get("approved_by") or actor["username"],
                reason=req.comment or f"Published {doc_key}@{version}",
            )
            # Purge any HSG memories left behind by versions superseded during publish
            for sup_ver in res.get("superseded_versions") or []:
                await _purge_version_memories(
                    base_proj, resolved_source, eff_branch, doc_key, str(sup_ver)
                )
            graph_synced = _sync_published_doc_to_graph(
                base_proj, resolved_source, eff_branch, doc_key, version, doc_row, actor["username"]
            )
            res["activation_result"] = act_res
            res["memories_created"] = act_res.get("memories_created", 0)
            res["graphify_synced"] = graph_synced
        elif act == "archive":
            purged = await _purge_version_memories(
                base_proj, resolved_source, eff_branch, doc_key, version
            )
            _remove_archived_doc_from_graph(
                base_proj, resolved_source, eff_branch, doc_row, actor["username"]
            )
            res["deleted_memories"] = purged

        return res
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except (GovConflictError, VerConflictError) as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except (GovNotFoundError, KeyError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except (GovValidationError, ValueError) as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to transition document version.")


@router.get("/dms/approval-queue")
async def list_approval_queue(
    project_id: str = "default",
    branch: str = "main",
    source_id: Optional[str] = None,
    doc_roles: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    request: Request = None,
):
    base_proj, eff_branch, eff_source_id = _parse_scope_spec(
        project_id, branch=branch, source_id=source_id
    )
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access approval queues.",
        )

    roles_list = (
        [r.strip() for r in doc_roles.split(",") if r.strip()]
        if doc_roles
        else None
    )
    try:
        items = get_approval_queue(
            base_proj,
            branch=eff_branch,
            source_id=eff_source_id,
            doc_roles=roles_list,
            limit=limit,
        )
        return {
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": eff_source_id,
            "total": len(items),
            "items": items,
        }
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to fetch approval queue.")


# =====================================================================
# Unit-Level Comments (Strict `internal` vs `client_visible` Isolation)
# =====================================================================


@router.get("/sources/documents/{doc_key}/versions/{version}/comments")
async def get_document_comments(
    doc_key: str,
    version: str,
    project_id: str = "default",
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    unit_index: Optional[int] = None,
    status: Optional[str] = None,
    visibility: Optional[str] = None,
    limit: int = Query(200, ge=1, le=1000),
    request: Request = None,
):
    validate_doc_key(doc_key)
    validate_doc_version(version)

    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    base_proj, parsed_src, _ = parse_tenant_spec(
        project_id or "default",
        default_branch=branch or "main",
        default_source=eff_source_id,
    )
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source_id or parsed_src,
    )
    is_client = _is_client_account(account)

    try:
        # For client accounts, ensure the target document version is active & approved if present
        if is_client:
            try:
                get_document_content(
                    project_id=base_proj,
                    doc_key=doc_key,
                    version=version,
                    branch=branch or "main",
                    source_id=eff_source_id,
                    unit_offset=0,
                    unit_limit=1,
                    format="units",
                    approved_only=True,
                )
            except PermissionError as pe:
                raise HTTPException(status_code=403, detail=str(pe))
            except KeyError:
                pass

        comments = list_comments(
            project_id=base_proj,
            doc_key=doc_key,
            version=version,
            source_id=eff_source_id,
            branch=branch,
            unit_index=unit_index,
            status=status,
            visibility=None if is_client else visibility,
            client_only=is_client,
            limit=limit,
        )
        return {
            "project_id": base_proj,
            "doc_key": doc_key,
            "version": version,
            "total": len(comments),
            "comments": comments,
        }
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to list document comments.")


@router.post("/sources/documents/{doc_key}/versions/{version}/comments")
async def post_document_comment(
    doc_key: str,
    version: str,
    req: CreateCommentRequest,
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(doc_key)
    validate_doc_version(version)

    base_proj, eff_branch, eff_source_id = _parse_scope_spec(
        req.project_id, branch=req.branch, source_id=req.source_id
    )
    account = _require_capability(
        request,
        min_role="reader",
        capability="doc:comment",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    is_client = _is_client_account(account)
    actor = _extract_actor(account)

    if len(req.body or "") > MAX_CLIENT_COMMENT_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Comment body exceeds {MAX_CLIENT_COMMENT_LENGTH} characters.",
        )

    try:
        comment = create_comment(
            project_id=base_proj,
            doc_key=doc_key,
            version=version,
            body=req.body,
            source_id=eff_source_id or "__default__",
            branch=eff_branch,
            unit_index=req.unit_index,
            visibility="client_visible" if is_client else req.visibility,
            parent_comment_id=req.parent_comment_id,
            author_username=actor["username"],
            author_persona=actor["persona"],
            actor_role=actor["role"],
            auth_method=actor["auth_method"],
            is_client=is_client,
        )
        return {"status": "created", "comment": comment}
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovNotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to create document comment.")


@router.patch("/sources/documents/{doc_key}/comments/{comment_id}")
async def patch_document_comment(
    doc_key: str,
    comment_id: str,
    req: PatchCommentRequest,
    project_id: Optional[str] = None,
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(doc_key)

    raw_proj = (req.project_id or project_id or "").strip()
    if not raw_proj:
        raise HTTPException(status_code=400, detail="project_id is required.")
    base_proj = parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:comment",
        project_id=base_proj,
    )
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot modify comment status.",
        )
    actor = _extract_actor(account)

    if req.status is not None:
        st = req.status.strip().lower()
        if st == "resolved":
            resolved_flag = True
        elif st == "open":
            resolved_flag = False
        else:
            raise HTTPException(
                status_code=400,
                detail="Invalid comment status: must be 'open' or 'resolved'.",
            )
    elif req.resolved is not None:
        resolved_flag = bool(req.resolved)
    else:
        resolved_flag = True

    try:
        updated = resolve_comment(
            project_id=base_proj,
            comment_id=comment_id,
            resolved=resolved_flag,
            actor_username=actor["username"],
            actor_role=actor["role"],
            actor_persona=actor["persona"],
            auth_method=actor["auth_method"],
        )
        return {"status": "updated", "comment": updated}
    except GovNotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to update comment status.")


# =====================================================================
# Hash-Chained Audit Log & Integrity Verification
# =====================================================================


@router.get("/sources/documents/{doc_key}/audit")
async def get_document_audit(
    doc_key: str,
    project_id: str = "default",
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
    limit: int = Query(50, ge=1, le=1000),
    request: Request = None,
):
    validate_doc_key(doc_key)
    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    base_proj, parsed_src, _ = parse_tenant_spec(
        project_id or "default",
        default_branch=branch or "main",
        default_source=eff_source_id,
    )
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source_id or parsed_src,
    )
    _require_audit_access(account)

    try:
        logs = list_audit_logs(
            project_id=base_proj,
            entity_key=doc_key,
            source_id=eff_source_id,
            branch=branch,
            limit=limit,
        )
        chain = verify_audit_chain(base_proj)
        return {
            "project_id": base_proj,
            "doc_key": doc_key,
            "chain_valid": bool(chain["valid"]),
            "total_entries": chain["total_entries"],
            "broken_at_id": chain["broken_at_id"],
            "logs": logs,
        }
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to retrieve document audit logs.")


@router.get("/dms/audit/verify")
async def verify_project_audit_chain(
    project_id: str = Query(..., min_length=1),
    request: Request = None,
):
    base_proj = parse_tenant_spec(project_id)[0]
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    _require_audit_access(account)

    try:
        chain = verify_audit_chain(base_proj)
        return {
            "project_id": base_proj,
            "chain_valid": bool(chain["valid"]),
            **chain,
        }
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to verify audit chain.")


# =====================================================================
# Release Baselines & CR Scope Creep Compare
# =====================================================================


@router.get("/dms/baselines")
async def get_baselines(
    project_id: str = "default",
    status: Optional[str] = None,
    branch: Optional[str] = None,
    include_items: bool = True,
    request: Request = None,
):
    base_proj = parse_tenant_spec(project_id or "default")[0]
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access internal baselines.",
        )

    try:
        baselines = list_baselines(
            base_proj,
            status=status,
            branch=branch,
            include_items=include_items,
        )
        return {
            "project_id": base_proj,
            "total": len(baselines),
            "baselines": baselines,
        }
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to list release baselines.")


@router.post("/dms/baselines")
async def post_baseline(
    req: CreateBaselineRequest,
    request: Request = None,
):
    _check_read_only()
    base_proj = parse_tenant_spec(req.project_id or "default")[0]
    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:baseline",
        project_id=base_proj,
    )
    actor = _extract_actor(account)

    if req.items:
        for item in req.items:
            if item.get("doc_key"):
                validate_doc_key(str(item["doc_key"]))
            if item.get("version"):
                validate_doc_version(str(item["version"]))

    try:
        baseline = create_baseline(
            project_id=base_proj,
            release_tag=req.release_tag,
            title=req.title,
            description=req.description,
            client_summary=req.client_summary,
            branch=req.branch,
            items=req.items,
            actor_username=actor["username"],
            actor_role=actor["role"],
            actor_persona=actor["persona"],
            auth_method=actor["auth_method"],
        )
        return {
            "status": "created",
            "baseline": baseline,
            "items": baseline.get("items", []),
        }
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except GovNotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to create release baseline.")


# Registered BEFORE `/dms/baselines/{baseline_id}/...` so literal path matches first.
@router.get("/dms/baselines/compare")
async def compare_release_baselines(
    base_tag: str = Query(..., min_length=1),
    target_tag: str = Query(..., min_length=1),
    project_id: str = "default",
    request: Request = None,
):
    base_proj = parse_tenant_spec(project_id or "default")[0]
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot compare internal baselines.",
        )

    try:
        return compare_baselines(base_proj, base_tag, target_tag)
    except GovNotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to compare baselines.")


@router.post("/dms/baselines/{baseline_id}/items")
async def post_baseline_item(
    baseline_id: str,
    req: AddBaselineItemRequest,
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(req.doc_key)
    validate_doc_version(req.version)

    base_proj = parse_tenant_spec(req.project_id or "default")[0]
    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:baseline",
        project_id=base_proj,
    )
    actor = _extract_actor(account)

    try:
        release_tag = _resolve_baseline_tag(base_proj, baseline_id)
        item = add_baseline_item(
            project_id=base_proj,
            release_tag=release_tag,
            doc_key=req.doc_key,
            version=req.version,
            source_id=req.source_id,
            branch=req.branch,
            doc_role=req.doc_role,
            file_sha256=req.file_sha256,
            approval_status=req.approval_status,
            actor_username=actor["username"],
            actor_role=actor["role"],
            actor_persona=actor["persona"],
            auth_method=actor["auth_method"],
        )
        return {
            "status": "added",
            "baseline_id": baseline_id,
            "release_tag": release_tag,
            "item": item,
        }
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except GovNotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to add baseline item.")


@router.delete("/dms/baselines/{baseline_id}/items/{doc_key}")
async def delete_baseline_item(
    baseline_id: str,
    doc_key: str,
    project_id: str = "default",
    source_id: str = "__default__",
    branch: str = "main",
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(doc_key)

    base_proj = parse_tenant_spec(project_id or "default")[0]
    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:baseline",
        project_id=base_proj,
    )
    actor = _extract_actor(account)

    try:
        release_tag = _resolve_baseline_tag(base_proj, baseline_id)
        return remove_baseline_item(
            project_id=base_proj,
            release_tag=release_tag,
            doc_key=doc_key,
            source_id=source_id,
            branch=branch,
            actor_username=actor["username"],
            actor_role=actor["role"],
            actor_persona=actor["persona"],
            auth_method=actor["auth_method"],
        )
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except GovNotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to remove baseline item.")


@router.post("/dms/baselines/{baseline_id}/freeze")
async def post_freeze_baseline(
    baseline_id: str,
    req: Optional[FreezeBaselineRequest] = None,
    project_id: str = "default",
    request: Request = None,
):
    _check_read_only()
    eff_proj_in = (req.project_id if req and req.project_id else project_id) or "default"
    base_proj = parse_tenant_spec(eff_proj_in)[0]

    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:baseline",
        project_id=base_proj,
        block_default_seed_token=True,
    )
    actor = _extract_actor(account)

    try:
        release_tag = _resolve_baseline_tag(base_proj, baseline_id)
        baseline = freeze_baseline(
            project_id=base_proj,
            release_tag=release_tag,
            target_status=(req.target_status if req else "frozen"),
            readiness_score=(req.readiness_score if req else None),
            client_summary=(req.client_summary if req else None),
            actor_username=actor["username"],
            actor_role=actor["role"],
            actor_persona=actor["persona"],
            auth_method=actor["auth_method"],
            has_default_token=actor["has_default_token"],
        )
        return {
            "status": baseline.get("status", "frozen"),
            "baseline": baseline,
            "items": baseline.get("items", []),
        }
    except GovernancePermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except GovConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except GovNotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to freeze baseline.")


# =====================================================================
# Document Templates (Master DB `__global__` + Project Overrides)
# =====================================================================

_TEMPLATE_COMPAT_SENSITIVE_KEYS = (
    "file_storage_key",
    "file_path",
    "blob_path",
    "storage_path",
    "abs_path",
)


def _enrich_template_compat(item: Dict[str, Any]) -> Dict[str, Any]:
    """Enrich legacy `/dms/templates` rows with Template Hub v2 typed metadata.

    Preserves all existing keys verbatim while stripping `file_storage_key` and
    any raw host filesystem paths.
    """
    enriched = dict(item)
    for key in _TEMPLATE_COMPAT_SENSITIVE_KEYS:
        enriched.pop(key, None)

    raw_fmt = str(enriched.get("format_type") or "markdown").strip().lower().lstrip(".")
    enriched["format_type"] = "markdown" if raw_fmt in ("", "md") else raw_fmt

    raw_cat = str(
        enriched.get("category") or enriched.get("target_persona") or "general"
    ).strip().lower()
    enriched["category"] = "qc" if raw_cat == "tester" else (raw_cat or "general")

    raw_default = enriched.get("is_default")
    try:
        enriched["is_default"] = bool(int(raw_default or 0))
    except (TypeError, ValueError):
        enriched["is_default"] = bool(raw_default)

    raw_active = enriched.get("is_active")
    if raw_active is None:
        enriched["is_active"] = True
    else:
        try:
            enriched["is_active"] = bool(int(raw_active))
        except (TypeError, ValueError):
            enriched["is_active"] = bool(raw_active)

    raw_ver = enriched.get("version")
    try:
        enriched["version"] = int(raw_ver) if raw_ver not in (None, "") else 1
    except (TypeError, ValueError):
        enriched["version"] = 1

    raw_schema = enriched.get("schema_json")
    if isinstance(raw_schema, dict):
        enriched["schema_json"] = dict(raw_schema)
    elif isinstance(raw_schema, str) and raw_schema.strip():
        try:
            parsed_schema = json.loads(raw_schema)
            enriched["schema_json"] = parsed_schema if isinstance(parsed_schema, dict) else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            enriched["schema_json"] = {}
    else:
        enriched["schema_json"] = {}

    raw_tags = enriched.get("tags")
    if not isinstance(raw_tags, list):
        raw_tags_json = enriched.get("tags_json")
        if isinstance(raw_tags_json, list):
            raw_tags = raw_tags_json
        elif isinstance(raw_tags_json, str) and raw_tags_json.strip():
            try:
                parsed_tags = json.loads(raw_tags_json)
                raw_tags = parsed_tags if isinstance(parsed_tags, list) else []
            except (TypeError, ValueError, json.JSONDecodeError):
                raw_tags = []
        else:
            raw_tags = []
    enriched["tags"] = [str(t).strip() for t in raw_tags if str(t).strip()]

    raw_orig = str(enriched.get("original_filename") or "").strip()
    enriched["original_filename"] = (
        os.path.basename(raw_orig.replace("\\", "/")) if raw_orig else ""
    )

    raw_size = enriched.get("file_size_bytes")
    try:
        enriched["file_size_bytes"] = int(raw_size) if raw_size not in (None, "") else 0
    except (TypeError, ValueError):
        enriched["file_size_bytes"] = 0

    return enriched


@router.get("/dms/templates")
async def get_templates(
    project_id: Optional[str] = None,
    doc_role: Optional[str] = None,
    target_persona: Optional[str] = None,
    include_overridden_globals: bool = False,
    request: Request = None,
):
    scope_proj = (
        parse_tenant_spec(project_id)[0]
        if (project_id and project_id.strip() and project_id.strip() != "__global__")
        else None
    )
    account = _require_capability(
        request,
        min_role="reader",
        project_id=scope_proj,
    )
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access internal templates.",
        )

    try:
        templates = list_templates(
            project_id=project_id,
            doc_role=doc_role,
            target_persona=target_persona,
            include_overridden_globals=include_overridden_globals,
        )
        enriched_templates = [_enrich_template_compat(t) for t in templates]
        return {
            "project_id": project_id or "__global__",
            "total": len(enriched_templates),
            "templates": enriched_templates,
        }
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to list document templates.")


_RESTRICTED_TEMPLATE_WRITE_ROLES = frozenset(
    {"client", "auditor", "trainee", "kb_reader", "doc_reader"}
)
_RESTRICTED_TEMPLATE_WRITE_PERSONAS = frozenset({"client", "auditor", "trainee"})
_RESTRICTED_TEMPLATE_WRITE_MEMBERSHIPS = frozenset({"kb_reader", "doc_reader"})
_ADMIN_TEMPLATE_ROLES = frozenset({"admin", "superadmin", "owner", "system_admin"})


def _handle_upsert_template(
    req: UpsertTemplateRequest,
    request: Optional[Request],
    override_template_key: Optional[str] = None,
) -> Dict[str, Any]:
    _check_read_only()
    raw_proj = (req.project_id or "__global__").strip() or "__global__"
    is_global = raw_proj == "__global__"
    scope_proj = None if is_global else parse_tenant_spec(raw_proj)[0]

    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=scope_proj,
    )
    is_admin = False
    if account is not None:
        role = str(account.get("role") or "").strip().lower()
        caps = set(account.get("capabilities") or [])
        persona = str(account.get("primary_persona") or "").strip().lower()
        membership = str(account.get("project_membership_role") or "").strip().lower()
        is_admin = role in _ADMIN_TEMPLATE_ROLES
        if not is_admin:
            if (
                "portal:only" in caps
                or role in _RESTRICTED_TEMPLATE_WRITE_ROLES
                or persona in _RESTRICTED_TEMPLATE_WRITE_PERSONAS
                or membership in _RESTRICTED_TEMPLATE_WRITE_MEMBERSHIPS
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Permission denied: Restricted or read-only accounts cannot modify document templates.",
                )
            if is_global:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "global_template_admin_only",
                        "message": "Only administrators can create or modify global templates.",
                    },
                )

    actor = _extract_actor(account)
    tkey = (override_template_key or req.template_key or "").strip()
    target_proj = "__global__" if is_global else scope_proj  # type: ignore[assignment]
    if tkey and not is_admin:
        db.connect()
        existing_tpl = db.fetchone(
            "SELECT is_builtin FROM document_templates WHERE project_id = ? AND template_key = ?",
            (target_proj, tkey.lower()),
        )
        if existing_tpl and bool(int(existing_tpl.get("is_builtin") or 0)):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "builtin_template_protected",
                    "message": "Built-in template cannot be modified by non-admin users.",
                },
            )

    tpl = upsert_template(
        project_id=target_proj,
        template_key=tkey,
        title=req.title,
        markdown_template=req.markdown_template,
        target_persona=req.target_persona,
        doc_role=req.doc_role,
        description=req.description,
        variables=req.variables,
        actor_username=actor["username"],
        actor_role=actor["role"],
        actor_persona=actor["persona"],
        auth_method=actor["auth_method"],
    )
    return {"status": "saved", "template": tpl}


@router.post("/dms/templates")
async def post_template(req: UpsertTemplateRequest, request: Request = None):
    try:
        return _handle_upsert_template(req, request)
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to save document template.")


@router.put("/dms/templates")
async def put_template(req: UpsertTemplateRequest, request: Request = None):
    try:
        return _handle_upsert_template(req, request)
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to update document template.")


@router.put("/dms/templates/{template_key}")
async def put_template_by_key(
    template_key: str,
    req: UpsertTemplateRequest,
    request: Request = None,
):
    try:
        return _handle_upsert_template(req, request, override_template_key=template_key)
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to update document template.")


# =====================================================================
# Governance Policy (Master DB `project_governance_policies`)
# =====================================================================


@router.get("/dms/governance-policy")
async def get_project_governance_policy(
    project_id: str = "default",
    request: Request = None,
):
    base_proj = parse_tenant_spec(project_id or "default")[0]
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access governance policy.",
        )

    try:
        policy = get_governance_policy(base_proj)
        return {"project_id": base_proj, "policy": policy}
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to fetch governance policy.")


@router.put("/dms/governance-policy")
async def put_project_governance_policy(
    req: UpdateGovernancePolicyRequest,
    request: Request = None,
):
    _check_read_only()
    base_proj = parse_tenant_spec(req.project_id or "default")[0]
    account = _require_capability(
        request,
        min_role="collaborator",
        project_id=base_proj,
    )
    if account:
        role = (account.get("role") or "").strip().lower()
        persona = (account.get("primary_persona") or "").strip().lower()
        if role != "admin" and persona != "pm":
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Updating governance policy requires admin role or pm persona.",
            )

    actor = _extract_actor(account)
    try:
        policy = upsert_governance_policy(
            base_proj,
            require_doc_approval=req.require_doc_approval,
            governed_roles=req.governed_roles,
            prevent_self_approval=req.prevent_self_approval,
            require_learning_approval=req.require_learning_approval,
            enforce_doc_acl=req.enforce_doc_acl,
            actor_username=actor["username"],
            actor_role=actor["role"],
            actor_persona=actor["persona"],
            auth_method=actor["auth_method"],
        )
        return {"status": "updated", "project_id": base_proj, "policy": policy}
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to update governance policy.")


# =====================================================================
# Governance Notifications Feed
# =====================================================================


@router.get("/notifications/feed")
async def get_governance_notifications(
    project_id: str = "default",
    unread_only: bool = False,
    limit: int = Query(30, ge=1, le=200),
    request: Request = None,
):
    base_proj = parse_tenant_spec(project_id or "default")[0]
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
    )
    is_client = _is_client_account(account)
    actor_username = str(account.get("username")) if account and account.get("username") else None

    try:
        feed = get_notifications_feed(
            project_id=base_proj,
            actor_username=actor_username,
            client_only=is_client,
            limit=limit,
        )
        feed["unread_only"] = unread_only
        return feed
    except GovValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to fetch notifications feed.")
