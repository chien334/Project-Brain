# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""M4 BA Requirements, Continuity, Interactive RTM & Document Impact REST Routes (v3.1.0).

Exposes:
- GET/POST /ba/requirements
- GET/PATCH/DELETE /ba/requirements/{req_id}
- GET /ba/requirements/{req_id}/revisions
- POST /ba/requirements/{req_id}/reanchor
- POST /ba/requirements/{req_id}/links
- POST /ba/requirements/extract-from-doc
- GET /ba/rtm
- GET /ba/rtm/export.xlsx
- GET /sources/documents/{doc_key}/impact
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ...graphify_engine import ba_rtm, doc_scope_engine, template_hub
from ...graphify_engine.doc_versioning import list_document_versions
from ..security_guards import (
    sanitize_download_filename,
    sanitize_project_slug,
    validate_doc_key,
    validate_doc_version,
)
from .auth import _record_capability_denial, _require_capability

logger = logging.getLogger("server.routes.ba")

router = APIRouter(tags=["ba"])

_BA_EXTRACT_JOBS_MAX = 200
_BA_EXTRACT_JOBS_LOCK = threading.Lock()
_BA_EXTRACT_JOBS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_BA_EXTRACT_JOB_TASKS: Set[asyncio.Task[Any]] = set()
_TERMINAL_JOB_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


def _prune_ba_extract_jobs_locked() -> None:
    while len(_BA_EXTRACT_JOBS) > _BA_EXTRACT_JOBS_MAX:
        evict_key: Optional[str] = None
        for k, v in _BA_EXTRACT_JOBS.items():
            if v.get("status") in _TERMINAL_JOB_STATUSES:
                evict_key = k
                break
        if evict_key is None:
            evict_key = next(iter(_BA_EXTRACT_JOBS))
        _BA_EXTRACT_JOBS.pop(evict_key, None)


def _serialize_ba_extract_job(
    job: Dict[str, Any],
    *,
    include_result: bool = False,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "job_id": job["job_id"],
        "project_id": job["project_id"],
        "branch": job["branch"],
        "source_id": job["source_id"],
        "doc_key": job["doc_key"],
        "doc_version": job["doc_version"],
        "extraction_mode": job["extraction_mode"],
        "status": job["status"],
        "progress": job["progress"],
        "phase": job["phase"],
        "message": job["message"],
        "created_by": job["created_by"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "error": job["error"],
    }
    if include_result and job["status"] == "completed":
        out["result"] = job.get("result")
    return out


def _create_ba_extract_job(
    *,
    project_id: str,
    branch: str,
    source_id: Optional[str],
    doc_key: str,
    doc_version: str,
    extraction_mode: str,
    created_by: str,
) -> Dict[str, Any]:
    job_id = f"baej_{uuid.uuid4().hex}"
    now_ms = int(time.time() * 1000)
    job: Dict[str, Any] = {
        "job_id": job_id,
        "project_id": project_id,
        "branch": branch,
        "source_id": source_id,
        "doc_key": doc_key,
        "doc_version": doc_version,
        "extraction_mode": extraction_mode,
        "status": "queued",
        "progress": 0,
        "phase": "queued",
        "message": "Extraction queued in background.",
        "created_by": created_by,
        "created_at": now_ms,
        "updated_at": now_ms,
        "result": None,
        "error": None,
        "cancel_event": threading.Event(),
    }
    with _BA_EXTRACT_JOBS_LOCK:
        _BA_EXTRACT_JOBS[job_id] = job
        _BA_EXTRACT_JOBS.move_to_end(job_id)
        _prune_ba_extract_jobs_locked()
    return job


def _update_ba_extract_job(job_id: str, **updates: Any) -> None:
    now_ms = int(time.time() * 1000)
    with _BA_EXTRACT_JOBS_LOCK:
        job = _BA_EXTRACT_JOBS.get(job_id)
        if job is None:
            return
        cur_status = str(job.get("status") or "")
        next_status = updates.get("status")
        if cur_status in _TERMINAL_JOB_STATUSES:
            return
        if cur_status in ("cancelling", "cancelled") and next_status in ("queued", "running"):
            updates.pop("status", None)
        if cur_status == "cancelling" and next_status is None:
            updates.pop("phase", None)
            updates.pop("message", None)
        job.update(updates)
        job["updated_at"] = now_ms
        _BA_EXTRACT_JOBS.move_to_end(job_id)


# ---------------------------------------------------------------------------
# Helpers & Security / Error Boundaries
# ---------------------------------------------------------------------------


def _check_read_only() -> None:
    if (
        os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes")
        or os.getenv("OM_READ_ONLY", "false").lower() in ("true", "1", "yes")
    ):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _normalize_project_id(raw_project_id: Optional[str]) -> str:
    cleaned = str(raw_project_id or "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="project_id is required")
    return cleaned


def _authorize_ba(
    request: Request,
    *,
    min_role: str = "reader",
    capability: Optional[str] = None,
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    account = _require_capability(
        request,
        min_role=min_role,
        capability=capability,
        project_id=project_id,
        source_id=source_id,
    )
    if account is not None:
        role = str(account.get("role") or "").strip().lower()
        caps = set(account.get("capabilities") or ())
        persona = str(account.get("primary_persona") or "").strip().lower()
        if role != "admin" and ("portal:only" in caps or persona == "client"):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Endpoint is not permitted for portal:only client accounts.",
            )
    return account


def _is_approved_only_account(account: Optional[Dict[str, Any]]) -> bool:
    """Return True when caller may only access approved active document versions (client/trainee)."""
    if not account:
        return False
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    caps = set(account.get("capabilities") or ())
    persona = str(account.get("primary_persona") or "").strip().lower()
    return ("portal:only" in caps) or persona in ("client", "trainee")


def _enforce_ba_doc_acl(
    *,
    project_id: str,
    doc_key: str,
    account: Optional[Dict[str, Any]],
    branch: str = "main",
    source_id: Optional[str] = None,
) -> None:
    """Enforce M9 Document ACL (`doc_scope_engine.is_doc_authorized`) when authenticated."""
    if account is None:
        return
    username = str(account.get("username") or "anonymous").strip() or "anonymous"
    role = str(account.get("role") or "collaborator").strip().lower() or "collaborator"
    persona = str(account.get("primary_persona") or "ba").strip().lower() or "ba"
    eff_branch = (branch or "main").strip() or "main"
    approved_only = _is_approved_only_account(account)
    if not doc_scope_engine.is_doc_authorized(
        project_id,
        doc_key,
        username=username,
        role=role,
        persona=persona,
        branch=eff_branch,
        source_id=source_id,
        approved_only=approved_only,
    ):
        raise HTTPException(
            status_code=403,
            detail=f"Permission denied: document '{doc_key}' is restricted by M9 document ACL.",
        )


def _actor_kwargs(account: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if not account:
        return {
            "actor_username": "system",
            "actor_role": "collaborator",
            "actor_persona": "ba",
            "auth_method": "internal",
        }
    return {
        "actor_username": str(account.get("username") or "system"),
        "actor_role": str(account.get("role") or "collaborator"),
        "actor_persona": str(account.get("primary_persona") or "ba"),
        "auth_method": str(account.get("auth_method") or "account_token"),
    }


def _sanitized_error_response(exc: Exception, operation: str) -> Response:
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, ba_rtm.ValidationError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, ba_rtm.GovernancePermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, ba_rtm.NotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ba_rtm.ConflictError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    correlation_id = uuid.uuid4().hex[:12]
    logger.exception(
        "Unhandled BA route error [correlation_id=%s] during %s",
        correlation_id,
        operation,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error.",
            "correlation_id": correlation_id,
        },
    )


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class CreateRequirementRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    req_code: Optional[str] = None
    title: str = ""
    description: str = ""
    branch: str = "main"
    source_id: str = "__shared__"
    doc_key: Optional[str] = None
    doc_version: Optional[str] = None
    unit_index: Optional[int] = None
    unit_sha256: Optional[str] = None
    gherkin_ac: str = ""
    req_type: str = "functional"
    priority: str = "P1"
    status: str = "draft"
    parent_req_id: Optional[str] = None
    superseded_by: Optional[str] = None
    owner: Optional[str] = None
    tags: Optional[List[str]] = None
    change_reason: str = "Initial creation"


class UpdateRequirementRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: Optional[str] = None
    req_code: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    gherkin_ac: Optional[str] = None
    req_type: Optional[str] = None
    priority: Optional[str] = None
    status: Optional[str] = None
    source_id: Optional[str] = None
    doc_key: Optional[str] = None
    doc_version: Optional[str] = None
    unit_index: Optional[int] = None
    unit_sha256: Optional[str] = None
    parent_req_id: Optional[str] = None
    superseded_by: Optional[str] = None
    owner: Optional[str] = None
    tags: Optional[List[str]] = None
    change_reason: str = "Updated requirement"


class ReanchorRequirementRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: Optional[str] = None
    new_doc_version: Optional[str] = None
    doc_version: Optional[str] = None
    new_unit_index: Optional[int] = None
    unit_index: Optional[int] = None
    new_unit_sha256: Optional[str] = None
    unit_sha256: Optional[str] = None
    superseded_by: Optional[str] = None
    new_doc_key: Optional[str] = None
    doc_key: Optional[str] = None
    new_source_id: Optional[str] = None
    source_id: Optional[str] = None
    change_reason: str = "Re-anchored to updated document version"


class LinkRequirementRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: Optional[str] = None
    target_type: str = Field(..., min_length=1)
    target_ref: str = Field(..., min_length=1)
    target_source_id: str = "__default__"
    target_branch: str = "main"
    link_confidence: float = 1.0
    confidence: Optional[float] = None
    target_label: str = ""
    link_origin: str = "manual"
    verification_status: str = "unverified"
    metadata: Optional[Dict[str, Any]] = None


class ExtractFromDocRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    doc_key: str = Field(..., min_length=1)
    version: Optional[str] = None
    doc_version: Optional[str] = None
    branch: str = "main"
    source_id: Optional[str] = None
    extraction_mode: str = Field(default="auto")
    max_units: int = Field(default=25, ge=1, le=100)
    unit_offset: int = Field(default=0, ge=0)
    background: bool = False


class AutoLinkRTMRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: Optional[str] = None
    branch: Optional[str] = None


# ---------------------------------------------------------------------------
# Requirements CRUD, Revisions, Re-anchor, Links & Extraction
# ---------------------------------------------------------------------------


@router.get("/ba/requirements")
async def list_ba_requirements(
    request: Request,
    project_id: str = Query(..., min_length=1),
    branch: Optional[str] = Query(default="main"),
    doc_key: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    priority: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    include_links: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
):
    eff_proj = _normalize_project_id(project_id)
    _authorize_ba(request, min_role="reader", project_id=eff_proj)
    try:
        return ba_rtm.list_requirements(
            project_id=eff_proj,
            branch=branch,
            doc_key=doc_key,
            status=status,
            priority=priority,
            q=q,
            offset=offset,
            limit=limit,
            include_links=include_links,
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "list_ba_requirements")


@router.post("/ba/requirements")
async def create_ba_requirement(req: CreateRequirementRequest, request: Request):
    _check_read_only()
    eff_proj = _normalize_project_id(req.project_id)
    account = _authorize_ba(
        request,
        min_role="collaborator",
        project_id=eff_proj,
        source_id=req.source_id,
    )
    if req.doc_key is not None and str(req.doc_key).strip():
        validate_doc_key(str(req.doc_key).strip())
    if req.doc_version is not None and str(req.doc_version).strip():
        validate_doc_version(str(req.doc_version).strip())

    try:
        return ba_rtm.create_requirement(
            project_id=eff_proj,
            req_code=req.req_code or "",
            title=req.title,
            description=req.description,
            branch=req.branch,
            source_id=req.source_id,
            doc_key=req.doc_key,
            doc_version=req.doc_version,
            unit_index=req.unit_index,
            unit_sha256=req.unit_sha256,
            gherkin_ac=req.gherkin_ac,
            req_type=req.req_type,
            priority=req.priority,
            status=req.status,
            parent_req_id=req.parent_req_id,
            superseded_by=req.superseded_by,
            owner=req.owner,
            tags=req.tags,
            change_reason=req.change_reason,
            **_actor_kwargs(account),
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "create_ba_requirement")


@router.post("/ba/requirements/extract-from-doc")
async def extract_ba_requirements_from_doc(
    req: ExtractFromDocRequest,
    request: Request,
    background: bool = Query(default=False),
):
    eff_proj = _normalize_project_id(req.project_id)
    eff_doc_key = validate_doc_key(req.doc_key.strip())
    eff_source = req.source_id.strip() if isinstance(req.source_id, str) and req.source_id.strip() else None
    account = _authorize_ba(
        request,
        min_role="collaborator",
        capability="req:write",
        project_id=eff_proj,
        source_id=eff_source,
    )
    _check_read_only()
    _enforce_ba_doc_acl(
        project_id=eff_proj,
        doc_key=eff_doc_key,
        account=account,
        branch=req.branch,
        source_id=eff_source,
    )

    eff_version = (req.version or req.doc_version or "").strip()
    if not eff_version:
        raise HTTPException(status_code=400, detail="version is required")
    validate_doc_version(eff_version)

    eff_extraction_mode = str(req.extraction_mode or "").strip().lower()
    if eff_extraction_mode not in {"auto", "deterministic", "llm"}:
        raise HTTPException(
            status_code=400,
            detail="Invalid extraction_mode; must be one of: auto, deterministic, llm.",
        )

    actor_username = str((account or {}).get("username") or "system")
    eff_branch = (req.branch or "main").strip() or "main"
    eff_background = bool(req.background or background)

    if eff_background:
        job = _create_ba_extract_job(
            project_id=eff_proj,
            branch=eff_branch,
            source_id=eff_source,
            doc_key=eff_doc_key,
            doc_version=eff_version,
            extraction_mode=eff_extraction_mode,
            created_by=actor_username,
        )
        job_id = job["job_id"]
        cancel_event: threading.Event = job["cancel_event"]

        def _progress_cb(pct: int, phase: str, message: str) -> None:
            eff_pct = max(0, min(int(pct), 99))
            eff_phase = "finalizing" if int(pct) >= 100 else str(phase or "running")
            eff_msg = "Finalizing extraction results..." if int(pct) >= 100 else str(message or "")
            _update_ba_extract_job(
                job_id,
                progress=eff_pct,
                phase=eff_phase,
                message=eff_msg,
            )

        async def _run_extract_job() -> None:
            try:
                if cancel_event.is_set():
                    _update_ba_extract_job(
                        job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user",
                    )
                    return
                _update_ba_extract_job(
                    job_id,
                    status="running",
                    progress=5,
                    phase="loading",
                    message=f"Extracting requirements from {eff_doc_key}@{eff_version}...",
                )
                extract_res = await asyncio.to_thread(
                    ba_rtm.extract_requirements_from_doc,
                    project_id=eff_proj,
                    doc_key=eff_doc_key,
                    version=eff_version,
                    branch=eff_branch,
                    source_id=eff_source,
                    actor_username=actor_username,
                    username=actor_username,
                    extraction_mode=eff_extraction_mode,
                    max_units=req.max_units,
                    unit_offset=req.unit_offset,
                    cancel_event=cancel_event,
                    progress_callback=_progress_cb,
                )
                if cancel_event.is_set():
                    _update_ba_extract_job(
                        job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user",
                    )
                    return
                result_payload = dict(extract_res or {})
                reqs_list = list(result_payload.get("requirements") or [])
                result_payload.setdefault("requirements", reqs_list)
                result_payload.setdefault("extracted_count", len(reqs_list))
                result_payload.setdefault("created_count", int(result_payload["extracted_count"]))
                _update_ba_extract_job(
                    job_id,
                    status="completed",
                    progress=100,
                    phase="done",
                    message=f"Extracted {result_payload['extracted_count']} requirements.",
                    result=result_payload,
                )
            except ba_rtm.BAExtractionCancelledError:
                _update_ba_extract_job(
                    job_id,
                    status="cancelled",
                    phase="cancelled",
                    message="Cancelled by user",
                )
            except asyncio.CancelledError:
                _update_ba_extract_job(
                    job_id,
                    status="cancelled",
                    phase="cancelled",
                    message="Cancelled by user",
                )
                raise
            except (
                ba_rtm.ValidationError,
                ba_rtm.GovernancePermissionError,
                ba_rtm.NotFoundError,
                ba_rtm.ConflictError,
                KeyError,
                ValueError,
            ) as exc:
                _update_ba_extract_job(
                    job_id,
                    status="failed",
                    phase="failed",
                    message="Extraction failed.",
                    error=str(exc)[:300],
                )
            except Exception:
                correlation_id = uuid.uuid4().hex[:12]
                logger.exception(
                    "Background BA extraction job '%s' [correlation_id=%s] failed",
                    job_id,
                    correlation_id,
                )
                _update_ba_extract_job(
                    job_id,
                    status="failed",
                    phase="failed",
                    message="Extraction failed.",
                    error=f"Internal server error (ref: {correlation_id}).",
                )

        task = asyncio.create_task(_run_extract_job())
        _BA_EXTRACT_JOB_TASKS.add(task)
        task.add_done_callback(_BA_EXTRACT_JOB_TASKS.discard)

        return JSONResponse(
            status_code=202,
            content={
                "job_id": job_id,
                "project_id": eff_proj,
                "doc_key": eff_doc_key,
                "status": "queued",
                "progress": 0,
                "phase": "queued",
                "message": "Extraction queued in background.",
            },
        )

    try:
        return await asyncio.to_thread(
            ba_rtm.extract_requirements_from_doc,
            project_id=eff_proj,
            doc_key=eff_doc_key,
            version=eff_version,
            branch=eff_branch,
            source_id=eff_source,
            actor_username=actor_username,
            username=actor_username,
            extraction_mode=eff_extraction_mode,
            max_units=req.max_units,
            unit_offset=req.unit_offset,
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "extract_ba_requirements_from_doc")


@router.get("/ba/extract/jobs")
async def list_ba_extract_jobs(
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """List active and recent BA extraction jobs scoped to `project_id`."""
    eff_proj = _normalize_project_id(project_id)
    account = _authorize_ba(request, min_role="reader", project_id=eff_proj)
    with _BA_EXTRACT_JOBS_LOCK:
        candidates = [
            _serialize_ba_extract_job(job, include_result=False)
            for job in _BA_EXTRACT_JOBS.values()
            if job.get("project_id") == eff_proj
        ]
    jobs: List[Dict[str, Any]] = []
    approved_only = _is_approved_only_account(account)
    for item in candidates:
        if account is not None:
            username = str(account.get("username") or "anonymous").strip() or "anonymous"
            role = str(account.get("role") or "collaborator").strip().lower() or "collaborator"
            persona = str(account.get("primary_persona") or "ba").strip().lower() or "ba"
            if not doc_scope_engine.is_doc_authorized(
                eff_proj,
                str(item.get("doc_key") or ""),
                username=username,
                role=role,
                persona=persona,
                branch=str(item.get("branch") or "main"),
                source_id=item.get("source_id"),
                approved_only=approved_only,
            ):
                continue
        jobs.append(item)
    jobs.sort(key=lambda j: (int(j.get("created_at") or 0), j.get("job_id") or ""), reverse=True)
    return {"project_id": eff_proj, "total": len(jobs), "jobs": jobs}


@router.get("/ba/extract/jobs/{job_id}")
async def get_ba_extract_job_detail(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Fetch status, progress, and completed result for a BA extraction job."""
    eff_proj = _normalize_project_id(project_id)
    account = _authorize_ba(request, min_role="reader", project_id=eff_proj)
    with _BA_EXTRACT_JOBS_LOCK:
        job = _BA_EXTRACT_JOBS.get(job_id)
        if job is None or job.get("project_id") != eff_proj:
            raise HTTPException(
                status_code=404,
                detail=f"BA extraction job '{job_id}' not found in project '{eff_proj}'.",
            )
        job_doc_key = str(job.get("doc_key") or "")
        job_branch = str(job.get("branch") or "main")
        job_source_id = job.get("source_id")
        payload = _serialize_ba_extract_job(job, include_result=True)
    try:
        _enforce_ba_doc_acl(
            project_id=eff_proj,
            doc_key=job_doc_key,
            account=account,
            branch=job_branch,
            source_id=job_source_id,
        )
    except HTTPException as exc:
        if exc.status_code == 403:
            raise HTTPException(
                status_code=404,
                detail=f"BA extraction job '{job_id}' not found in project '{eff_proj}'.",
            ) from exc
        raise
    return payload


@router.post("/ba/extract/jobs/{job_id}/cancel")
async def cancel_ba_extract_job(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Request cancellation of a queued or running BA extraction job."""
    eff_proj = _normalize_project_id(project_id)
    account = _authorize_ba(
        request,
        min_role="collaborator",
        capability="req:write",
        project_id=eff_proj,
    )
    _check_read_only()
    with _BA_EXTRACT_JOBS_LOCK:
        job = _BA_EXTRACT_JOBS.get(job_id)
        if job is None or job.get("project_id") != eff_proj:
            raise HTTPException(
                status_code=404,
                detail=f"BA extraction job '{job_id}' not found in project '{eff_proj}'.",
            )
        job_doc_key = str(job.get("doc_key") or "")
        job_branch = str(job.get("branch") or "main")
        job_source_id = job.get("source_id")
    try:
        _enforce_ba_doc_acl(
            project_id=eff_proj,
            doc_key=job_doc_key,
            account=account,
            branch=job_branch,
            source_id=job_source_id,
        )
    except HTTPException as exc:
        if exc.status_code == 403:
            raise HTTPException(
                status_code=404,
                detail=f"BA extraction job '{job_id}' not found in project '{eff_proj}'.",
            ) from exc
        raise
    with _BA_EXTRACT_JOBS_LOCK:
        job = _BA_EXTRACT_JOBS.get(job_id)
        if job is None or job.get("project_id") != eff_proj:
            raise HTTPException(
                status_code=404,
                detail=f"BA extraction job '{job_id}' not found in project '{eff_proj}'.",
            )
        cur_status = str(job.get("status") or "")
        if cur_status in _TERMINAL_JOB_STATUSES:
            return {"job_id": job_id, "status": cur_status}
        cancel_ev: Optional[threading.Event] = job.get("cancel_event")
        if cancel_ev is not None:
            cancel_ev.set()
        job["status"] = "cancelling"
        job["phase"] = "cancelling"
        job["message"] = "Cancellation requested."
        job["updated_at"] = int(time.time() * 1000)
        _BA_EXTRACT_JOBS.move_to_end(job_id)
        return {"job_id": job_id, "status": "cancelling"}


@router.get("/ba/requirements/{req_id}")
async def get_ba_requirement(
    req_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
    include_revisions: bool = Query(default=True),
    include_links: bool = Query(default=True),
):
    eff_proj = _normalize_project_id(project_id)
    _authorize_ba(request, min_role="reader", project_id=eff_proj)
    try:
        return ba_rtm.get_requirement(
            eff_proj,
            req_id,
            include_revisions=include_revisions,
            include_links=include_links,
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "get_ba_requirement")


@router.get("/ba/requirements/{req_id}/revisions")
async def get_ba_requirement_revisions(
    req_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    eff_proj = _normalize_project_id(project_id)
    _authorize_ba(request, min_role="reader", project_id=eff_proj)
    try:
        req_obj = ba_rtm.get_requirement(
            eff_proj,
            req_id,
            include_revisions=True,
            include_links=False,
        )
        return {
            "project_id": req_obj["project_id"],
            "requirement_id": req_obj["id"],
            "req_code": req_obj["req_code"],
            "revision_no": req_obj.get("revision_no", 0),
            "revisions": req_obj.get("revisions", []),
        }
    except Exception as exc:
        return _sanitized_error_response(exc, "get_ba_requirement_revisions")


@router.patch("/ba/requirements/{req_id}")
async def update_ba_requirement(
    req_id: str,
    req: UpdateRequirementRequest,
    request: Request,
    project_id: Optional[str] = Query(default=None),
):
    _check_read_only()
    eff_proj = _normalize_project_id(req.project_id or project_id)
    account = _authorize_ba(
        request,
        min_role="collaborator",
        project_id=eff_proj,
        source_id=req.source_id,
    )
    if req.doc_key is not None and str(req.doc_key).strip():
        validate_doc_key(str(req.doc_key).strip())
    if req.doc_version is not None and str(req.doc_version).strip():
        validate_doc_version(str(req.doc_version).strip())

    try:
        return ba_rtm.update_requirement(
            eff_proj,
            req_id,
            req_code=req.req_code,
            title=req.title,
            description=req.description,
            gherkin_ac=req.gherkin_ac,
            req_type=req.req_type,
            priority=req.priority,
            status=req.status,
            source_id=req.source_id,
            doc_key=req.doc_key,
            doc_version=req.doc_version,
            unit_index=req.unit_index,
            unit_sha256=req.unit_sha256,
            parent_req_id=req.parent_req_id,
            superseded_by=req.superseded_by,
            owner=req.owner,
            tags=req.tags,
            change_reason=req.change_reason,
            **_actor_kwargs(account),
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "update_ba_requirement")


@router.delete("/ba/requirements/{req_id}")
async def delete_ba_requirement(
    req_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    _check_read_only()
    eff_proj = _normalize_project_id(project_id)
    account = _authorize_ba(request, min_role="collaborator", project_id=eff_proj)
    try:
        return ba_rtm.delete_requirement(eff_proj, req_id, **_actor_kwargs(account))
    except Exception as exc:
        return _sanitized_error_response(exc, "delete_ba_requirement")


@router.post("/ba/requirements/{req_id}/reanchor")
async def reanchor_ba_requirement(
    req_id: str,
    req: ReanchorRequirementRequest,
    request: Request,
    project_id: Optional[str] = Query(default=None),
):
    _check_read_only()
    eff_proj = _normalize_project_id(req.project_id or project_id)
    eff_source = req.new_source_id if req.new_source_id is not None else req.source_id
    account = _authorize_ba(
        request,
        min_role="collaborator",
        project_id=eff_proj,
        source_id=eff_source,
    )

    eff_ver = (req.new_doc_version or req.doc_version or "").strip()
    if not eff_ver:
        raise HTTPException(status_code=400, detail="new_doc_version is required")
    validate_doc_version(eff_ver)

    eff_doc_key = req.new_doc_key if req.new_doc_key is not None else req.doc_key
    if eff_doc_key is not None and str(eff_doc_key).strip():
        eff_doc_key = validate_doc_key(str(eff_doc_key).strip())
    else:
        eff_doc_key = None

    eff_unit_index = req.new_unit_index if req.new_unit_index is not None else req.unit_index
    eff_unit_sha = req.new_unit_sha256 if req.new_unit_sha256 is not None else req.unit_sha256

    try:
        return ba_rtm.reanchor_requirement(
            project_id=eff_proj,
            req_id=req_id,
            new_doc_version=eff_ver,
            new_unit_index=eff_unit_index,
            new_unit_sha256=eff_unit_sha,
            superseded_by=req.superseded_by,
            new_doc_key=eff_doc_key,
            new_source_id=eff_source,
            change_reason=req.change_reason,
            **_actor_kwargs(account),
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "reanchor_ba_requirement")


@router.post("/ba/requirements/{req_id}/links")
async def link_ba_requirement(
    req_id: str,
    req: LinkRequirementRequest,
    request: Request,
    project_id: Optional[str] = Query(default=None),
):
    _check_read_only()
    eff_proj = _normalize_project_id(req.project_id or project_id)
    account = _authorize_ba(request, min_role="collaborator", project_id=eff_proj)
    eff_conf = req.confidence if req.confidence is not None else req.link_confidence
    try:
        return ba_rtm.link_requirement(
            project_id=eff_proj,
            req_id=req_id,
            target_type=req.target_type,
            target_ref=req.target_ref,
            target_source_id=req.target_source_id,
            target_branch=req.target_branch,
            link_confidence=eff_conf,
            target_label=req.target_label,
            link_origin=req.link_origin,
            verification_status=req.verification_status,
            metadata=req.metadata,
            **_actor_kwargs(account),
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "link_ba_requirement")


# ---------------------------------------------------------------------------
# Interactive RTM & Formula-Safe Excel Export
# ---------------------------------------------------------------------------


@router.post("/ba/rtm/auto-link")
async def auto_link_ba_rtm(
    request: Request,
    req: Optional[AutoLinkRTMRequest] = Body(default=None),
    project_id: Optional[str] = Query(default=None),
    branch: Optional[str] = Query(default=None),
):
    """Idempotently auto-link active requirements to matching UAT executions and QC test sets."""
    eff_proj = _normalize_project_id((req.project_id if req else None) or project_id)
    eff_branch = ((req.branch if req else None) or branch or "main").strip() or "main"
    account = _authorize_ba(
        request,
        min_role="collaborator",
        project_id=eff_proj,
    )
    if account is not None:
        eff_role = str(account.get("effective_project_role") or account.get("role") or "").strip().lower()
        eff_caps = set(account.get("effective_project_capabilities") or account.get("capabilities") or ())
        allowed_caps = {"req:write", "uat:write", "release:gate", "uat:signoff"}
        if eff_role != "admin" and not (allowed_caps & eff_caps):
            detail = "Permission denied: Missing required capability (req:write, uat:write, or release:gate)."
            _record_capability_denial(
                account,
                request,
                project_id=eff_proj,
                source_id=None,
                reason="missing_capability",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)
    _check_read_only()
    actor = str((account or {}).get("username") or "system")
    try:
        result = await asyncio.to_thread(
            ba_rtm.sync_requirement_links_from_uat_and_sets,
            eff_proj,
            branch=eff_branch,
            actor=actor,
        )
        return {
            "status": "ok",
            "project_id": eff_proj,
            "branch": eff_branch,
            **result,
        }
    except Exception as exc:
        return _sanitized_error_response(exc, "auto_link_ba_rtm")


@router.get("/ba/rtm")
async def get_ba_rtm(
    request: Request,
    project_id: str = Query(..., min_length=1),
    branch: str = Query(default="main"),
    filter_mode: Optional[str] = Query(default=None),
    filter: Optional[str] = Query(default=None),
    priority: Optional[str] = Query(default=None),
    doc_key: Optional[str] = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=1000),
):
    eff_proj = _normalize_project_id(project_id)
    _authorize_ba(request, min_role="reader", project_id=eff_proj)
    eff_filter = (filter_mode or filter or "all").strip().lower()
    try:
        return ba_rtm.build_rtm(
            project_id=eff_proj,
            branch=branch,
            filter_mode=eff_filter,
            priority=priority,
            doc_key=doc_key,
            offset=offset,
            limit=limit,
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "get_ba_rtm")


@router.get("/ba/rtm/export.xlsx")
async def export_ba_rtm_xlsx(
    request: Request,
    project_id: str = Query(..., min_length=1),
    branch: str = Query(default="main"),
    filter_mode: Optional[str] = Query(default=None),
    filter: Optional[str] = Query(default=None),
    priority: Optional[str] = Query(default=None),
    doc_key: Optional[str] = Query(default=None),
    template_id: Optional[str] = Query(default=None),
    template_key: Optional[str] = Query(default=None),
):
    eff_proj = _normalize_project_id(project_id)
    _authorize_ba(
        request,
        min_role="reader",
        capability="export:download",
        project_id=eff_proj,
    )
    eff_filter = (filter_mode or filter or "all").strip().lower()
    safe_proj = sanitize_project_slug(eff_proj)
    safe_filename = sanitize_download_filename(f"rtm_{safe_proj}.xlsx")
    try:
        xlsx_bytes = await asyncio.to_thread(
            ba_rtm.export_rtm_xlsx,
            project_id=eff_proj,
            branch=branch,
            filter_mode=eff_filter,
            priority=priority,
            doc_key=doc_key,
            template_id=template_id,
            template_key=template_key,
        )
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_filename}"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
            },
        )
    except template_hub.TemplateNotFoundError:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "template_not_found",
                "message": "Requested template was not found in this project.",
            },
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "export_ba_rtm_xlsx")


# ---------------------------------------------------------------------------
# Document Version Impact Analysis (/sources/documents/{doc_key}/impact)
# ---------------------------------------------------------------------------


@router.get("/sources/documents/{doc_key}/impact")
async def get_document_version_impact(
    doc_key: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
    from_version: Optional[str] = Query(default=None),
    to_version: Optional[str] = Query(default=None),
    branch: str = Query(default="main"),
    source_id: Optional[str] = Query(default=None),
    relation_depth: int = Query(default=2, ge=1, le=5),
):
    eff_proj = _normalize_project_id(project_id)
    eff_doc_key = validate_doc_key(doc_key)
    eff_source = source_id.strip() if isinstance(source_id, str) and source_id.strip() else None
    account = _authorize_ba(
        request,
        min_role="reader",
        project_id=eff_proj,
        source_id=eff_source,
    )
    _enforce_ba_doc_acl(
        project_id=eff_proj,
        doc_key=eff_doc_key,
        account=account,
        branch=branch,
        source_id=eff_source,
    )

    eff_from = from_version.strip() if isinstance(from_version, str) and from_version.strip() else None
    eff_to = to_version.strip() if isinstance(to_version, str) and to_version.strip() else None
    if eff_from is not None:
        validate_doc_version(eff_from)
    if eff_to is not None:
        validate_doc_version(eff_to)

    if eff_from is None or eff_to is None:
        versions = list_document_versions(
            project_id=eff_proj,
            doc_key=eff_doc_key,
            branch=branch,
            source_id=eff_source,
        )
        if not versions:
            raise HTTPException(
                status_code=404,
                detail=f"Document '{eff_doc_key}' has no versions in project '{eff_proj}'",
            )
        if eff_to is None:
            eff_to = str(versions[0].get("version") or "").strip()
        if eff_from is None:
            eff_from = str((versions[1] if len(versions) >= 2 else versions[0]).get("version") or "").strip()
        validate_doc_version(eff_from)
        validate_doc_version(eff_to)

    try:
        return await asyncio.to_thread(
            ba_rtm.analyze_document_version_impact,
            project_id=eff_proj,
            doc_key=eff_doc_key,
            from_version=eff_from,
            to_version=eff_to,
            branch=branch,
            source_id=eff_source,
            relation_depth=relation_depth,
        )
    except Exception as exc:
        return _sanitized_error_response(exc, "get_document_version_impact")
