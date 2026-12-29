# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""M8 AI Self-Learning Feedback & Accountability REST APIs (`/learning/*`).

Exposes governed feedback capture, comment-to-feedback promotion, conflict-checked
approval/review, active learned rules listing, anti-spam rule rating, instant rule
revocation with 3-step HSG purge, and formula-safe JSON/CSV/XLSX attribution ledger
exports with strict `portal:only` (`client`) isolation and sanitized 500 handling.
"""

from __future__ import annotations

import inspect
import logging
import os
import uuid
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core import tenant_manager as _tm_module
from ...core.config import env
from ...core.tenant_manager import _effective_root_branch, tenant_manager

from ...graphify_engine.learning_engine import (
    LearningConflictError,
    LearningNotFoundError,
    LearningPermissionError,
    LearningValidationError,
    MAX_CLIENT_FEEDBACK_LENGTH,
    create_feedback_from_comment,
    export_attribution_csv,
    export_attribution_xlsx,
    get_attribution_report,
    list_feedback,
    list_learned_rules,
    rate_learned_rule,
    review_feedback,
    revoke_learned_rule,
    submit_feedback,
)
from ...graphify_engine.mistake_consolidator import (
    MAX_REPORT_BATCH_SIZE,
    consolidate_project_mistakes,
    get_gateway_error_signals,
    get_project_pitfalls_page,
    ingest_mistake_report,
    list_ai_episodes,
    list_mistake_observations,
)
from ...memory.hsg import restore_quarantined_memory
from ..security_guards import sanitize_download_filename, sanitize_project_slug
from . import auth

logger = logging.getLogger("server.routes.learning")

router = APIRouter(prefix="/learning", tags=["learning"])


# =========================================================================
# Request Models
# =========================================================================


class FeedbackCreateRequest(BaseModel):
    project_id: Optional[str] = None
    source_id: str = "__default__"
    branch: str = "main"
    source_surface: str
    feedback_type: str
    severity: str = "medium"
    doc_key: Optional[str] = None
    doc_version: Optional[str] = None
    unit_index: Optional[int] = None
    requirement_id: Optional[str] = None
    comment_id: Optional[str] = None
    query_text: str = ""
    ai_original_answer: str = ""
    ai_provider_used: Optional[str] = None
    ai_model_used: Optional[str] = None
    source_memory_ids: Optional[List[str]] = None
    user_correction_text: str
    rationale: str = ""
    responsible_owner: Optional[str] = None
    visibility: str = "internal"


class FeedbackFromCommentRequest(BaseModel):
    project_id: Optional[str] = None
    comment_id: str
    feedback_type: str = "domain_rule"
    severity: str = "medium"
    responsible_owner: Optional[str] = None
    rationale: str = ""
    user_correction_text: Optional[str] = None
    query_text: str = ""
    ai_original_answer: str = ""


class FeedbackReviewRequest(BaseModel):
    project_id: Optional[str] = None
    decision: str
    verified_correction: Optional[str] = None
    trigger_pattern: Optional[str] = None
    scope_type: str = "project"
    target_doc_key: Optional[str] = None
    target_doc_version: Optional[str] = None
    target_unit_sha256: Optional[str] = None
    target_persona: Optional[str] = None
    responsible_owner: Optional[str] = None
    visibility: Optional[str] = None
    supersede_rule_ids: Optional[List[str]] = None
    review_notes: str = ""
    dry_run: bool = False


class RuleRateRequest(BaseModel):
    project_id: Optional[str] = None
    outcome: str
    source_surface: str = "learning_hub"
    query_text: str = ""
    notes: str = ""


class RuleRevokeRequest(BaseModel):
    project_id: Optional[str] = None
    reason: str = Field(default="")


class MistakeReportItem(BaseModel):
    report_kind: Optional[
        Literal["pb_test", "pb_review", "pb_security", "mcp_agent", "contradiction"]
    ] = None
    source_id: Optional[str] = None
    branch: Optional[str] = None
    doc_key: Optional[str] = None
    subject: str = Field(default="general", min_length=1, max_length=200)
    facet: str = Field(default="general", min_length=1, max_length=120)
    summary: str = Field(..., min_length=1, max_length=4000)
    method_and_evidence: str = Field(default="", max_length=8000)
    rejected_alternative: str = Field(default="", max_length=4000)
    claim_type: Optional[Literal["agent_claim", "verified_fact"]] = None
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    visibility: Literal["internal", "client_visible"] = "internal"
    source_memory_ids: List[str] = Field(default_factory=list)
    episode_id: Optional[str] = None
    occurred_at: Optional[int] = None


class MistakeReportIngestRequest(BaseModel):
    project_id: Optional[str] = None
    report_kind: Literal[
        "pb_test", "pb_review", "pb_security", "mcp_agent", "contradiction"
    ] = "mcp_agent"
    source_id: str = "__default__"
    branch: str = "main"
    doc_key: Optional[str] = None
    subject: str = Field(default="general", min_length=1, max_length=200)
    facet: str = Field(default="general", min_length=1, max_length=120)
    summary: Optional[str] = Field(default=None, max_length=4000)
    method_and_evidence: str = Field(default="", max_length=8000)
    rejected_alternative: str = Field(default="", max_length=4000)
    claim_type: Optional[Literal["agent_claim", "verified_fact"]] = None
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    visibility: Literal["internal", "client_visible"] = "internal"
    source_memory_ids: List[str] = Field(default_factory=list)
    episode_id: Optional[str] = None
    occurred_at: Optional[int] = None
    items: Optional[List[MistakeReportItem]] = None


class ConsolidateRequest(BaseModel):
    project_id: Optional[str] = None
    source_id: str = "__shared__"
    branch: Optional[str] = None
    batch_size: Optional[int] = Field(default=None, ge=1, le=200)
    use_llm: bool = True


class MemoryRestoreRequest(BaseModel):
    project_id: Optional[str] = None
    source_id: str = "__default__"
    branch: str = "main"
    reason: str = Field(default="manual_restore", max_length=300)


# =========================================================================
# Helpers
# =========================================================================


def _check_read_only() -> None:
    """Raise 403 Forbidden if server is running in Read-Only mode."""
    if (
        os.getenv("PB_READ_ONLY", "false").strip().lower() in ("true", "1", "yes")
        or os.getenv("OM_READ_ONLY", "false").strip().lower() in ("true", "1", "yes")
    ):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _is_portal_client(account: Optional[Dict[str, Any]]) -> bool:
    if not account:
        return False
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    caps = set(account.get("capabilities") or ())
    persona = str(account.get("primary_persona") or "").strip().lower()
    return ("portal:only" in caps) or (persona == "client")


def _require_non_empty_project_id(project_id: Optional[str]) -> str:
    proj = str(project_id or "").strip()
    if not proj:
        raise HTTPException(status_code=400, detail="project_id is required")
    return proj


def _resolve_project_branch(proj: str, branch: Optional[str]) -> str:
    """Resolve an optional request branch via project root-branch metadata."""
    cleaned = str(branch or "").strip()
    if cleaned:
        return cleaned
    resolver = (
        getattr(tenant_manager, "get_project_root_branch", None)
        or getattr(_tm_module, "get_project_root_branch", None)
    )
    if callable(resolver):
        try:
            resolved = str(resolver(proj) or "").strip()
            if resolved:
                return resolved
        except Exception:
            logger.debug(
                "get_project_root_branch failed for %s; falling back to root branch",
                proj,
                exc_info=True,
            )
    return _effective_root_branch() or str(getattr(env, "root_branch", "main") or "main").strip() or "main"


def _validate_item_source_access(
    request: Request,
    account: Optional[Dict[str, Any]],
    proj: str,
    items: Optional[List[MistakeReportItem]],
) -> None:
    """Validate per-item `source_id` overrides against caller `allowed_projects` (SEC-04)."""
    if not account or not items:
        return
    allowed_projects_str = (account.get("allowed_projects") or "*").strip() or "*"
    if allowed_projects_str == "*":
        return
    base_and_branch = proj.split(":", 1)
    for item in items:
        item_src = str(item.source_id or "").strip()
        if not item_src:
            continue
        if len(base_and_branch) == 2:
            base_part = base_and_branch[0].split("@", 1)[0].strip()
            candidate = f"{base_part}@{item_src}:{base_and_branch[1]}"
        else:
            base_part = proj.split("@", 1)[0].strip()
            candidate = f"{base_part}@{item_src}"
        if not auth.is_project_allowed(candidate, allowed_projects_str):
            detail = f"Permission denied: Account is not authorized for project '{candidate}'."
            auth._record_capability_denial(
                account,
                request,
                project_id=proj,
                source_id=item_src,
                reason="project_not_allowed",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)


def _map_learning_exception(exc: Exception, action_label: str) -> Response | HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, (LearningValidationError, ValueError)):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, LearningPermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (LearningNotFoundError, LookupError)):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, LearningConflictError):
        return HTTPException(status_code=409, detail=str(exc))

    correlation_id = uuid.uuid4().hex[:12]
    logger.exception(
        "Unhandled error during %s [correlation_id=%s]",
        action_label,
        correlation_id,
        exc_info=exc,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": f"Internal server error (correlation_id={correlation_id}).",
            "correlation_id": correlation_id,
        },
    )


# =========================================================================
# Routes
# =========================================================================


@router.post("/feedback")
async def create_learning_feedback(req: FeedbackCreateRequest, request: Request):
    """Submit a new AI feedback / correction item (`pending_review`)."""
    try:
        account = auth._require_capability(
            request,
            min_role="reader",
            capability="learning:submit_feedback",
            project_id=req.project_id,
            source_id=req.source_id,
        )
        _check_read_only()
        proj = _require_non_empty_project_id(req.project_id)
        is_client = _is_portal_client(account)

        # Always derive submitter identity from verified auth context, never payload.
        if account:
            submitter_username = str(account.get("username") or "anonymous").strip()
            submitter_persona = (
                str(account.get("primary_persona") or ("client" if is_client else "developer"))
                .strip()
                .lower()
            )
            submitter_role = (
                str(account.get("role") or ("reader" if is_client else "collaborator"))
                .strip()
                .lower()
            )
        else:
            submitter_username = "anonymous"
            submitter_persona = "developer"
            submitter_role = "collaborator"

        eff_visibility = req.visibility
        eff_requirement_id = req.requirement_id
        eff_source_memory_ids = req.source_memory_ids

        if is_client:
            if len(str(req.user_correction_text or "").strip()) > MAX_CLIENT_FEEDBACK_LENGTH:
                raise HTTPException(
                    status_code=400,
                    detail=f"Client feedback user_correction_text exceeds {MAX_CLIENT_FEEDBACK_LENGTH} characters",
                )
            eff_visibility = "client_visible"
            eff_requirement_id = None
            eff_source_memory_ids = []

        fb = submit_feedback(
            proj,
            source_surface=req.source_surface,
            feedback_type=req.feedback_type,
            user_correction_text=req.user_correction_text,
            submitted_by_username=submitter_username,
            submitted_by_persona=submitter_persona,
            submitted_by_role=submitter_role,
            severity=req.severity,
            source_id=req.source_id,
            branch=req.branch,
            doc_key=req.doc_key,
            doc_version=req.doc_version,
            unit_index=req.unit_index,
            requirement_id=eff_requirement_id,
            comment_id=req.comment_id,
            query_text=req.query_text,
            ai_original_answer=req.ai_original_answer,
            ai_provider_used=req.ai_provider_used,
            ai_model_used=req.ai_model_used,
            source_memory_ids=eff_source_memory_ids,
            rationale=req.rationale,
            responsible_owner=req.responsible_owner,
            visibility=eff_visibility,
            is_client=is_client,
        )
        return {"feedback": fb, **fb}
    except Exception as exc:
        mapped = _map_learning_exception(exc, "create_learning_feedback")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.post("/feedback/from-comment")
async def promote_comment_to_learning_feedback(
    req: FeedbackFromCommentRequest, request: Request
):
    """Promote an existing `document_comments` record into `ai_feedback_records` (`collaborator+`)."""
    try:
        account = auth._require_capability(
            request,
            min_role="collaborator",
            capability="learning:submit_feedback",
            project_id=req.project_id,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot promote document comments.",
            )
        _check_read_only()
        proj = _require_non_empty_project_id(req.project_id)

        if account:
            promoter_username = str(account.get("username") or "system").strip()
            promoter_persona = str(account.get("primary_persona") or "developer").strip().lower()
            promoter_role = str(account.get("role") or "collaborator").strip().lower()
        else:
            promoter_username = "system"
            promoter_persona = "developer"
            promoter_role = "collaborator"

        fb = create_feedback_from_comment(
            proj,
            req.comment_id,
            submitted_by_username=promoter_username,
            submitted_by_persona=promoter_persona,
            submitted_by_role=promoter_role,
            feedback_type=req.feedback_type,
            severity=req.severity,
            responsible_owner=req.responsible_owner,
            rationale=req.rationale,
            user_correction_text=req.user_correction_text,
            query_text=req.query_text,
            ai_original_answer=req.ai_original_answer,
        )
        return {"feedback": fb, **fb}
    except Exception as exc:
        mapped = _map_learning_exception(exc, "promote_comment_to_learning_feedback")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.get("/feedback")
async def get_learning_feedback_list(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    submitted_by: Optional[str] = Query(default=None),
    responsible_owner: Optional[str] = Query(default=None),
    doc_key: Optional[str] = Query(default=None),
    feedback_type: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
):
    """List feedback items scoped to `project_id`, enforcing `client_visible` for `portal:only`."""
    try:
        account = auth._require_capability(
            request,
            min_role="reader",
            project_id=project_id,
        )
        proj = _require_non_empty_project_id(project_id)
        is_client = _is_portal_client(account)

        items = list_feedback(
            proj,
            status=status,
            submitted_by=submitted_by,
            responsible_owner=responsible_owner,
            doc_key=doc_key,
            feedback_type=feedback_type,
            client_only=is_client,
            limit=limit,
        )
        return {
            "status": "success",
            "project_id": proj,
            "count": len(items),
            "feedback": items,
            "items": items,
        }
    except Exception as exc:
        mapped = _map_learning_exception(exc, "get_learning_feedback_list")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.post("/feedback/{feedback_id}/review")
async def review_learning_feedback(
    feedback_id: str,
    req: FeedbackReviewRequest,
    request: Request,
):
    """Approve, reject, or request info on a feedback record (`learning:approve`, no seed token)."""
    try:
        account = auth._require_capability(
            request,
            min_role="collaborator",
            capability="learning:approve",
            project_id=req.project_id,
            block_default_seed_token=True,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot review feedback.",
            )
        _check_read_only()
        proj = _require_non_empty_project_id(req.project_id)

        if account:
            reviewer_username = str(account.get("username") or "reviewer").strip()
            reviewer_role = str(account.get("role") or "collaborator").strip().lower()
            reviewer_persona = str(account.get("primary_persona") or "pm").strip().lower()
            has_default_token = bool(account.get("has_default_token"))
        else:
            reviewer_username = "reviewer"
            reviewer_role = "collaborator"
            reviewer_persona = "pm"
            has_default_token = False

        return await review_feedback(
            proj,
            feedback_id,
            decision=req.decision,
            reviewer_username=reviewer_username,
            reviewer_role=reviewer_role,
            reviewer_persona=reviewer_persona,
            verified_correction=req.verified_correction,
            trigger_pattern=req.trigger_pattern,
            scope_type=req.scope_type,
            target_doc_key=req.target_doc_key,
            target_doc_version=req.target_doc_version,
            target_unit_sha256=req.target_unit_sha256,
            target_persona=req.target_persona,
            responsible_owner=req.responsible_owner,
            visibility=req.visibility,
            supersede_rule_ids=req.supersede_rule_ids,
            review_notes=req.review_notes,
            dry_run=req.dry_run,
            prevent_self_approval=True,
            has_default_token=has_default_token,
        )
    except Exception as exc:
        mapped = _map_learning_exception(exc, "review_learning_feedback")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.get("/rules")
async def get_learning_rules(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default="active"),
    doc_key: Optional[str] = Query(default=None),
    contributed_by: Optional[str] = Query(default=None),
    responsible_owner: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
):
    """List learned knowledge rules scoped to `project_id` (`client_visible` + `active` for clients)."""
    try:
        account = auth._require_capability(
            request,
            min_role="reader",
            project_id=project_id,
        )
        proj = _require_non_empty_project_id(project_id)
        is_client = _is_portal_client(account)

        rules = list_learned_rules(
            proj,
            status=status,
            doc_key=doc_key,
            contributed_by=contributed_by,
            responsible_owner=responsible_owner,
            query=q,
            client_only=is_client,
            limit=limit,
        )
        return {
            "status": "success",
            "project_id": proj,
            "count": len(rules),
            "rules": rules,
            "items": rules,
        }
    except Exception as exc:
        mapped = _map_learning_exception(exc, "get_learning_rules")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.post("/rules/{rule_id}/rate")
async def rate_rule_endpoint(
    rule_id: str,
    req: RuleRateRequest,
    request: Request,
):
    """Record a deduplicated per-user effectiveness vote (`collaborator+`, blocked for `client`)."""
    try:
        account = auth._require_capability(
            request,
            min_role="collaborator",
            project_id=req.project_id,
        )
        is_client = _is_portal_client(account)
        if is_client:
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts are not permitted to rate learned rules.",
            )
        _check_read_only()
        proj = _require_non_empty_project_id(req.project_id)
        actor_username = str((account or {}).get("username") or "anonymous").strip()

        return await rate_learned_rule(
            proj,
            rule_id,
            actor_username=actor_username,
            outcome=req.outcome,
            source_surface=req.source_surface,
            query_text=req.query_text,
            notes=req.notes,
            is_client=is_client,
        )
    except Exception as exc:
        mapped = _map_learning_exception(exc, "rate_rule_endpoint")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.post("/rules/{rule_id}/revoke")
async def revoke_rule_endpoint(
    rule_id: str,
    req: RuleRevokeRequest,
    request: Request,
):
    """Immediately revoke a learned rule and run 3-step Full HSG Purge (`learning:approve`, no seed token)."""
    try:
        account = auth._require_capability(
            request,
            min_role="collaborator",
            capability="learning:approve",
            project_id=req.project_id,
            block_default_seed_token=True,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot revoke learned rules.",
            )
        _check_read_only()
        proj = _require_non_empty_project_id(req.project_id)
        reason = str(req.reason or "").strip()
        if not reason:
            raise HTTPException(status_code=400, detail="reason is required")

        if account:
            actor_username = str(account.get("username") or "reviewer").strip()
            actor_role = str(account.get("role") or "collaborator").strip().lower()
            actor_persona = str(account.get("primary_persona") or "pm").strip().lower()
            has_default_token = bool(account.get("has_default_token"))
        else:
            actor_username = "reviewer"
            actor_role = "collaborator"
            actor_persona = "pm"
            has_default_token = False

        return await revoke_learned_rule(
            proj,
            rule_id,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            reason=reason,
            has_default_token=has_default_token,
        )
    except Exception as exc:
        mapped = _map_learning_exception(exc, "revoke_rule_endpoint")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.get("/attribution")
async def get_learning_attribution(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    doc_key: Optional[str] = Query(default=None),
    req_code: Optional[str] = Query(default=None),
    rule_code: Optional[str] = Query(default=None),
    username: Optional[str] = Query(default=None),
    responsible_owner: Optional[str] = Query(default=None),
    format: str = Query(default="json"),
):
    """Query the accountability & attribution ledger (`json | csv | xlsx`), blocked for `portal:only`."""
    try:
        account = auth._require_capability(
            request,
            min_role="reader",
            project_id=project_id,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot access learning attribution.",
            )
        proj = _require_non_empty_project_id(project_id)

        fmt = str(format or "json").strip().lower()
        if fmt not in ("json", "csv", "xlsx"):
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported format '{format}'. Expected one of: json, csv, xlsx",
            )

        rows = get_attribution_report(
            proj,
            doc_key=doc_key,
            req_code=req_code,
            rule_code=rule_code,
            username=username,
            client_only=False,
        )
        if responsible_owner and responsible_owner.strip():
            owner_filter = responsible_owner.strip().lower()
            rows = [
                r
                for r in rows
                if str(r.get("responsible_owner") or "").strip().lower() == owner_filter
            ]

        slug = sanitize_project_slug(proj)
        if fmt == "csv":
            csv_body = export_attribution_csv(rows)
            filename = sanitize_download_filename(f"learning_attribution_{slug}.csv")
            return Response(
                content=csv_body,
                media_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "sandbox",
                },
            )
        if fmt == "xlsx":
            xlsx_bytes = export_attribution_xlsx(rows)
            filename = sanitize_download_filename(f"learning_attribution_{slug}.xlsx")
            return Response(
                content=xlsx_bytes,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "sandbox",
                },
            )

        return {
            "status": "success",
            "project_id": proj,
            "count": len(rows),
            "attribution": rows,
            "rows": rows,
            "items": rows,
        }
    except Exception as exc:
        mapped = _map_learning_exception(exc, "get_learning_attribution")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


# =========================================================================
# M8 v2 Hindsight-Inspired Self-Learning Routes
# =========================================================================


@router.get("/pitfalls-page")
async def get_learning_pitfalls_page(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    source_id: str = Query(default="__shared__"),
    branch: Optional[str] = Query(default=None),
    slug: str = Query(default="pitfalls"),
):
    """Zero-LLM read of `project_living_pages`, strictly enforcing `client_only` for portal accounts."""
    try:
        account = auth._require_capability(
            request,
            min_role="reader",
            project_id=project_id,
        )
        proj = _require_non_empty_project_id(project_id)
        is_client = _is_portal_client(account)
        eff_branch = _resolve_project_branch(proj, branch)
        page = get_project_pitfalls_page(
            proj,
            source_id=source_id,
            branch=eff_branch,
            slug=slug,
            client_only=is_client,
        )
        return {"status": "success", "page": page, **page}
    except Exception as exc:
        mapped = _map_learning_exception(exc, "get_learning_pitfalls_page")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.get("/episodes")
async def get_learning_episodes(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    outcome: Optional[str] = Query(default=None),
    source_surface: Optional[str] = Query(default=None),
    query_hash: Optional[str] = Query(default=None),
    branch: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
):
    """List metadata-only AI execution episodes (`ai_episodes`), blocked for `portal:only` clients."""
    try:
        account = auth._require_capability(
            request,
            min_role="reader",
            project_id=project_id,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot access AI execution episodes.",
            )
        proj = _require_non_empty_project_id(project_id)
        eff_branch = _resolve_project_branch(proj, branch)
        ep_kwargs: Dict[str, Any] = {
            "outcome": outcome,
            "source_surface": source_surface,
            "query_hash": query_hash,
            "limit": limit,
        }
        if "branch" in inspect.signature(list_ai_episodes).parameters:
            ep_kwargs["branch"] = eff_branch
        episodes = list_ai_episodes(proj, **ep_kwargs)
        if (
            "branch" not in ep_kwargs
            and branch is not None
            and str(branch).strip()
            and str(branch).strip().lower() != "all"
        ):
            episodes = [
                ep for ep in episodes if str(ep.get("branch") or "").strip() == eff_branch
            ]
        return {
            "status": "success",
            "project_id": proj,
            "count": len(episodes),
            "episodes": episodes,
            "items": episodes,
        }
    except Exception as exc:
        mapped = _map_learning_exception(exc, "get_learning_episodes")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.get("/observations")
async def get_learning_observations(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    branch: Optional[str] = Query(default=None),
    include_history: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
):
    """List consolidated `mistake_observations` with optional evolution history, blocked for `portal:only`."""
    try:
        account = auth._require_capability(
            request,
            min_role="reader",
            project_id=project_id,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot access mistake observations.",
            )
        proj = _require_non_empty_project_id(project_id)
        eff_branch = _resolve_project_branch(proj, branch)
        observations = list_mistake_observations(
            proj,
            status=status,
            subject=subject,
            severity=severity,
            branch=eff_branch,
            include_history=include_history,
            limit=limit,
        )
        return {
            "status": "success",
            "project_id": proj,
            "count": len(observations),
            "observations": observations,
            "items": observations,
        }
    except Exception as exc:
        mapped = _map_learning_exception(exc, "get_learning_observations")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.post("/consolidate")
async def trigger_learning_consolidation(
    request: Request,
    req: Optional[ConsolidateRequest] = None,
    project_id: Optional[str] = Query(default=None),
):
    """Trigger one mistake consolidation pass (`collaborator+`, `learning:approve`, blocked for `portal:only`)."""
    try:
        eff_project_id = (req.project_id if req and req.project_id else project_id)
        account = auth._require_capability(
            request,
            min_role="collaborator",
            capability="learning:approve",
            project_id=eff_project_id,
            block_default_seed_token=True,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot trigger mistake consolidation.",
            )
        _check_read_only()
        proj = _require_non_empty_project_id(eff_project_id)
        eff_branch = _resolve_project_branch(proj, req.branch if req else None)
        actor_username = str((account or {}).get("username") or "").strip() or None
        result = await consolidate_project_mistakes(
            proj,
            batch_size=req.batch_size if req else None,
            use_llm=req.use_llm if req else True,
            source_id=req.source_id if req else "__shared__",
            branch=eff_branch,
            actor_username=actor_username,
        )
        return {"status": "success", **result}
    except Exception as exc:
        mapped = _map_learning_exception(exc, "trigger_learning_consolidation")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.post("/ingest-report")
async def ingest_learning_mistake_report(
    req: MistakeReportIngestRequest,
    request: Request,
    project_id: Optional[str] = Query(default=None),
):
    """Ingest structured `/pb-test`, `/pb-review`, `/pb-security`, or MCP mistake reports (`source_surface='mcp_tool'`)."""
    try:
        eff_project_id = req.project_id or project_id
        account = auth._require_capability(
            request,
            min_role="collaborator",
            capability="learning:submit_feedback",
            project_id=eff_project_id,
            source_id=req.source_id,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot ingest mistake reports.",
            )
        _check_read_only()
        proj = _require_non_empty_project_id(eff_project_id)
        if req.items is not None and len(req.items) > MAX_REPORT_BATCH_SIZE:
            raise HTTPException(
                status_code=400,
                detail=f"Report batch size {len(req.items)} exceeds maximum allowed ({MAX_REPORT_BATCH_SIZE})",
            )
        _validate_item_source_access(request, account, proj, req.items)

        if account:
            actor_username = str(account.get("username") or "collaborator").strip() or "collaborator"
            actor_persona = str(account.get("primary_persona") or "developer").strip().lower() or "developer"
            actor_role = str(account.get("role") or "collaborator").strip().lower() or "collaborator"
        else:
            actor_username = "collaborator"
            actor_persona = "developer"
            actor_role = "collaborator"

        return ingest_mistake_report(
            proj,
            req.model_dump(),
            actor_username=actor_username,
            actor_persona=actor_persona,
            actor_role=actor_role,
        )
    except Exception as exc:
        mapped = _map_learning_exception(exc, "ingest_learning_mistake_report")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.post("/memories/{memory_id}/restore")
async def restore_learning_quarantined_memory(
    memory_id: str,
    request: Request,
    req: Optional[MemoryRestoreRequest] = None,
    project_id: Optional[str] = Query(default=None),
):
    """Restore a previously quarantined HSG memory (`collaborator+`, `learning:approve`, blocked for `portal:only`)."""
    try:
        eff_project_id = (req.project_id if req and req.project_id else project_id)
        eff_source_id = req.source_id if req else "__default__"
        account = auth._require_capability(
            request,
            min_role="collaborator",
            capability="learning:approve",
            project_id=eff_project_id,
            source_id=eff_source_id,
            block_default_seed_token=True,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot restore quarantined memories.",
            )
        _check_read_only()
        proj = _require_non_empty_project_id(eff_project_id)
        actor_username = str((account or {}).get("username") or "reviewer").strip() or "reviewer"
        result = restore_quarantined_memory(
            proj,
            memory_id,
            actor_username=actor_username,
            reason=req.reason if req else "manual_restore",
            branch=req.branch if req else "main",
            source_id=eff_source_id,
        )
        return {"status": "success", **result}
    except Exception as exc:
        mapped = _map_learning_exception(exc, "restore_learning_quarantined_memory")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc


@router.get("/gateway-errors")
async def get_learning_gateway_errors(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    since_ms: Optional[int] = Query(default=None, ge=0),
):
    """Read-only lookup on `gateway_usage_daily` error signals, blocked for `portal:only` clients."""
    try:
        account = auth._require_capability(
            request,
            min_role="reader",
            project_id=project_id,
        )
        if _is_portal_client(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Client/portal accounts cannot access gateway error signals.",
            )
        proj = _require_non_empty_project_id(project_id)
        signals = get_gateway_error_signals(proj, since_ms=since_ms)
        return {
            "status": "success",
            "project_id": proj,
            "count": len(signals),
            "signals": signals,
            "items": signals,
        }
    except Exception as exc:
        mapped = _map_learning_exception(exc, "get_learning_gateway_errors")
        if isinstance(mapped, Response):
            return mapped
        raise mapped from exc
