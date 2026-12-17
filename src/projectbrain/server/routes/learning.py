"""M8 AI Self-Learning Feedback & Accountability REST APIs (`/learning/*`).

Exposes governed feedback capture, comment-to-feedback promotion, conflict-checked
approval/review, active learned rules listing, anti-spam rule rating, instant rule
revocation with 3-step HSG purge, and formula-safe JSON/CSV/XLSX attribution ledger
exports with strict `portal:only` (`client`) isolation and sanitized 500 handling.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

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


# =========================================================================
# Helpers
# =========================================================================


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


def _map_learning_exception(exc: Exception, action_label: str) -> Response | HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, LearningValidationError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, LearningPermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, LearningNotFoundError):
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
