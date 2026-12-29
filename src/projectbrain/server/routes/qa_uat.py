# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""M5 QC/UAT, Diff-to-Testcase & Unified RCA REST Routes (`/qa/*`) for Project-Brain v3.1.0."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import inspect
import io
import json
import logging
import math
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Set, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from ...ai.runtime_settings import (
    OllamaAdapter,
    _call_explicit_provider,
    _enforce_local_only_url,
    _pick_ollama_model,
    _probe_ollama_async,
    _resolve_gateway_model_alias,
    _select_auto_llm_candidate,
    _stream_gateway_chat_completion,
    get_effective_ai_settings,
    lookup_project_graph_matches,
    sanitize_secret,
)
from ...core.db import db
from ...core.tenant_manager import _effective_root_branch, tenant_context
from ...graphify_engine import (
    ba_rtm,
    doc_governance,
    doc_scope_engine,
    doc_versioning,
    qc_compare,
    qc_uat,
    template_hub,
)
from ..security_guards import (
    SlidingWindowRateLimiter,
    sanitize_download_filename,
    sanitize_project_slug,
    sanitize_spreadsheet_cell,
    validate_doc_key,
)
from . import auth
from .pm import (
    _SSE_HEADERS,
    _filter_graph_nodes_by_doc_scope,
    _format_sse_event,
    _retrieve_applied_learned_rules,
)

logger = logging.getLogger("server.routes.qa_uat")

router = APIRouter(prefix="/qa", tags=["qa"])

_compare_llm_rate_limiter = SlidingWindowRateLimiter()
_qa_llm_rate_limiter = SlidingWindowRateLimiter()

_COMPARE_JOBS_MAX = 200
_COMPARE_JOBS_LOCK = threading.Lock()
_COMPARE_JOBS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_COMPARE_JOB_TASKS: Set[asyncio.Task[Any]] = set()
_TERMINAL_JOB_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


def _prune_compare_jobs_locked() -> None:
    while len(_COMPARE_JOBS) > _COMPARE_JOBS_MAX:
        evict_key: Optional[str] = None
        for k, v in _COMPARE_JOBS.items():
            if v.get("status") in _TERMINAL_JOB_STATUSES:
                evict_key = k
                break
        if evict_key is None:
            evict_key = next(iter(_COMPARE_JOBS))
        _COMPARE_JOBS.pop(evict_key, None)


def _serialize_compare_job(
    job: Dict[str, Any],
    *,
    include_comparison: bool = False,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "job_id": job["job_id"],
        "project_id": job["project_id"],
        "branch": job["branch"],
        "title": job["title"],
        "status": job["status"],
        "progress": job["progress"],
        "phase": job["phase"],
        "message": job["message"],
        "uses_llm": bool(job["uses_llm"]),
        "created_by": job["created_by"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "comparison_id": job["comparison_id"],
        "error": job["error"],
        "warnings": list(job.get("warnings") or []),
    }
    if include_comparison and job["status"] == "completed":
        out["comparison"] = job.get("comparison")
    return out


def _create_compare_job(
    *,
    project_id: str,
    branch: str,
    title: str,
    uses_llm: bool,
    created_by: str,
) -> Dict[str, Any]:
    job_id = f"qccj_{uuid.uuid4().hex}"
    now_ms = int(time.time() * 1000)
    job: Dict[str, Any] = {
        "job_id": job_id,
        "project_id": project_id,
        "branch": branch,
        "title": title,
        "status": "running",
        "progress": 5,
        "phase": "matching",
        "message": "Comparison started in background.",
        "uses_llm": bool(uses_llm),
        "created_by": created_by,
        "created_at": now_ms,
        "updated_at": now_ms,
        "comparison_id": None,
        "comparison": None,
        "error": None,
        "warnings": [],
        "cancel_event": threading.Event(),
    }
    with _COMPARE_JOBS_LOCK:
        _COMPARE_JOBS[job_id] = job
        _COMPARE_JOBS.move_to_end(job_id)
        _prune_compare_jobs_locked()
    return job


def _update_compare_job(job_id: str, **updates: Any) -> None:
    now_ms = int(time.time() * 1000)
    with _COMPARE_JOBS_LOCK:
        job = _COMPARE_JOBS.get(job_id)
        if job is None:
            return
        cur_status = job.get("status")
        next_status = updates.get("status")
        if cur_status in ("cancelling", "cancelled") and next_status == "running":
            updates.pop("status", None)
        if cur_status == "cancelling" and next_status is None:
            updates.pop("phase", None)
            updates.pop("message", None)
        if cur_status in _TERMINAL_JOB_STATUSES and next_status not in _TERMINAL_JOB_STATUSES:
            return
        job.update(updates)
        job["updated_at"] = now_ms
        _COMPARE_JOBS.move_to_end(job_id)


def _get_qa_llm_rate_limit() -> int:
    raw = os.getenv("PB_QA_LLM_RATE_LIMIT", "").strip()
    try:
        return max(1, int(raw)) if raw else 20
    except ValueError:
        return 20


def _enforce_qa_llm_rate_limit(
    request: Request,
    account: Optional[Dict[str, Any]],
    bucket: str = "qa_llm_generation",
) -> None:
    """Enforce SEC-P123-07 sliding-window rate limit on LLM-backed QC generation endpoints."""
    actor_key = str(
        (account or {}).get("username")
        or (request.client.host if request.client else "anonymous")
    )
    _qa_llm_rate_limiter.check_or_raise(
        actor_key,
        bucket,
        limit=_get_qa_llm_rate_limit(),
        window_seconds=60.0,
    )


def _boundary_rules_applied_meta(enabled: bool) -> Dict[str, Any]:
    flag = bool(enabled)
    return {
        "enabled": flag,
        "version": qc_uat.QC_BOUNDARY_RULES_VERSION,
        "rule_ids": [r["id"] for r in qc_uat.QC_BOUNDARY_GENERATION_RULES] if flag else [],
    }


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class CreateUATCycleRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    name: Optional[str] = None
    title: Optional[str] = None
    release_tag: Optional[str] = None
    baseline_tag: Optional[str] = None
    branch: str = "main"
    cycle_type: str = "uat"
    parent_cycle_id: Optional[str] = None
    cycle_code: Optional[str] = None
    source_id: str = "__default__"
    doc_key: Optional[str] = None
    doc_version: Optional[str] = None
    status: str = "planned"
    owner_username: Optional[str] = None


class CloneUATCycleRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    name: Optional[str] = None
    mode: str = "retest_failed_and_impacted"
    new_release_tag: Optional[str] = None
    impacted_requirement_ids: Optional[List[str]] = None


class SignoffUATCycleRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    decision: str = "signed_off"
    force_override: bool = False
    notes: str = ""


class SyncRTMLinksRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: Optional[str] = None
    branch: Optional[str] = None


class CreateUATExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    priority: str = "P1"
    severity: str = "medium"
    requirement_id: Optional[str] = None
    test_intent_id: Optional[str] = None
    expected_result: str = ""
    steps: Optional[List[Any]] = None
    status: str = "pending"
    actual_result: str = ""
    notes: str = ""
    evidence_artifact_ids: Optional[List[str]] = None
    evidence_uri: Optional[str] = None
    rca_incident_id: Optional[str] = None
    external_ticket_ref: Optional[str] = None
    fix_commit_sha: Optional[str] = None
    executed_by: Optional[str] = None


class UpdateUATExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    status: Optional[str] = None
    actual_result: Optional[str] = None
    evidence_uri: Optional[str] = None
    evidence_artifact_ids: Optional[List[str]] = None
    rca_incident_id: Optional[str] = None
    external_ticket_ref: Optional[str] = None
    fix_commit_sha: Optional[str] = None
    executed_by: Optional[str] = None
    notes: Optional[str] = None
    priority: Optional[str] = None
    severity: Optional[str] = None


class SuggestTestcasesRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    doc_key: Optional[str] = None
    from_version: Optional[str] = None
    to_version: Optional[str] = None
    branch: str = "main"
    source_id: Optional[str] = None
    raw_diff: Optional[str] = None
    diff_text: Optional[str] = None
    diff_result: Optional[Dict[str, Any]] = None
    changed_units: Optional[List[Dict[str, Any]]] = None
    use_llm: bool = True
    include_boundary_rules: bool = True
    max_cases: int = 30


class GenerateTestcasesRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    doc_key: Optional[str] = None
    doc_keys: Optional[List[str]] = None
    doc_versions: Optional[Dict[str, str]] = None
    from_version: Optional[str] = None
    to_version: Optional[str] = None
    branch: str = "main"
    source_id: Optional[str] = None
    prompt: str = ""
    include_source_code: bool = True
    working_set_id: Optional[str] = None
    use_active_working_set: bool = True
    use_llm: bool = True
    include_boundary_rules: bool = True
    max_cases: int = 25
    target_cycle_id: Optional[str] = None
    auto_add_to_cycle: bool = False
    template_id: Optional[str] = None
    template_key: Optional[str] = None
    save_as_set: bool = False
    set_title: Optional[str] = None
    author_member: Optional[str] = None


class ExportTestcasesXlsxRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    title: str = "QC Testcases"
    testcases: List[Dict[str, Any]] = Field(default_factory=list)
    template_id: Optional[str] = None
    template_key: Optional[str] = None
    include_extra_fields: bool = True


class CreateTestcaseSetRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    branch: str = "main"
    source_id: str = "__default__"
    title: str = Field(..., min_length=1)
    author_member: str = Field(..., min_length=1)
    testcases: List[Dict[str, Any]] = Field(default_factory=list)
    source_type: str = "upload"
    template_id: Optional[str] = None
    source_ref: Optional[str] = None
    header_mapping: Optional[Dict[str, str]] = None
    metadata: Optional[Dict[str, Any]] = None


class UpdateTestcaseSetRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    title: Optional[str] = None
    author_member: Optional[str] = None
    add_testcases: Optional[List[Dict[str, Any]]] = None
    remove_indices: Optional[List[int]] = None
    remove_case_ids: Optional[List[str]] = None
    replace_testcases: Optional[List[Dict[str, Any]]] = None


class CompareTestcasesRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    branch: str = "main"
    source_id: str = "__default__"
    title: Optional[str] = None
    set_ids: Optional[List[str]] = None
    cycle_ids: Optional[List[str]] = None
    uat_cycle_ids: Optional[List[str]] = None
    inline_sources: Optional[List[Dict[str, Any]]] = None
    inline_testcases: Optional[List[Any]] = None
    similarity_threshold: float = qc_compare.DEFAULT_SIMILARITY_THRESHOLD
    use_llm_tiebreak: bool = False
    match_strategy: str = "hybrid_deterministic"
    use_project_requirements: bool = False
    reference_doc_key: Optional[str] = None
    reference_requirement_ids: Optional[List[str]] = None
    background: bool = False


class ResolutionItemRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    cluster_id: str = Field(..., min_length=1)
    action: str = Field(..., min_length=1)
    chosen_member: Optional[str] = None
    merged_case: Optional[Dict[str, Any]] = None
    note: str = ""


class PatchResolutionsRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    resolutions: List[ResolutionItemRequest] = Field(default_factory=list)


class MergeComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    merged_title: Optional[str] = None
    include_unanimous: bool = True
    include_unique: bool = True
    default_conflict_strategy: str = "highest_priority"
    push_to_cycle_id: Optional[str] = None


class ExportComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    format: str = "xlsx"
    template_id: Optional[str] = None
    template_key: Optional[str] = None
    include_merged_only: bool = False


class UpdateRCAIncidentRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    status: Optional[str] = None
    severity: Optional[str] = None
    external_ticket_ref: Optional[str] = None
    uat_execution_id: Optional[str] = None
    resolved_at: Optional[int] = None


class PushRCATicketRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    tracker_id: Optional[str] = None
    provider: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    project_ref: Optional[str] = None
    labels: Optional[List[str]] = None
    uat_execution_id: Optional[str] = None
    status: Optional[str] = "triaged"
    payload: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# Security, Validation & Error Sanitization Helpers
# ---------------------------------------------------------------------------


def _check_read_only() -> None:
    """Raise 403 Forbidden if server is running in Read-Only mode."""
    if (
        os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes")
        or os.getenv("OM_READ_ONLY", "false").lower() in ("true", "1", "yes")
    ):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _require_project_id(project_id: Optional[str]) -> str:
    proj = str(project_id or "").strip()
    if not proj:
        raise HTTPException(status_code=400, detail="project_id is required")
    return proj


def _authorize_qa(
    request: Request,
    *,
    min_role: str,
    project_id: Optional[str],
    capability: Optional[str] = None,
    source_id: Optional[str] = None,
    block_default_seed_token: bool = False,
    require_project_id: bool = True,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    proj = (
        _require_project_id(project_id)
        if require_project_id
        else str(project_id or "").strip()
    )
    eff_source = str(source_id).strip() or None if source_id is not None else None
    account = auth._require_capability(
        request,
        min_role=min_role,
        capability=capability,
        project_id=proj or None,
        source_id=eff_source,
        block_default_seed_token=block_default_seed_token,
    )
    if account is not None:
        role = (account.get("role") or "").strip().lower()
        caps = set(account.get("capabilities") or [])
        persona = (account.get("primary_persona") or "").strip().lower()
        if role != "admin" and ("portal:only" in caps or persona == "client"):
            detail = "Permission denied: Client portal-only accounts cannot access QA/UAT endpoints."
            auth._record_capability_denial(
                account,
                request,
                project_id=proj or None,
                source_id=eff_source,
                reason="portal_only_blocked",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)
    return proj, account


def _authorize_qa_mutation(
    request: Request,
    *,
    project_id: Optional[str],
    capability: str = "qa:run",
    source_id: Optional[str] = None,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Enforce read-only mode, capability, and INV-RBAC-02 restricted-role mutation blocks."""
    _check_read_only()
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability=capability,
        project_id=project_id,
        source_id=source_id,
    )
    if account is not None:
        eff_role = str(
            account.get("effective_project_role") or account.get("role") or ""
        ).strip().lower()
        persona = str(account.get("primary_persona") or "").strip().lower()
        mem_role = str(account.get("project_membership_role") or "").strip().lower()
        if eff_role != "admin" and (
            persona in ("client", "auditor", "trainee")
            or mem_role in ("kb_reader", "doc_reader")
        ):
            detail = (
                "Permission denied: Restricted roles cannot mutate QC testcase sets "
                "or comparisons."
            )
            auth._record_capability_denial(
                account,
                request,
                project_id=proj,
                source_id=source_id,
                reason="restricted_role_mutation_blocked",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)
    return proj, account


def _parse_bool_flag(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return bool(val)
    text = str(val).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return default


def _parse_optional_int(val: Any, *, field_name: str = "value") -> Optional[int]:
    if val is None or (isinstance(val, str) and not val.strip()):
        return None
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        raise qc_compare.QcCompareValidationError(
            f"Invalid integer for '{field_name}'.",
            code="invalid_integer",
        ) from exc


async def _read_upload_bounded(upload: Any, max_bytes: int) -> bytes:
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise qc_compare.QcCompareValidationError(
                f"File exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).",
                code="file_too_large",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _safe_download_headers(filename: str) -> Dict[str, str]:
    safe_name = sanitize_download_filename(filename)
    return {
        "Content-Disposition": f'attachment; filename="{safe_name}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    }


def _actor_meta(account: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not account:
        return {
            "actor_username": "system",
            "actor_role": "collaborator",
            "actor_persona": "qc",
            "auth_method": "internal",
            "has_default_token": False,
        }
    return {
        "actor_username": str(account.get("username") or "system"),
        "actor_role": str(account.get("role") or "collaborator"),
        "actor_persona": str(account.get("primary_persona") or "qc"),
        "auth_method": str(account.get("auth_method") or "internal"),
        "has_default_token": bool(account.get("has_default_token")),
    }


def _sanitized_error_response(exc: Exception, context: str) -> JSONResponse:
    correlation_id = uuid.uuid4().hex[:12]
    logger.exception(
        "Unhandled error in qa_uat route '%s' [correlation_id=%s]",
        context,
        correlation_id,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error.",
            "correlation_id": correlation_id,
        },
    )


def _handle_domain_error(exc: Exception, context: str) -> JSONResponse:
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, qc_compare.QcCompareNotFoundError):
        return JSONResponse(
            status_code=404,
            content={"detail": str(exc), "error": exc.code},
        )
    if isinstance(exc, qc_compare.QcCompareValidationError):
        status = exc.status_code if exc.status_code in (400, 422, 409, 413) else 400
        return JSONResponse(
            status_code=status,
            content={"detail": str(exc), "error": exc.code},
        )
    if isinstance(exc, qc_compare.QcCompareError):
        return JSONResponse(
            status_code=exc.status_code or 400,
            content={"detail": str(exc), "error": exc.code},
        )
    if isinstance(exc, template_hub.TemplateNotFoundError):
        return JSONResponse(
            status_code=404,
            content={"detail": str(exc), "error": exc.code},
        )
    if isinstance(exc, template_hub.TemplatePermissionError):
        return JSONResponse(
            status_code=403,
            content={"detail": str(exc), "error": exc.code},
        )
    if isinstance(exc, template_hub.TemplateValidationError):
        return JSONResponse(
            status_code=exc.status_code or 400,
            content={"detail": str(exc), "error": exc.code},
        )
    if isinstance(exc, template_hub.TemplateHubError):
        return JSONResponse(
            status_code=exc.status_code or 400,
            content={"detail": str(exc), "error": exc.code},
        )
    if isinstance(exc, (qc_uat.ConflictError, doc_governance.ConflictError)):
        raise HTTPException(status_code=409, detail=str(exc))
    if isinstance(
        exc,
        (qc_uat.GovernancePermissionError, doc_governance.GovernancePermissionError, PermissionError),
    ):
        raise HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (qc_uat.NotFoundError, doc_governance.NotFoundError, LookupError)):
        msg = str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)
        raise HTTPException(status_code=404, detail=msg)
    if isinstance(exc, (qc_uat.ValidationError, doc_governance.ValidationError, ValueError)):
        raise HTTPException(status_code=400, detail=str(exc))
    return _sanitized_error_response(exc, context)


_PRIORITY_TO_SEVERITY: Dict[str, str] = {
    "P0": "critical",
    "P1": "high",
    "P2": "medium",
    "P3": "low",
}


def _merge_qa_doc_keys(
    doc_key: Optional[str],
    doc_keys: Optional[List[str]],
    doc_versions: Optional[Dict[str, str]],
) -> Optional[List[str]]:
    merged: List[str] = []
    seen: Set[str] = set()
    candidates: List[Any] = []
    if doc_key:
        candidates.append(doc_key)
    if doc_keys:
        candidates.extend(doc_keys)
    if isinstance(doc_versions, dict):
        candidates.extend(doc_versions.keys())
    for raw in candidates:
        dk = str(raw or "").strip()
        if dk and dk not in seen:
            seen.add(dk)
            merged.append(dk)
    return merged or None


def _resolve_latest_doc_version(
    project_id: str,
    doc_key: str,
    *,
    branch: str,
    source_id: Optional[str],
) -> Optional[str]:
    try:
        rows = doc_versioning.list_document_versions(
            project_id=project_id,
            doc_key=doc_key,
            branch=branch,
            source_id=source_id,
            include_archived=False,
        )
        if not rows and source_id is not None:
            rows = doc_versioning.list_document_versions(
                project_id=project_id,
                doc_key=doc_key,
                branch=branch,
                source_id=None,
                include_archived=False,
            )
    except Exception:
        return None
    if not rows:
        return None
    for r in rows:
        if str(r.get("status") or "").strip().lower() == "active":
            ver = str(r.get("version") or "").strip()
            if ver:
                return ver
    first_ver = str(rows[0].get("version") or "").strip()
    return first_ver or None


def _stringify_preconditions(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        clean = raw.strip()
        return [clean] if clean else []
    if isinstance(raw, list):
        out: List[str] = []
        for item in raw:
            if isinstance(item, dict):
                txt = str(item.get("description") or item.get("text") or item.get("type") or "").strip()
                if txt:
                    out.append(txt)
            elif item is not None:
                txt = str(item).strip()
                if txt:
                    out.append(txt)
        return out
    return [str(raw).strip()] if str(raw).strip() else []


def _stringify_steps(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        clean = raw.strip()
        return [clean] if clean else []
    if isinstance(raw, list):
        out: List[str] = []
        for item in raw:
            if isinstance(item, dict):
                target = str(
                    item.get("target_intent")
                    or item.get("description")
                    or item.get("step")
                    or item.get("action")
                    or ""
                ).strip()
                action = str(item.get("action") or "").strip()
                if action and target and target.lower() != action.lower():
                    out.append(f"[{action}] {target}")
                elif target:
                    out.append(target)
            elif item is not None:
                txt = str(item).strip()
                if txt:
                    out.append(txt)
        return out
    return [str(raw).strip()] if str(raw).strip() else []


def _derive_expected_result(raw_tc: Dict[str, Any]) -> str:
    explicit = str(raw_tc.get("expected_result") or "").strip()
    if explicit:
        return explicit
    assertions = raw_tc.get("expected_oracle_assertions")
    parts: List[str] = []
    if isinstance(assertions, list):
        for a in assertions:
            if isinstance(a, dict):
                atype = str(a.get("assertion_type") or "").strip()
                val = a.get("expected_value")
                if val is not None and str(val).strip():
                    if atype == "api_status":
                        parts.append(f"HTTP {val}")
                    elif atype:
                        parts.append(f"{atype}: {val}")
                    else:
                        parts.append(str(val))
            elif a is not None and str(a).strip():
                parts.append(str(a).strip())
    if parts:
        return "; ".join(parts)
    # Fallback to assert step or description
    steps = raw_tc.get("steps")
    if isinstance(steps, list):
        for st in reversed(steps):
            if isinstance(st, dict) and str(st.get("action") or "").lower() == "assert":
                txt = str(st.get("target_intent") or "").strip()
                if txt:
                    return txt
    return str(raw_tc.get("description") or "Operation completes as specified").strip()


def _derive_category(raw_tc: Dict[str, Any]) -> str:
    explicit = str(raw_tc.get("category") or "").strip().lower()
    if explicit:
        return explicit
    tags = [str(t).strip().lower() for t in (raw_tc.get("tags") or []) if str(t).strip()]
    if "security" in tags:
        return "security"
    if "table_driven" in tags:
        return "boundary_table"
    if "boundary" in tags or "negative" in tags:
        return "boundary_negative"
    if "happy_path" in tags:
        return "happy_path"
    return "functional"


def _normalize_generated_testcase(
    raw_tc: Dict[str, Any],
    *,
    default_doc_key: Optional[str],
    default_doc_version: Optional[str],
    source_symbols: List[str],
) -> Dict[str, Any]:
    prio = str(raw_tc.get("priority") or "P1").strip().upper()
    if prio not in qc_uat.VALID_EXECUTION_PRIORITIES:
        prio = "P1"

    raw_sev = str(raw_tc.get("severity") or "").strip().lower()
    sev = raw_sev if raw_sev in qc_uat.VALID_SEVERITIES else _PRIORITY_TO_SEVERITY.get(prio, "medium")

    tc_symbols: List[str] = []
    seen_sym: Set[str] = set()
    for s in list(raw_tc.get("source_symbols") or []) + list(source_symbols or []):
        clean_s = str(s or "").strip()
        if clean_s and clean_s not in seen_sym:
            seen_sym.add(clean_s)
            tc_symbols.append(clean_s)

    doc_key = str(raw_tc.get("doc_key") or default_doc_key or "").strip() or None
    doc_version = str(raw_tc.get("doc_version") or default_doc_version or "").strip() or None

    normalized = dict(raw_tc)
    normalized.update(
        {
            "title": str(raw_tc.get("title") or "Untitled Testcase").strip(),
            "priority": prio,
            "severity": sev,
            "category": _derive_category(raw_tc),
            "preconditions": _stringify_preconditions(raw_tc.get("preconditions")),
            "steps": _stringify_steps(raw_tc.get("steps")),
            "expected_result": _derive_expected_result(raw_tc),
            "doc_key": doc_key,
            "doc_version": doc_version,
            "source_symbols": tc_symbols,
        }
    )
    return normalized


def _format_cell_lines(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        lines: List[str] = []
        for item in value:
            if isinstance(item, dict):
                txt = str(
                    item.get("target_intent")
                    or item.get("description")
                    or item.get("step")
                    or item.get("action")
                    or ""
                ).strip()
                if txt:
                    lines.append(txt)
            elif item is not None:
                txt = str(item)
                if txt:
                    lines.append(txt)
        return "\n".join(lines)
    return str(value)


def _build_testcases_xlsx(title: str, testcases: List[Dict[str, Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Testcases"

    headers = [
        "#",
        "Title",
        "Priority",
        "Severity",
        "Category",
        "Preconditions",
        "Steps",
        "Expected Result",
        "Doc Ref",
    ]
    ws.append(headers)

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_align = Alignment(horizontal="left", vertical="center", wrap_text=True)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align

    body_align = Alignment(horizontal="left", vertical="top", wrap_text=True)
    for idx, tc in enumerate(testcases or [], start=1):
        if not isinstance(tc, dict):
            continue
        doc_ref = str(tc.get("doc_ref") or "").strip()
        if not doc_ref:
            dk = str(tc.get("doc_key") or "").strip()
            ver = str(tc.get("doc_version") or "").strip()
            doc_ref = f"{dk}@{ver}" if (dk and ver) else dk

        row_values = [
            idx,
            sanitize_spreadsheet_cell(str(tc.get("title") or "")),
            sanitize_spreadsheet_cell(str(tc.get("priority") or "P1")),
            sanitize_spreadsheet_cell(str(tc.get("severity") or "medium")),
            sanitize_spreadsheet_cell(str(tc.get("category") or "functional")),
            sanitize_spreadsheet_cell(_format_cell_lines(tc.get("preconditions"))),
            sanitize_spreadsheet_cell(_format_cell_lines(tc.get("steps"))),
            sanitize_spreadsheet_cell(str(tc.get("expected_result") or "")),
            sanitize_spreadsheet_cell(doc_ref),
        ]
        ws.append(row_values)
        row_num = ws.max_row
        for col_idx in range(1, len(headers) + 1):
            ws.cell(row=row_num, column=col_idx).alignment = body_align

    ws.freeze_panes = "A2"
    col_widths = {
        "A": 6,
        "B": 38,
        "C": 10,
        "D": 12,
        "E": 18,
        "F": 32,
        "G": 46,
        "H": 36,
        "I": 24,
    }
    for col_letter, width in col_widths.items():
        ws.column_dimensions[col_letter].width = width

    wb.properties.title = sanitize_spreadsheet_cell(str(title or "QC Testcases"))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# UAT Cycle Endpoints
# ---------------------------------------------------------------------------


@router.get("/uat/cycles")
async def get_uat_cycles(
    request: Request,
    project_id: str = Query(..., min_length=1),
    release_tag: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    branch: Optional[str] = Query(default=None),
    cycle_type: Optional[str] = Query(default=None),
):
    """List UAT cycles for a project with optional filters."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    try:
        cycles = qc_uat.list_uat_cycles(
            project_id=proj,
            release_tag=release_tag,
            status=status,
            branch=branch,
            cycle_type=cycle_type,
        )
        return {"project_id": proj, "cycles": cycles, "total": len(cycles)}
    except Exception as exc:
        return _handle_domain_error(exc, "get_uat_cycles")


@router.post("/uat/cycles")
async def post_uat_cycle(req: CreateUATCycleRequest, request: Request):
    """Create a new UAT/Regression/Smoke/Release-Gate cycle."""
    _check_read_only()
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="uat:write",
        project_id=req.project_id,
        source_id=req.source_id,
    )
    actor = _actor_meta(account)
    eff_name = (req.name if req.name is not None else req.title) or ""
    try:
        cycle = qc_uat.create_uat_cycle(
            project_id=proj,
            name=eff_name,
            release_tag=req.release_tag,
            branch=req.branch,
            cycle_type=req.cycle_type,
            baseline_tag=req.baseline_tag,
            parent_cycle_id=req.parent_cycle_id,
            actor_username=actor["actor_username"],
            cycle_code=req.cycle_code,
            source_id=req.source_id,
            doc_key=req.doc_key,
            doc_version=req.doc_version,
            status=req.status,
            owner_username=req.owner_username,
            actor_role=actor["actor_role"],
            actor_persona=actor["actor_persona"],
            auth_method=actor["auth_method"],
        )
        return {**cycle, "cycle": cycle}
    except Exception as exc:
        return _handle_domain_error(exc, "post_uat_cycle")


@router.get("/uat/cycles/{cycle_id}")
async def get_uat_cycle_detail(
    cycle_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
    include_executions: bool = Query(default=False),
):
    """Fetch a single UAT cycle scoped to `project_id`."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    try:
        cycle = qc_uat.get_uat_cycle(proj, cycle_id)
        if cycle is None:
            raise HTTPException(
                status_code=404,
                detail=f"UAT cycle '{cycle_id}' not found in project '{proj}'",
            )
        out = {**cycle, "cycle": cycle}
        if include_executions:
            execs = qc_uat.list_uat_executions(proj, cycle_id)
            out["executions"] = execs
        return out
    except Exception as exc:
        return _handle_domain_error(exc, "get_uat_cycle_detail")


@router.post("/uat/cycles/{cycle_id}/clone")
async def post_clone_uat_cycle(
    cycle_id: str,
    req: CloneUATCycleRequest,
    request: Request,
):
    """Clone an existing UAT cycle for regression/retest loops."""
    _check_read_only()
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="uat:write",
        project_id=req.project_id,
    )
    actor = _actor_meta(account)
    try:
        cloned = qc_uat.clone_uat_cycle(
            project_id=proj,
            source_cycle_id=cycle_id,
            name=req.name or "",
            mode=req.mode,
            new_release_tag=req.new_release_tag,
            impacted_requirement_ids=req.impacted_requirement_ids,
            actor_username=actor["actor_username"],
            actor_role=actor["actor_role"],
            actor_persona=actor["actor_persona"],
            auth_method=actor["auth_method"],
        )
        return {**cloned, "cycle": cloned}
    except Exception as exc:
        return _handle_domain_error(exc, "post_clone_uat_cycle")


@router.post("/uat/cycles/{cycle_id}/signoff")
async def post_signoff_uat_cycle(
    cycle_id: str,
    req: SignoffUATCycleRequest,
    request: Request,
):
    """Internal QC sign-off on a UAT cycle (enforces P0 gate & seed-token block)."""
    _check_read_only()
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="uat:signoff",
        project_id=req.project_id,
        block_default_seed_token=True,
    )
    actor = _actor_meta(account)
    try:
        updated = qc_uat.signoff_uat_cycle(
            project_id=proj,
            cycle_id=cycle_id,
            actor_username=actor["actor_username"],
            decision=req.decision,
            force_override=req.force_override,
            notes=req.notes,
            has_default_token=actor["has_default_token"],
            actor_role=actor["actor_role"],
            actor_persona=actor["actor_persona"],
            auth_method=actor["auth_method"],
        )
        return {**updated, "cycle": updated}
    except Exception as exc:
        return _handle_domain_error(exc, "post_signoff_uat_cycle")


@router.post("/uat/cycles/{cycle_id}/sync-rtm-links")
async def post_sync_uat_cycle_rtm_links(
    cycle_id: str,
    request: Request,
    req: Optional[SyncRTMLinksRequest] = None,
    project_id: Optional[str] = Query(default=None),
):
    """Idempotently sync requirement links from UAT executions and QC test sets for a cycle's project/branch."""
    _check_read_only()
    body_proj = str(req.project_id or "").strip() if req is not None else ""
    query_proj = str(project_id or "").strip()
    if body_proj and query_proj and body_proj != query_proj:
        raise HTTPException(
            status_code=400,
            detail="Conflicting project_id values in request body and query parameter.",
        )
    raw_proj = body_proj or query_proj
    eff_proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        project_id=raw_proj,
    )
    if account is not None:
        eff_role = str(
            account.get("effective_project_role") or account.get("role") or ""
        ).strip().lower()
        eff_caps = set(
            account.get("effective_project_capabilities")
            or account.get("capabilities")
            or []
        )
        if eff_role != "admin" and not ({"uat:write", "req:write"} & eff_caps):
            detail = (
                "Permission denied: Missing required capability 'uat:write' or 'req:write'."
            )
            auth._record_capability_denial(
                account,
                request,
                project_id=eff_proj,
                source_id=None,
                reason="missing_capability",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)
    actor = _actor_meta(account)["actor_username"]
    try:
        cycle = qc_uat.get_uat_cycle(eff_proj, cycle_id)
        if cycle is None:
            raise HTTPException(
                status_code=404,
                detail=f"UAT cycle '{cycle_id}' not found in project '{eff_proj}'",
            )
        cycle_branch = (
            (str(req.branch or "").strip() if req is not None else "")
            or str(cycle.get("branch") or "main").strip()
            or "main"
        )
        sync_result = await asyncio.to_thread(
            ba_rtm.sync_requirement_links_from_uat_and_sets,
            eff_proj,
            branch=cycle_branch,
            actor=actor,
        )
        return {"status": "ok", "cycle_id": cycle_id, **sync_result}
    except Exception as exc:
        return _handle_domain_error(exc, "post_sync_uat_cycle_rtm_links")


# ---------------------------------------------------------------------------
# UAT Execution Endpoints
# ---------------------------------------------------------------------------


@router.get("/uat/cycles/{cycle_id}/executions")
async def get_uat_cycle_executions(
    cycle_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
    status: Optional[str] = Query(default=None),
    priority: Optional[str] = Query(default=None),
):
    """List UAT executions within a cycle."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    try:
        cycle = qc_uat.get_uat_cycle(proj, cycle_id)
        if cycle is None:
            raise HTTPException(
                status_code=404,
                detail=f"UAT cycle '{cycle_id}' not found in project '{proj}'",
            )
        executions = qc_uat.list_uat_executions(
            project_id=proj,
            cycle_id=cycle_id,
            status=status,
            priority=priority,
        )
        return {
            "project_id": proj,
            "cycle_id": cycle_id,
            "executions": executions,
            "total": len(executions),
        }
    except Exception as exc:
        return _handle_domain_error(exc, "get_uat_cycle_executions")


@router.post("/uat/cycles/{cycle_id}/executions")
async def post_uat_cycle_execution(
    cycle_id: str,
    req: CreateUATExecutionRequest,
    request: Request,
):
    """Add an execution case to a UAT cycle."""
    _check_read_only()
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="uat:write",
        project_id=req.project_id,
    )
    actor = _actor_meta(account)
    eff_exec_by = req.executed_by
    if eff_exec_by is None and account is not None and (req.status or "pending").lower() != "pending":
        eff_exec_by = actor["actor_username"]
    try:
        created = qc_uat.add_uat_execution(
            project_id=proj,
            cycle_id=cycle_id,
            title=req.title,
            priority=req.priority,
            severity=req.severity,
            requirement_id=req.requirement_id,
            test_intent_id=req.test_intent_id,
            expected_result=req.expected_result,
            steps=req.steps,
            status=req.status,
            actual_result=req.actual_result,
            notes=req.notes,
            evidence_artifact_ids=req.evidence_artifact_ids,
            evidence_uri=req.evidence_uri,
            rca_incident_id=req.rca_incident_id,
            external_ticket_ref=req.external_ticket_ref,
            fix_commit_sha=req.fix_commit_sha,
            executed_by=eff_exec_by,
        )
        return {**created, "execution": created}
    except Exception as exc:
        return _handle_domain_error(exc, "post_uat_cycle_execution")


@router.patch("/uat/executions/{exec_id}")
async def patch_uat_execution(
    exec_id: str,
    req: UpdateUATExecutionRequest,
    request: Request,
):
    """Update a UAT execution enforcing mandatory `project_id` isolation."""
    _check_read_only()
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="uat:write",
        project_id=req.project_id,
    )
    actor = _actor_meta(account)
    eff_exec_by = req.executed_by
    if (
        eff_exec_by is None
        and account is not None
        and req.status is not None
        and req.status.strip().lower() in ("pass", "fail", "blocked", "skipped")
    ):
        eff_exec_by = actor["actor_username"]
    try:
        updated = qc_uat.update_uat_execution(
            project_id=proj,
            execution_id=exec_id,
            status=req.status,
            actual_result=req.actual_result,
            evidence_uri=req.evidence_uri,
            rca_incident_id=req.rca_incident_id,
            external_ticket_ref=req.external_ticket_ref,
            fix_commit_sha=req.fix_commit_sha,
            executed_by=eff_exec_by,
            evidence_artifact_ids=req.evidence_artifact_ids,
            notes=req.notes,
            priority=req.priority,
            severity=req.severity,
        )
        return {**updated, "execution": updated}
    except Exception as exc:
        return _handle_domain_error(exc, "patch_uat_execution")


# ---------------------------------------------------------------------------
# Diff-to-Testcase Suggestion Endpoint
# ---------------------------------------------------------------------------


async def _resolve_qa_llm_caller(
    username: str = "system",
    project_id: Optional[str] = None,
    *,
    think: Optional[bool] = False,
    stream_emit: Optional[Any] = None,
):
    """Return `(llm_caller, provider_label)` backed by runtime AI settings when an LLM is configured."""
    eff = get_effective_ai_settings()
    prov = str(eff.get("provider") or "auto").strip().lower() or "auto"
    clean_user = str(username or "").strip() or "system"
    clean_proj = (
        str(project_id).strip()
        if isinstance(project_id, str) and project_id.strip()
        else None
    )
    if prov == "local_rag":
        return None, None
    if prov == "auto":
        try:
            cand = await _select_auto_llm_candidate(eff)
        except Exception:
            return None, None
        if cand is None:
            return None, None
        target_prov, target_eff = cand
    else:
        target_prov, target_eff = prov, dict(eff)
        if target_prov == "gemini" and not target_eff.get("gemini_key"):
            return None, None
        if target_prov == "openai" and not target_eff.get("openai_key"):
            return None, None
        if target_prov == "minimax" and not target_eff.get("minimax_key"):
            return None, None
        if target_prov == "local_ai" and not target_eff.get("local_ai_base_url"):
            return None, None
        if target_prov == "ollama":
            try:
                reachable, models = await _probe_ollama_async(
                    target_eff.get("ollama_url") or "",
                    timeout=0.75,
                )
            except Exception:
                return None, None
            if not reachable:
                return None, None
            if models:
                target_eff["ollama_model"] = _pick_ollama_model(
                    target_eff.get("ollama_model") or "", models
                )
        elif target_prov == "gateway":
            gw_model_name = _resolve_gateway_model_alias(target_eff, project_id=clean_proj)
            if not gw_model_name:
                return None, None
            target_eff["gateway_model"] = gw_model_name
        elif target_prov not in {"gemini", "openai", "minimax", "local_ai", "ollama", "gateway"}:
            return None, None

    model_name = (
        target_eff.get("ollama_model")
        if target_prov == "ollama"
        else (
            target_eff.get("local_ai_model") or "default"
            if target_prov == "local_ai"
            else (
                target_eff.get("gateway_model") or "gateway"
                if target_prov == "gateway"
                else target_eff.get(f"{target_prov}_model") or target_prov
            )
        )
    )
    provider_label = f"{target_prov}:{model_name}"
    secrets_tuple = (
        target_eff.get("gemini_key"),
        target_eff.get("openai_key"),
        target_eff.get("minimax_key"),
        target_eff.get("local_ai_api_key"),
    )

    async def _caller(prompt: str) -> str:
        messages = [
            {
                "role": "system",
                "content": "You are a senior QA/QC engineer. Always respond with strict valid JSON only.",
            },
            {"role": "user", "content": prompt},
        ]
        try:
            is_real_provider_fn = (
                getattr(_call_explicit_provider, "__module__", "")
                == "projectbrain.ai.runtime_settings"
            )
            if stream_emit is not None and is_real_provider_fn and target_prov in ("gateway", "ollama"):
                can_stream = True
                if target_prov == "gateway":
                    from ...gateway import proxy as gateway_proxy

                    can_stream = (
                        getattr(gateway_proxy.invoke_internal_chat, "__module__", "")
                        == "projectbrain.gateway.proxy"
                    )
                if can_stream:
                    chunks: List[str] = []
                    stream_gen = None
                    try:
                        if target_prov == "gateway":
                            stream_gen = _stream_gateway_chat_completion(
                                messages,
                                target_eff,
                                username=clean_user,
                                project_id=clean_proj,
                            )
                        else:
                            validated_ollama = _enforce_local_only_url(
                                "ollama_url", target_eff.get("ollama_url")
                            )
                            adapter = OllamaAdapter(base_url=validated_ollama)
                            ollama_stream_kwargs: Dict[str, Any] = {"max_continuations": 0}
                            if think is not None:
                                ollama_stream_kwargs["think"] = bool(think)
                            stream_gen = adapter.chat_stream(
                                messages, model=model_name, **ollama_stream_kwargs
                            )
                        async for chunk in stream_gen:
                            if not chunk:
                                continue
                            chunks.append(chunk)
                            emitted = stream_emit(chunk)
                            if inspect.isawaitable(emitted):
                                await emitted
                        if chunks:
                            return "".join(chunks)
                    except asyncio.CancelledError:
                        raise
                    except Exception as stream_exc:
                        if chunks:
                            raise stream_exc
                        logger.debug(
                            "Streaming fallback to non-streaming %s in qa_uat: %s",
                            target_prov,
                            sanitize_secret(stream_exc, *secrets_tuple),
                        )
                    finally:
                        aclose_fn = getattr(stream_gen, "aclose", None)
                        if callable(aclose_fn):
                            await aclose_fn()

            call_kwargs: Dict[str, Any] = {}
            try:
                sig_params = inspect.signature(_call_explicit_provider).parameters
                accepts_var_kw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                )
            except (TypeError, ValueError):
                sig_params = {}
                accepts_var_kw = False
            if accepts_var_kw or "username" in sig_params:
                call_kwargs["username"] = clean_user
            if clean_proj is not None and (accepts_var_kw or "project_id" in sig_params):
                call_kwargs["project_id"] = clean_proj
            if think is not None and (accepts_var_kw or "think" in sig_params):
                call_kwargs["think"] = think
            reply, _, _, _ = await _call_explicit_provider(
                target_prov, messages, target_eff, **call_kwargs
            )
            return reply
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            clean_err = sanitize_secret(exc, *secrets_tuple).strip() or type(exc).__name__
            raise RuntimeError(clean_err[:400]) from exc

    return _caller, provider_label


@router.get("/generation-rules")
async def get_generation_rules(
    request: Request,
    project_id: Optional[str] = Query(default=None),
):
    """Return the canonical QC boundary & out-of-bounds generation rulebook (B1..B8)."""
    clean_proj = str(project_id or "").strip() or None
    if clean_proj is not None:
        _authorize_qa(request, min_role="reader", project_id=clean_proj)
    else:
        auth.ensure_auth_schema()
        token = auth.extract_bearer_token(request)
        account: Optional[Dict[str, Any]] = None
        if token:
            account = auth._resolve_token(token, allow_suspended=True, touch_timestamps=True)
            if account and account.get("status") == "disabled":
                raise HTTPException(status_code=401, detail="Invalid or expired token.")
            if account and account.get("status") == "suspended":
                raise HTTPException(status_code=403, detail="Account is suspended.")
        if not account:
            if auth._is_rest_auth_required() or token:
                detail = "Invalid or expired token." if token else "Authentication required."
                raise HTTPException(status_code=401, detail=detail)
        else:
            role = (account.get("role") or "reader").strip().lower()
            caps = set(account.get("capabilities") or [])
            persona = (account.get("primary_persona") or "").strip().lower()
            allowed_projects_str = (account.get("allowed_projects") or "*").strip() or "*"
            if allowed_projects_str == "__none__":
                detail = "Permission denied: Account has no allowed projects ('__none__')."
                auth._record_capability_denial(
                    account,
                    request,
                    project_id=None,
                    source_id=None,
                    reason="project_scope_none",
                    detail=detail,
                )
                raise HTTPException(status_code=403, detail=detail)
            if auth._ROLE_RANK.get(role, 0) < auth._ROLE_RANK.get("reader", 1):
                detail = "Permission denied: Minimum role 'reader' required."
                auth._record_capability_denial(
                    account,
                    request,
                    project_id=None,
                    source_id=None,
                    reason="insufficient_role",
                    detail=detail,
                )
                raise HTTPException(status_code=403, detail=detail)
            if role != "admin" and ("portal:only" in caps or persona == "client"):
                detail = "Permission denied: Client portal-only accounts cannot access QA/UAT endpoints."
                auth._record_capability_denial(
                    account,
                    request,
                    project_id=None,
                    source_id=None,
                    reason="portal_only_blocked",
                    detail=detail,
                )
                raise HTTPException(status_code=403, detail=detail)
    return qc_uat.get_qc_generation_rules()


@router.post("/suggest-testcases-from-diff")
async def post_suggest_testcases_from_diff(
    req: SuggestTestcasesRequest,
    request: Request,
):
    """Generate CanonicalTestIntent drafts from versioned doc diff or raw diff text."""
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="qa:run",
        project_id=req.project_id,
        source_id=req.source_id,
    )
    eff_branch = (req.branch or "main").strip() or "main"
    target_doc_key = str(req.doc_key or "").strip()
    eff_diff_text = req.raw_diff if req.raw_diff is not None else req.diff_text
    if isinstance(eff_diff_text, str) and not eff_diff_text.strip():
        eff_diff_text = None

    # When explicit raw_diff/diff_text is supplied without changed_units/diff_result,
    # pass from_version/to_version as None unless raw diff is absent so raw diff parses directly.
    use_from_ver = req.from_version
    use_to_ver = req.to_version
    if eff_diff_text and not req.changed_units and req.diff_result is None:
        use_from_ver = None
        use_to_ver = None

    try:
        if account is not None and target_doc_key:
            username = str(account.get("username") or "anonymous").strip() or "anonymous"
            role = str(account.get("role") or "collaborator").strip().lower() or "collaborator"
            persona = str(account.get("primary_persona") or "qc").strip().lower() or "qc"
            if not doc_scope_engine.is_doc_authorized(
                proj,
                target_doc_key,
                username=username,
                role=role,
                persona=persona,
                branch=eff_branch,
                source_id=req.source_id,
                approved_only=False,
            ):
                raise HTTPException(
                    status_code=403,
                    detail=f"Permission denied: document '{target_doc_key}' is restricted by M9 document ACL.",
                )

        username = str((account or {}).get("username") or "anonymous").strip() or "anonymous"
        persona = str((account or {}).get("primary_persona") or "qc").strip().lower() or "qc"
        rule_query = " ".join(
            part for part in [target_doc_key, str(eff_diff_text or "")[:800]] if part
        ).strip()
        applied_rules = await _retrieve_applied_learned_rules(
            project_id=proj,
            query=rule_query or target_doc_key or "testcase",
            source_id=req.source_id,
            doc_key=target_doc_key or None,
            persona="qc" if persona == "developer" else persona,
            visibility_filter=None,
            source_surface="diff_to_tests",
            actor_username=username,
        )

        if req.use_llm:
            _enforce_qa_llm_rate_limit(request, account, "qa_llm_generation")
        llm_username = str((account or {}).get("username") or "system").strip() or "system"
        llm_caller, llm_label = (
            (await _resolve_qa_llm_caller(username=llm_username, project_id=proj))
            if req.use_llm
            else (None, None)
        )
        result = await qc_uat.suggest_testcases_from_diff(
            project_id=proj,
            doc_key=req.doc_key,
            from_version=use_from_ver,
            to_version=use_to_ver,
            branch=eff_branch,
            source_id=req.source_id,
            diff_result=req.diff_result,
            changed_units=req.changed_units,
            diff_text=eff_diff_text,
            use_llm=req.use_llm,
            max_cases=max(1, min(int(req.max_cases or 30), 100)),
            llm_caller=llm_caller,
            llm_provider_label=llm_label,
            learned_rules=applied_rules,
            include_boundary_rules=req.include_boundary_rules,
        )
        raw_tcs = [dict(tc) for tc in (result.get("testcases") or []) if isinstance(tc, dict)]
        validated_tcs, sanity_warnings = qc_uat.validate_generated_testcases(raw_tcs)
        return {
            "project_id": proj,
            "doc_key": req.doc_key,
            "branch": req.branch or "main",
            "source_id": req.source_id,
            **result,
            "testcases": validated_tcs,
            "total": len(validated_tcs),
            "sanity_warnings": sanity_warnings,
            "applied_learned_rules": applied_rules,
            "boundary_rules_applied": _boundary_rules_applied_meta(req.include_boundary_rules),
        }
    except Exception as exc:
        return _handle_domain_error(exc, "post_suggest_testcases_from_diff")


async def _prepare_generate_testcases_context(
    req: GenerateTestcasesRequest,
    request: Request,
) -> Dict[str, Any]:
    """Validate RBAC, read-only guards, template, M9 ACL scope, context docs, and rate limit for testcase generation."""
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="qa:run",
        project_id=req.project_id,
        source_id=req.source_id,
    )
    has_auto_add = bool(req.auto_add_to_cycle and str(req.target_cycle_id or "").strip())
    if has_auto_add or req.save_as_set:
        _check_read_only()
    if has_auto_add:
        _authorize_qa_mutation(
            request,
            project_id=req.project_id,
            capability="uat:write",
            source_id=req.source_id,
        )
    if req.save_as_set and account is not None:
        eff_role = str(
            account.get("effective_project_role") or account.get("role") or ""
        ).strip().lower()
        persona = str(account.get("primary_persona") or "").strip().lower()
        mem_role = str(account.get("project_membership_role") or "").strip().lower()
        if eff_role != "admin" and (
            persona in ("client", "auditor", "trainee")
            or mem_role in ("kb_reader", "doc_reader")
        ):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Restricted roles cannot save QC testcase sets.",
            )

    auth_account = account if account is not None else auth.get_authenticated_account(request)
    username = str((auth_account or {}).get("username") or "anonymous").strip() or "anonymous"
    llm_username = str((auth_account or {}).get("username") or "system").strip() or "system"
    role = str((auth_account or {}).get("role") or "collaborator").strip().lower() or "collaborator"
    persona = str((auth_account or {}).get("primary_persona") or "qc").strip().lower() or "qc"
    eff_branch = (req.branch or "main").strip() or "main"
    safe_max_cases = max(1, min(int(req.max_cases or 25), 100))
    clean_prompt = str(req.prompt or "").strip()

    effective_template: Optional[Dict[str, Any]] = None
    template_schema_prompt: Optional[str] = None
    template_applied: Optional[Dict[str, Any]] = None
    req_tpl_id = str(req.template_id or "").strip() or None
    if req_tpl_id:
        template_hub.get_hub_template(req_tpl_id, project_id=proj)
    try:
        resolved_tpl = template_hub.resolve_effective_template(
            proj,
            template_id=req_tpl_id,
            template_key=req.template_key,
            target_persona="qc",
            doc_role="test_plan",
        )
        if req_tpl_id and resolved_tpl is None:
            raise template_hub.TemplateNotFoundError(
                f"Template '{req_tpl_id}' not found or inactive in project '{proj}'."
            )
        if resolved_tpl:
            effective_template = resolved_tpl
            tpl_schema = resolved_tpl.get("schema_json")
            tpl_prompt = template_hub.format_template_prompt_block(
                resolved_tpl.get("markdown_template"),
                tpl_schema if isinstance(tpl_schema, dict) else {},
                nonce=uuid.uuid4().hex[:12],
            )
            template_schema_prompt = tpl_prompt or None
            template_applied = {
                "id": resolved_tpl.get("id"),
                "template_key": resolved_tpl.get("template_key"),
                "format_type": resolved_tpl.get("format_type"),
                "title": resolved_tpl.get("title"),
            }
    except template_hub.TemplateHubError:
        if req_tpl_id or req.template_key:
            raise
    except Exception as tpl_exc:
        if req_tpl_id or req.template_key:
            logger.warning(
                "Failed to resolve requested template in generate-testcases: %s",
                tpl_exc,
            )
            raise
        else:
            logger.debug(
                "No default QC template resolved in generate-testcases: %s",
                tpl_exc,
            )

    requested_doc_keys = _merge_qa_doc_keys(req.doc_key, req.doc_keys, req.doc_versions)
    scope = doc_scope_engine.resolve_effective_doc_scope(
        proj,
        username=username,
        role=role,
        persona=persona,
        branch=eff_branch,
        source_id=req.source_id,
        working_set_id=req.working_set_id,
        doc_keys=requested_doc_keys,
        use_active_working_set=req.use_active_working_set,
        approved_only=False,
    )

    allowed_list = scope.get("allowed_doc_keys")
    allowed_set: Optional[Set[str]] = (
        {str(k).strip() for k in allowed_list if str(k).strip()}
        if allowed_list is not None
        else None
    )
    denied_set: Set[str] = {
        str(k).strip() for k in (scope.get("denied_doc_keys") or []) if str(k).strip()
    }

    def _is_dk_allowed(dk: str) -> bool:
        if dk in denied_set:
            return False
        if allowed_set is not None:
            return dk in allowed_set
        return True

    is_diff_mode = bool(
        (req.doc_key or "").strip()
        and (req.from_version or "").strip()
        and (req.to_version or "").strip()
    )

    used_documents: List[Dict[str, Any]] = []
    source_symbol_labels: List[str] = []
    mode = "diff" if is_diff_mode else "unified"
    default_doc_key: Optional[str] = None
    default_doc_version: Optional[str] = None
    target_dk: Optional[str] = None
    combined_text = ""
    applied_rules: List[Dict[str, Any]] = []

    if is_diff_mode:
        target_dk = str(req.doc_key).strip()
        is_auth = _is_dk_allowed(target_dk) and doc_scope_engine.is_doc_authorized(
            proj,
            target_dk,
            username=username,
            role=role,
            persona=persona,
            branch=eff_branch,
            source_id=req.source_id,
            approved_only=False,
        )
        if not is_auth:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: document '{target_dk}' is restricted by M9 document ACL.",
            )
        default_doc_key = target_dk
        default_doc_version = str(req.to_version).strip()
        used_documents.append(
            {
                "doc_key": target_dk,
                "from_version": str(req.from_version).strip(),
                "to_version": str(req.to_version).strip(),
                "version": str(req.to_version).strip(),
            }
        )
        if req.use_llm:
            _enforce_qa_llm_rate_limit(request, account, "qa_llm_generation")
    else:
        selected_doc_keys: List[str] = []
        if requested_doc_keys:
            selected_doc_keys = [dk for dk in requested_doc_keys if _is_dk_allowed(dk)]
            if not selected_doc_keys and scope.get("revoked_count", 0) > 0 and not clean_prompt:
                raise HTTPException(
                    status_code=403,
                    detail="Permission denied: all requested documents are restricted by M9 document ACL.",
                )
        elif allowed_set is not None:
            selected_doc_keys = sorted(allowed_set)[:10]
        elif clean_prompt:
            triage = doc_scope_engine.discover_relevant_documents(
                proj,
                query=clean_prompt,
                username=username,
                role=role,
                persona=persona,
                branch=eff_branch,
                source_id=req.source_id,
                approved_only=False,
                top_k=5,
            )
            for cand in triage.get("candidates") or []:
                dk = str(cand.get("doc_key") or "").strip()
                if dk and _is_dk_allowed(dk) and dk not in selected_doc_keys:
                    selected_doc_keys.append(dk)

        doc_sections: List[str] = []
        pinned_map = req.doc_versions if isinstance(req.doc_versions, dict) else {}

        for dk in selected_doc_keys:
            eff_ver = str(pinned_map.get(dk) or "").strip() or _resolve_latest_doc_version(
                proj, dk, branch=eff_branch, source_id=req.source_id
            )
            if not eff_ver:
                continue
            try:
                content_res = doc_versioning.get_document_content(
                    project_id=proj,
                    doc_key=dk,
                    version=eff_ver,
                    branch=eff_branch,
                    source_id=req.source_id,
                    format="markdown",
                    unit_offset=0,
                    unit_limit=25,
                )
            except Exception as exc:
                logger.debug(
                    "Skipping document '%s'@'%s' in generate-testcases: %s",
                    dk,
                    eff_ver,
                    exc,
                )
                continue

            md = str(content_res.get("markdown_content") or "").strip()
            title = str(content_res.get("title") or dk)
            used_documents.append(
                {
                    "doc_key": dk,
                    "version": eff_ver,
                    "title": title,
                    "source_id": str(content_res.get("source_id") or req.source_id or "__default__"),
                    "branch": str(content_res.get("branch") or eff_branch),
                }
            )
            if md:
                doc_sections.append(f"## {title} ({dk} @ {eff_ver})\n{md[:8000]}")

        if used_documents:
            default_doc_key = used_documents[0]["doc_key"]
            default_doc_version = used_documents[0]["version"]

        if req.include_source_code:
            sym_query = clean_prompt or " ".join(selected_doc_keys)
            if sym_query.strip():
                raw_nodes = lookup_project_graph_matches(
                    sym_query,
                    f"{proj}:{eff_branch}",
                    limit=12,
                    source_id=req.source_id,
                    include_shared_docs=True,
                    relation_depth=1,
                )
                filtered_nodes = _filter_graph_nodes_by_doc_scope(
                    list(raw_nodes or []),
                    scope,
                    project_id=proj,
                    branch=eff_branch,
                    source_id=req.source_id,
                )
                sym_lines: List[str] = []
                for node in filtered_nodes[:12]:
                    label = str(node.get("label") or node.get("id") or "").strip()
                    if not label:
                        continue
                    src_file = str(node.get("source_file") or "").strip()
                    kind = str(node.get("kind") or "symbol").strip()
                    sym_display = f"{label} ({src_file})" if src_file else label
                    if sym_display not in source_symbol_labels:
                        source_symbol_labels.append(sym_display)
                    sym_lines.append(
                        f"- Must verify `{label}` (`{kind}`) in `{src_file or 'codebase'}` handles valid and invalid inputs."
                    )
                if sym_lines:
                    doc_sections.append("## Source Code & Architecture Symbols\n" + "\n".join(sym_lines))

        if clean_prompt:
            doc_sections.append(f"## QC Focus & Prompt Requirements\n- {clean_prompt}")

        combined_text = "\n\n".join(s for s in doc_sections if s.strip()).strip()
        if combined_text:
            rule_query = " ".join(
                p for p in [clean_prompt, default_doc_key or "", combined_text[:600]] if p
            ).strip()
            applied_rules = await _retrieve_applied_learned_rules(
                project_id=proj,
                query=rule_query,
                source_id=req.source_id,
                doc_key=default_doc_key,
                persona="qc" if persona == "developer" else persona,
                visibility_filter=None,
                source_surface="diff_to_tests",
                actor_username=username,
            )
            if req.use_llm:
                _enforce_qa_llm_rate_limit(request, account, "qa_llm_generation")

    return {
        "proj": proj,
        "account": account,
        "auth_account": auth_account,
        "username": username,
        "llm_username": llm_username,
        "role": role,
        "persona": persona,
        "eff_branch": eff_branch,
        "safe_max_cases": safe_max_cases,
        "clean_prompt": clean_prompt,
        "effective_template": effective_template,
        "template_schema_prompt": template_schema_prompt,
        "template_applied": template_applied,
        "scope": scope,
        "is_diff_mode": is_diff_mode,
        "mode": mode,
        "target_dk": target_dk,
        "default_doc_key": default_doc_key,
        "default_doc_version": default_doc_version,
        "used_documents": used_documents,
        "source_symbol_labels": source_symbol_labels,
        "combined_text": combined_text,
        "applied_rules": applied_rules,
    }


def _finalize_generated_testcases(
    req: GenerateTestcasesRequest,
    ctx: Dict[str, Any],
    raw_result: Dict[str, Any],
) -> Dict[str, Any]:
    """Normalize, bind symbols, validate 6 QC rules, optionally persist executions/sets, and shape response payload."""
    proj = ctx["proj"]
    username = ctx["username"]
    eff_branch = ctx["eff_branch"]
    safe_max_cases = ctx["safe_max_cases"]
    effective_template = ctx["effective_template"]
    template_applied = ctx["template_applied"]
    scope = ctx["scope"]
    is_diff_mode = ctx["is_diff_mode"]
    mode = ctx["mode"]
    default_doc_key = ctx["default_doc_key"]
    default_doc_version = ctx["default_doc_version"]
    used_documents = ctx["used_documents"]
    source_symbol_labels = ctx["source_symbol_labels"]
    applied_rules = ctx["applied_rules"]

    raw_testcases = list(raw_result.get("testcases") or [])[:safe_max_cases]
    normalized_testcases = [
        _normalize_generated_testcase(
            tc,
            default_doc_key=default_doc_key,
            default_doc_version=default_doc_version,
            source_symbols=[],
        )
        for tc in raw_testcases
        if isinstance(tc, dict)
    ]

    if source_symbol_labels:
        normalized_testcases = qc_uat.bind_symbols_per_testcase(
            normalized_testcases,
            source_symbol_labels,
            max_per_case=4,
        )
        for tc in normalized_testcases:
            if not tc.get("source_symbols") and tc.get("doc_key"):
                doc_ctx_tc = {
                    "title": str(tc.get("doc_key") or "").replace("_", " ").replace("-", " "),
                    "description": "",
                    "steps": [],
                    "expected_result": "",
                    "linked_requirements": [],
                }
                doc_bound = qc_uat.bind_symbols_per_testcase(
                    [doc_ctx_tc],
                    source_symbol_labels,
                    max_per_case=2,
                )
                if doc_bound and doc_bound[0].get("source_symbols"):
                    tc["source_symbols"] = doc_bound[0]["source_symbols"]

    normalized_testcases, sanity_warnings = qc_uat.validate_generated_testcases(
        normalized_testcases
    )

    cycle_id = str(req.target_cycle_id or "").strip()
    has_auto_add = bool(req.auto_add_to_cycle and cycle_id)
    added_executions: List[Dict[str, Any]] = []
    if has_auto_add:
        for tc in normalized_testcases:
            linked_reqs = tc.get("linked_requirements")
            req_id = (
                str(linked_reqs[0]).strip()
                if isinstance(linked_reqs, list) and linked_reqs
                else None
            )
            note_parts: List[str] = []
            if tc.get("doc_key"):
                ref = (
                    f"{tc['doc_key']}@{tc['doc_version']}"
                    if tc.get("doc_version")
                    else str(tc["doc_key"])
                )
                note_parts.append(f"Doc: {ref}")
            if tc.get("category"):
                note_parts.append(f"Category: {tc['category']}")
            created_exec = qc_uat.add_uat_execution(
                project_id=proj,
                cycle_id=cycle_id,
                title=tc["title"],
                priority=tc["priority"],
                severity=tc["severity"],
                requirement_id=req_id,
                test_intent_id=tc.get("intent_id"),
                expected_result=tc["expected_result"],
                steps=tc["steps"],
                status="pending",
                notes=" | ".join(note_parts),
            )
            added_executions.append(created_exec)

    saved_set_id: Optional[str] = None
    if req.save_as_set:
        eff_author = str(req.author_member or "").strip() or username
        eff_set_title = str(req.set_title or "").strip() or (
            f"AI Testcases ({default_doc_key})" if default_doc_key else f"AI Testcases ({proj})"
        )
        saved_set = qc_compare.save_testcase_set(
            proj,
            title=eff_set_title,
            author_member=eff_author,
            testcases=normalized_testcases,
            branch=eff_branch,
            source_id=str(req.source_id or "__default__"),
            source_type="ai_generated",
            source_ref=(
                f"{default_doc_key}@{default_doc_version}"
                if (default_doc_key and default_doc_version)
                else (default_doc_key or "")
            ),
            template_id=effective_template.get("id") if effective_template else None,
            created_by=username,
        )
        saved_set_id = saved_set.get("id") or None

    return {
        "project_id": proj,
        "branch": eff_branch,
        "source_id": req.source_id,
        "mode": mode,
        "testcases": normalized_testcases,
        "total": len(normalized_testcases),
        "used_documents": used_documents,
        "source_symbols": source_symbol_labels,
        "sanity_warnings": sanity_warnings,
        "applied_learned_rules": applied_rules if not is_diff_mode else [],
        "active_scope": scope,
        "provider_used": raw_result.get("provider_used", "heuristic_local"),
        "fallback_reason": raw_result.get("fallback_reason", ""),
        "target_cycle_id": cycle_id if has_auto_add else None,
        "added_executions": added_executions,
        "added_count": len(added_executions),
        "template_applied": template_applied,
        "saved_set_id": saved_set_id,
        "boundary_rules_applied": _boundary_rules_applied_meta(req.include_boundary_rules),
    }


async def _run_generate_testcases_synthesis(
    req: GenerateTestcasesRequest,
    ctx: Dict[str, Any],
    *,
    llm_caller: Any,
    llm_label: Optional[str],
) -> Dict[str, Any]:
    if ctx["is_diff_mode"]:
        return await qc_uat.suggest_testcases_from_diff(
            project_id=ctx["proj"],
            doc_key=ctx["target_dk"],
            from_version=str(req.from_version).strip(),
            to_version=str(req.to_version).strip(),
            branch=ctx["eff_branch"],
            source_id=req.source_id,
            use_llm=req.use_llm,
            max_cases=ctx["safe_max_cases"],
            llm_caller=llm_caller,
            llm_provider_label=llm_label,
            template_schema_prompt=ctx["template_schema_prompt"],
            include_boundary_rules=req.include_boundary_rules,
        )
    if ctx["combined_text"]:
        return await qc_uat.suggest_testcases_from_diff(
            project_id=ctx["proj"],
            doc_key=ctx["default_doc_key"] or (req.doc_key or "unified_spec"),
            diff_text=ctx["combined_text"],
            use_llm=req.use_llm,
            max_cases=ctx["safe_max_cases"],
            llm_caller=llm_caller,
            llm_provider_label=llm_label,
            learned_rules=ctx["applied_rules"],
            template_schema_prompt=ctx["template_schema_prompt"],
            include_boundary_rules=req.include_boundary_rules,
        )
    return {
        "testcases": [],
        "total": 0,
        "provider_used": "heuristic_local",
        "fallback_reason": "no_authorized_context",
    }


def _split_provider_label(label: Optional[str]) -> Tuple[str, str]:
    raw = str(label or "heuristic_local").strip() or "heuristic_local"
    if ":" in raw:
        prov_part, model_part = raw.split(":", 1)
        return (prov_part.strip() or raw), (model_part.strip() or raw)
    return raw, raw


@router.post("/generate-testcases")
async def post_generate_testcases(
    req: GenerateTestcasesRequest,
    request: Request,
):
    """Unified QC Testcase Generator supporting Diff mode, Doc Version + Source Code + Prompt mode, M9 ACL, and optional UAT cycle insertion."""
    try:
        ctx = await _prepare_generate_testcases_context(req, request)
        should_resolve_llm = bool(req.use_llm and (ctx["is_diff_mode"] or ctx["combined_text"]))
        llm_caller, llm_label = (
            (
                await _resolve_qa_llm_caller(
                    username=ctx["llm_username"],
                    project_id=ctx["proj"],
                )
            )
            if should_resolve_llm
            else (None, None)
        )
        raw_result = await _run_generate_testcases_synthesis(
            req,
            ctx,
            llm_caller=llm_caller,
            llm_label=llm_label,
        )
        return _finalize_generated_testcases(req, ctx, raw_result)
    except Exception as exc:
        return _handle_domain_error(exc, "post_generate_testcases")


@router.post("/generate-testcases/stream")
async def post_generate_testcases_stream(
    req: GenerateTestcasesRequest,
    request: Request,
):
    """Stream Unified QC Testcase Generation over SSE (`meta` -> `delta` -> `done` / `error`) with disconnect cancellation."""
    try:
        ctx = await _prepare_generate_testcases_context(req, request)
    except Exception as exc:
        return _handle_domain_error(exc, "post_generate_testcases_stream")

    async def _event_generator() -> AsyncIterator[str]:
        t0 = time.perf_counter()
        gen_task: Optional[asyncio.Task[Dict[str, Any]]] = None
        try:
            should_resolve_llm = bool(
                req.use_llm and (ctx["is_diff_mode"] or ctx["combined_text"])
            )
            event_queue: asyncio.Queue[Tuple[str, Dict[str, Any]]] = asyncio.Queue()

            async def _emit_token(chunk: str) -> None:
                await event_queue.put(
                    ("delta", {"text": chunk, "phase": "generating", "progress": 65})
                )

            llm_caller, llm_label = (
                (
                    await _resolve_qa_llm_caller(
                        username=ctx["llm_username"],
                        project_id=ctx["proj"],
                        stream_emit=_emit_token,
                    )
                )
                if should_resolve_llm
                else (None, None)
            )
            meta_provider, meta_model = _split_provider_label(llm_label)
            yield _format_sse_event(
                "meta",
                {
                    "project_id": ctx["proj"],
                    "doc_key": ctx["default_doc_key"] or req.doc_key,
                    "template_id": (
                        ctx["effective_template"].get("id")
                        if ctx["effective_template"]
                        else None
                    ),
                    "boundary_rules_count": (
                        len(qc_uat.QC_BOUNDARY_GENERATION_RULES)
                        if req.include_boundary_rules
                        else 0
                    ),
                    "provider": meta_provider,
                    "model": meta_model,
                    "phase": "preparing",
                },
            )
            if await request.is_disconnected():
                return

            yield _format_sse_event(
                "delta",
                {
                    "text": "Retrieving scoped docs & glossary...\n",
                    "phase": "retrieving",
                    "progress": 15,
                },
            )
            if await request.is_disconnected():
                return

            rules_msg = (
                "Applying B1-B8 boundary rules & template...\n"
                if req.include_boundary_rules
                else "Applying template & context rules...\n"
            )
            yield _format_sse_event(
                "delta",
                {
                    "text": rules_msg,
                    "phase": "rules",
                    "progress": 35,
                },
            )
            if await request.is_disconnected():
                return

            yield _format_sse_event(
                "delta",
                {
                    "text": f"Synthesizing test cases via {meta_provider}/{meta_model}...\n",
                    "phase": "generating",
                    "progress": 55,
                },
            )

            async def _run_synthesis_task() -> Dict[str, Any]:
                try:
                    result = await _run_generate_testcases_synthesis(
                        req,
                        ctx,
                        llm_caller=llm_caller,
                        llm_label=llm_label,
                    )
                    await event_queue.put(("internal_done", {"result": result}))
                    return result
                except asyncio.CancelledError:
                    raise
                except Exception as task_exc:
                    await event_queue.put(("internal_error", {"exc": task_exc}))
                    return {}

            gen_task = asyncio.create_task(_run_synthesis_task())
            raw_result: Optional[Dict[str, Any]] = None
            while True:
                if await request.is_disconnected():
                    gen_task.cancel()
                    try:
                        await gen_task
                    except (asyncio.CancelledError, Exception):
                        pass
                    return
                try:
                    ev_kind, ev_data = await asyncio.wait_for(
                        event_queue.get(), timeout=0.25
                    )
                except asyncio.TimeoutError:
                    continue
                if ev_kind == "delta":
                    yield _format_sse_event("delta", ev_data)
                elif ev_kind == "internal_done":
                    raw_result = ev_data["result"]
                    break
                elif ev_kind == "internal_error":
                    raise ev_data["exc"]

            if await request.is_disconnected():
                return

            yield _format_sse_event(
                "delta",
                {
                    "text": "Validating 6 QC rules...\n",
                    "phase": "validating",
                    "progress": 88,
                },
            )
            if await request.is_disconnected():
                return

            payload = _finalize_generated_testcases(req, ctx, raw_result or {})
            eff_provider_used = str(payload.get("provider_used") or "heuristic_local")
            _, eff_model_used = _split_provider_label(eff_provider_used)
            sanity_warnings = payload.get("sanity_warnings") or []
            done_payload = {
                **payload,
                "validation": {
                    "valid": not any(
                        isinstance(w, dict)
                        and str(w.get("severity") or "").lower() == "error"
                        for w in sanity_warnings
                    ),
                    "warning_count": len(sanity_warnings),
                    "warnings": sanity_warnings,
                },
                "model_used": eff_model_used,
                "auto_added_count": int(payload.get("added_count") or 0),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
            yield _format_sse_event("done", done_payload)
        except (asyncio.CancelledError, GeneratorExit):
            if gen_task is not None and not gen_task.done():
                gen_task.cancel()
                try:
                    await gen_task
                except (asyncio.CancelledError, Exception):
                    pass
            raise
        except Exception as exc:
            if isinstance(exc, HTTPException):
                err_msg = sanitize_secret(exc.detail)
                err_code = f"http_{exc.status_code}"
            elif isinstance(
                exc,
                (
                    qc_compare.QcCompareError,
                    template_hub.TemplateHubError,
                    qc_uat.ValidationError,
                    qc_uat.NotFoundError,
                    qc_uat.ConflictError,
                    qc_uat.GovernancePermissionError,
                    doc_governance.ValidationError,
                    doc_governance.NotFoundError,
                    doc_governance.ConflictError,
                    doc_governance.GovernancePermissionError,
                    ValueError,
                    PermissionError,
                    LookupError,
                ),
            ):
                err_msg = sanitize_secret(exc)
                err_code = str(getattr(exc, "code", None) or type(exc).__name__)
            else:
                correlation_id = uuid.uuid4().hex[:12]
                logger.exception(
                    "Unhandled error in qa_uat route 'post_generate_testcases_stream' [correlation_id=%s]",
                    correlation_id,
                )
                err_msg = f"Internal server error (ref: {correlation_id})."
                err_code = "internal_error"
            yield _format_sse_event("error", {"error": err_code, "detail": err_msg})
        finally:
            if gen_task is not None and not gen_task.done():
                gen_task.cancel()
                try:
                    await gen_task
                except (asyncio.CancelledError, Exception):
                    pass

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/export-testcases-xlsx")
async def post_export_testcases_xlsx(
    req: ExportTestcasesXlsxRequest,
    request: Request,
):
    """Export generated QC testcases to a formula-neutralized Excel (.xlsx) workbook."""
    proj, _ = _authorize_qa(
        request,
        min_role="reader",
        capability="export:download",
        project_id=req.project_id,
    )
    safe_proj = sanitize_project_slug(proj)
    raw_title = str(req.title or "testcases").strip() or "testcases"
    try:
        safe_title_slug = sanitize_project_slug(raw_title)
    except HTTPException:
        safe_title_slug = "testcases"
    safe_filename = sanitize_download_filename(f"{safe_title_slug}_{safe_proj}.xlsx")
    if not safe_filename.lower().endswith(".xlsx"):
        safe_filename = f"{safe_filename}.xlsx"

    try:
        req_tpl_id = str(req.template_id or "").strip() or None
        if req_tpl_id:
            template_hub.get_hub_template(req_tpl_id, project_id=proj)
        resolved_tpl: Optional[Dict[str, Any]] = None
        try:
            resolved_tpl = template_hub.resolve_effective_template(
                proj,
                template_id=req_tpl_id,
                template_key=req.template_key,
                target_persona="qc",
                doc_role="test_plan",
            )
            if req_tpl_id and resolved_tpl is None:
                raise template_hub.TemplateNotFoundError(
                    f"Template '{req_tpl_id}' not found or inactive in project '{proj}'."
                )
        except Exception as tpl_exc:
            if req_tpl_id or req.template_key:
                raise
            logger.debug("No default QC xlsx template resolved: %s", tpl_exc)

        if (
            resolved_tpl is not None
            and str(resolved_tpl.get("format_type") or "").strip().lower() == "xlsx"
        ):
            tpl_bytes, _media, _fname = await asyncio.to_thread(
                template_hub.read_template_bytes,
                resolved_tpl,
            )
            export_rows: List[Dict[str, Any]] = []
            for idx, tc in enumerate(req.testcases or [], start=1):
                if not isinstance(tc, dict):
                    continue
                row_copy = dict(tc)
                if not req.include_extra_fields:
                    row_copy.pop("extra_fields", None)
                if not str(row_copy.get("case_id") or "").strip():
                    row_copy["case_id"] = str(row_copy.get("intent_id") or f"TC-{idx:03d}")
                if not str(row_copy.get("doc_ref") or "").strip():
                    dk = str(row_copy.get("doc_key") or "").strip()
                    ver = str(row_copy.get("doc_version") or "").strip()
                    row_copy["doc_ref"] = f"{dk}@{ver}" if (dk and ver) else dk
                export_rows.append(row_copy)
            tpl_schema = resolved_tpl.get("schema_json")
            xlsx_bytes = await asyncio.to_thread(
                template_hub.render_xlsx_template,
                tpl_bytes,
                variables={"title": raw_title, "project_name": proj},
                rows=export_rows,
                schema=tpl_schema if isinstance(tpl_schema, dict) else {},
            )
        else:
            xlsx_bytes = await asyncio.to_thread(
                _build_testcases_xlsx,
                raw_title,
                list(req.testcases or []),
            )
        return StreamingResponse(
            io.BytesIO(xlsx_bytes),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=_safe_download_headers(safe_filename),
        )
    except Exception as exc:
        return _handle_domain_error(exc, "post_export_testcases_xlsx")


# ---------------------------------------------------------------------------
# Unified RCA Triage Endpoints
# ---------------------------------------------------------------------------


@router.get("/rca/incidents")
async def get_rca_incidents(
    request: Request,
    project_id: str = Query(..., min_length=1),
    status: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    fault_domain: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    """List unified RCA incidents for a project from `v3_rca_incidents`."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    try:
        incidents = qc_uat.list_rca_incidents(
            project_id=proj,
            status=status,
            severity=severity,
            fault_domain=fault_domain,
            limit=limit,
        )
        return {"project_id": proj, "incidents": incidents, "total": len(incidents)}
    except Exception as exc:
        return _handle_domain_error(exc, "get_rca_incidents")


@router.patch("/rca/incidents/{incident_id}")
async def patch_rca_incident(
    incident_id: str,
    req: UpdateRCAIncidentRequest,
    request: Request,
):
    """Update unified RCA incident status, severity, ticket ref, or UAT link."""
    _check_read_only()
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="qa:rca",
        project_id=req.project_id,
    )
    actor = _actor_meta(account)
    try:
        updated = qc_uat.update_rca_incident(
            project_id=proj,
            incident_id=incident_id,
            status=req.status,
            severity=req.severity,
            external_ticket_ref=req.external_ticket_ref,
            uat_execution_id=req.uat_execution_id,
            resolved_at=req.resolved_at,
            actor_username=actor["actor_username"],
        )
        return {**updated, "incident": updated}
    except Exception as exc:
        return _handle_domain_error(exc, "patch_rca_incident")


@router.post("/rca/incidents/{incident_id}/push-ticket")
async def post_push_rca_incident_ticket(
    incident_id: str,
    req: PushRCATicketRequest,
    request: Request,
):
    """Push an RCA incident to a configured TrackerBridgePlugin and link ticket ref."""
    _check_read_only()
    proj, account = _authorize_qa(
        request,
        min_role="collaborator",
        capability="tracker:push",
        project_id=req.project_id,
    )
    actor = _actor_meta(account)
    tracker_choice = (req.tracker_id or req.provider or "").strip()
    if not tracker_choice:
        raise HTTPException(status_code=400, detail="tracker_id or provider is required")

    try:
        from .plugins_v3 import (
            _enforce_odc_tracker_url,
            _get_registry_and_bind_db,
            _resolve_tracker_plugin,
        )

        qc_uat._ensure_project_root_tables(proj, write=True)
        inc_row = db.fetchone(
            "SELECT * FROM v3_rca_incidents WHERE incident_id = ? AND project_id = ?",
            (incident_id, proj),
        )
        if inc_row is None:
            raise qc_uat.NotFoundError(
                f"RCA incident '{incident_id}' not found in project '{proj}'"
            )

        reg = _get_registry_and_bind_db(project_id=proj)
        tracker_plugin = _resolve_tracker_plugin(reg, tracker_choice, proj)
        pid = tracker_plugin.metadata.plugin_id
        eff_cfg = reg.get_effective_config(pid, project_id=proj)

        inc = qc_uat._rca_row_to_dict(inc_row)
        eff_uat_exec_id = req.uat_execution_id or inc.get("uat_execution_id")
        issue_payload: Dict[str, Any] = dict(req.payload or {})
        issue_payload.setdefault(
            "title",
            req.title
            or f"[RCA {inc.get('fault_domain') or 'Defect'}] "
            f"{str(inc.get('normalized_signature') or incident_id)[:72]}",
        )
        issue_payload.setdefault(
            "description",
            req.description or str(inc.get("normalized_signature") or incident_id),
        )
        issue_payload.setdefault("severity", inc.get("severity") or "medium")
        issue_payload.setdefault("priority", inc.get("severity") or "medium")
        issue_payload.setdefault("issue_type", "Bug")
        issue_payload["incident_id"] = incident_id
        if req.project_ref:
            issue_payload.setdefault("project_ref", req.project_ref)
        if req.labels is not None:
            issue_payload.setdefault("labels", req.labels)

        _enforce_odc_tracker_url(
            tracker_plugin,
            eff_cfg,
            payload=issue_payload,
            project_id=proj,
            request=request,
            action="qa_push_ticket",
        )

        if hasattr(tracker_plugin, "acreate_issue"):
            result = await tracker_plugin.acreate_issue(proj, issue_payload, config=eff_cfg)
        else:
            result = tracker_plugin.create_issue(proj, issue_payload)

        ext_ref = str(result.get("external_ref") or f"{pid}:{incident_id}")
        updated_inc = qc_uat.update_rca_incident(
            project_id=proj,
            incident_id=incident_id,
            status=req.status or "triaged",
            external_ticket_ref=ext_ref,
            uat_execution_id=eff_uat_exec_id,
            actor_username=actor["actor_username"],
        )
        if eff_uat_exec_id and ext_ref:
            db.execute(
                "UPDATE uat_executions SET external_ticket_ref = ?, updated_at = ? "
                "WHERE id = ? AND project_id = ?",
                (ext_ref, int(time.time() * 1000), eff_uat_exec_id, proj),
            )
            db.commit()

        return {
            "status": "ok",
            "plugin_id": pid,
            "project_id": proj,
            "external_ref": ext_ref,
            "tracker_result": result,
            "incident": updated_inc,
        }
    except Exception as exc:
        return _handle_domain_error(exc, "post_push_rca_incident_ticket")


# ---------------------------------------------------------------------------
# Multi-Member Test Case Sets & Comparison Endpoints (Pillar 1)
# ---------------------------------------------------------------------------


def _get_compare_llm_rate_limit() -> int:
    raw = os.getenv("PB_COMPARE_LLM_RATE_LIMIT", "").strip()
    try:
        return max(1, int(raw)) if raw else 20
    except ValueError:
        return 20


def _uat_cycle_to_compare_source(project_id: str, cycle_id: str) -> Dict[str, Any]:
    cid = str(cycle_id or "").strip()
    cycle = qc_uat.get_uat_cycle(project_id, cid)
    if cycle is None:
        raise qc_compare.QcCompareNotFoundError(
            f"UAT cycle '{cid}' not found in project '{project_id}'."
        )
    executions = qc_uat.list_uat_executions(project_id, cid)
    items: List[Dict[str, Any]] = []
    for ex in executions:
        if not isinstance(ex, dict):
            continue
        items.append(
            {
                "case_id": str(ex.get("test_intent_id") or ex.get("id") or ""),
                "title": str(ex.get("title") or ""),
                "priority": str(ex.get("priority") or "P2"),
                "severity": str(ex.get("severity") or "medium"),
                "steps": ex.get("steps") or [],
                "expected_result": str(ex.get("expected_result") or ""),
                "requirement_id": str(ex.get("requirement_id") or ""),
                "notes": str(ex.get("notes") or ""),
            }
        )
    label = str(cycle.get("name") or cycle.get("cycle_code") or cid).strip() or cid
    author = f"UAT:{str(cycle.get('cycle_code') or label).strip()}"
    return {
        "set_id": cid,
        "label": label,
        "author_member": author,
        "source_type": "uat_cycle",
        "testcases": items,
    }


def _extract_inline_sources(
    inline_sources: Optional[List[Dict[str, Any]]],
    inline_testcases: Optional[List[Any]],
) -> List[Dict[str, Any]]:
    collected: List[Dict[str, Any]] = []
    if inline_sources:
        if not isinstance(inline_sources, list):
            raise qc_compare.QcCompareValidationError(
                "inline_sources must be a list.",
                code="invalid_inline_sources",
            )
        for idx, src in enumerate(inline_sources, start=1):
            if not isinstance(src, dict):
                raise qc_compare.QcCompareValidationError(
                    "Each entry in inline_sources must be an object.",
                    code="invalid_inline_sources",
                )
            author = str(src.get("author_member") or src.get("label") or f"member_{idx}").strip()
            label = str(src.get("label") or author).strip()
            raw_tcs = src.get("testcases")
            if not isinstance(raw_tcs, list):
                raise qc_compare.QcCompareValidationError(
                    f"inline_sources[{idx - 1}].testcases must be a list.",
                    code="invalid_testcases",
                )
            collected.append(
                {
                    "set_id": str(src.get("set_id") or ""),
                    "label": label,
                    "author_member": author,
                    "source_type": str(src.get("source_type") or "upload"),
                    "testcases": raw_tcs,
                }
            )
    if inline_testcases:
        if not isinstance(inline_testcases, list):
            raise qc_compare.QcCompareValidationError(
                "inline_testcases must be a list.",
                code="invalid_inline_testcases",
            )
        if all(isinstance(entry, dict) and "testcases" in entry for entry in inline_testcases):
            for idx, src in enumerate(inline_testcases, start=1):
                author = str(
                    src.get("author_member") or src.get("label") or f"inline_{idx}"
                ).strip()
                label = str(src.get("label") or author).strip()
                raw_tcs = src.get("testcases")
                if not isinstance(raw_tcs, list):
                    raise qc_compare.QcCompareValidationError(
                        f"inline_testcases[{idx - 1}].testcases must be a list.",
                        code="invalid_testcases",
                    )
                collected.append(
                    {
                        "set_id": str(src.get("set_id") or ""),
                        "label": label,
                        "author_member": author,
                        "source_type": str(src.get("source_type") or "upload"),
                        "testcases": raw_tcs,
                    }
                )
        else:
            collected.append(
                {
                    "set_id": "",
                    "label": "inline",
                    "author_member": "inline",
                    "source_type": "upload",
                    "testcases": inline_testcases,
                }
            )
    return collected


@router.get("/testcase-sets")
async def get_testcase_sets(
    request: Request,
    project_id: str = Query(..., min_length=1),
    branch: Optional[str] = Query(default=None),
    author_member: Optional[str] = Query(default=None),
    source_type: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
):
    """List saved QC testcase sets for a project (metadata only)."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    try:
        sets = qc_compare.list_testcase_sets(
            proj,
            branch=branch,
            author_member=author_member,
            source_type=source_type,
            limit=limit,
        )
        return {"project_id": proj, "total": len(sets), "sets": sets}
    except Exception as exc:
        return _handle_domain_error(exc, "get_testcase_sets")


@router.post("/testcase-sets", status_code=201)
async def post_testcase_set(req: CreateTestcaseSetRequest, request: Request):
    """Create and persist a normalized QC testcase set."""
    proj, account = _authorize_qa_mutation(
        request,
        project_id=req.project_id,
        capability="qa:run",
        source_id=req.source_id,
    )
    actor = _actor_meta(account)
    try:
        req_tpl_id = str(req.template_id or "").strip() or None
        if req_tpl_id:
            template_hub.get_hub_template(req_tpl_id, project_id=proj)
        saved = qc_compare.save_testcase_set(
            proj,
            title=req.title,
            author_member=req.author_member,
            testcases=req.testcases,
            branch=req.branch,
            source_id=req.source_id,
            source_type=req.source_type,
            source_ref=req.source_ref or "",
            template_id=req_tpl_id,
            header_mapping=req.header_mapping,
            metadata=req.metadata,
            created_by=actor["actor_username"],
        )
        return JSONResponse(status_code=201, content={**saved, "set": saved})
    except Exception as exc:
        return _handle_domain_error(exc, "post_testcase_set")


@router.post("/testcase-sets/upload", status_code=201)
async def post_upload_testcase_set(
    request: Request,
    file: UploadFile = File(...),
    project_id: str = Form(..., min_length=1),
    branch: str = Form(default="main"),
    source_id: str = Form(default="__default__"),
    title: Optional[str] = Form(default=None),
    author_member: str = Form(..., min_length=1),
    sheet_name: Optional[str] = Form(default=None),
    header_row: Optional[str] = Form(default=None),
    template_id: Optional[str] = Form(default=None),
    source_ref: Optional[str] = Form(default=None),
):
    """Upload and parse a `.xlsx`/`.csv`/`.json`/`.md`/`.docx` testcase file into a saved set."""
    proj, account = _authorize_qa_mutation(
        request,
        project_id=project_id,
        capability="qa:run",
        source_id=source_id,
    )
    actor = _actor_meta(account)
    try:
        req_tpl_id = str(template_id or "").strip() or None
        if req_tpl_id:
            template_hub.get_hub_template(req_tpl_id, project_id=proj)
        clean_author = str(author_member or "").strip()
        if not clean_author:
            raise qc_compare.QcCompareValidationError(
                "author_member is required.",
                code="missing_author_member",
            )
        fname = str(file.filename or "").strip()
        if not fname:
            raise qc_compare.QcCompareValidationError(
                "Filename is required.",
                code="missing_filename",
            )
        eff_header_row = _parse_optional_int(header_row, field_name="header_row")
        raw_bytes = await _read_upload_bounded(file, qc_compare._get_max_compare_bytes())
        items, header_map, warnings = await asyncio.to_thread(
            qc_compare.parse_testcase_file,
            fname,
            raw_bytes,
            author_member=clean_author,
            sheet_name=(sheet_name.strip() if isinstance(sheet_name, str) and sheet_name.strip() else None),
            header_row=eff_header_row,
        )
        if not items:
            raise qc_compare.QcCompareValidationError(
                "No valid test cases could be parsed from the uploaded file.",
                code="empty_testcases",
            )
        eff_title = str(title or "").strip() or Path(fname).stem or "Uploaded Test Cases"
        saved = qc_compare.save_testcase_set(
            proj,
            title=eff_title,
            author_member=clean_author,
            testcases=items,
            branch=branch,
            source_id=source_id,
            source_type="upload",
            source_filename=fname,
            source_ref=source_ref or "",
            template_id=req_tpl_id,
            header_mapping=header_map,
            created_by=actor["actor_username"],
        )
        return JSONResponse(
            status_code=201,
            content={
                "set": saved,
                "detected_headers": header_map,
                "warnings": warnings,
            },
        )
    except Exception as exc:
        return _handle_domain_error(exc, "post_upload_testcase_set")


@router.get("/testcase-sets/sample")
async def get_testcase_set_sample(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    format: str = Query(default="xlsx"),
    lang: str = Query(default="vi"),
):
    """Download a multilingual (`.xlsx` or `.csv`) sample QC test case template."""
    _authorize_qa(
        request,
        min_role="reader",
        project_id=project_id,
        require_project_id=False,
    )
    try:
        data_bytes, media_type, filename = await asyncio.to_thread(
            qc_compare.generate_testcase_sample_bytes,
            format,
            lang=lang,
        )
        return StreamingResponse(
            io.BytesIO(data_bytes),
            media_type=media_type,
            headers=_safe_download_headers(filename),
        )
    except Exception as exc:
        return _handle_domain_error(exc, "get_testcase_set_sample")


@router.get("/testcase-sets/{set_id}")
async def get_testcase_set_detail(
    set_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Fetch full details and normalized testcases of a saved set."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    try:
        tc_set = qc_compare.get_testcase_set(proj, set_id)
        return {**tc_set, "set": tc_set}
    except Exception as exc:
        return _handle_domain_error(exc, "get_testcase_set_detail")


@router.patch("/testcase-sets/{set_id}")
async def patch_testcase_set_endpoint(
    set_id: str,
    req: UpdateTestcaseSetRequest,
    request: Request,
):
    """Update metadata or testcases of a saved QC testcase set atomically."""
    proj, _ = _authorize_qa_mutation(
        request,
        project_id=req.project_id,
        capability="qa:run",
    )
    try:
        updated = qc_compare.update_testcase_set(
            proj,
            set_id,
            title=req.title,
            author_member=req.author_member,
            add_testcases=req.add_testcases,
            remove_indices=req.remove_indices,
            remove_case_ids=req.remove_case_ids,
            replace_testcases=req.replace_testcases,
        )
        return {**updated, "set": updated}
    except Exception as exc:
        return _handle_domain_error(exc, "patch_testcase_set_endpoint")


@router.delete("/testcase-sets/{set_id}")
async def delete_testcase_set_endpoint(
    set_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Delete a saved QC testcase set scoped to `project_id`."""
    proj, _ = _authorize_qa_mutation(
        request,
        project_id=project_id,
        capability="qa:run",
    )
    try:
        deleted = qc_compare.delete_testcase_set(proj, set_id)
        if not deleted:
            raise qc_compare.QcCompareNotFoundError(
                f"Test case set '{set_id}' not found in project '{proj}'."
            )
        return {"status": "deleted", "id": set_id}
    except Exception as exc:
        return _handle_domain_error(exc, "delete_testcase_set_endpoint")


@router.post("/compare", status_code=201)
async def post_compare_testcases(request: Request):
    """Compare 2..20 testcase sources (sets, UAT cycles, uploaded files, inline testcases)."""
    content_type = str(request.headers.get("content-type") or "").lower()
    parse_warnings: List[str] = []
    uploaded_sources: List[Dict[str, Any]] = []
    query_background = _parse_bool_flag(
        request.query_params.get("background"),
        default=False,
    )
    body_background = False

    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            raw_meta = form.get("meta_json")
            meta: Dict[str, Any] = {}
            if isinstance(raw_meta, str) and raw_meta.strip():
                try:
                    loaded_meta = json.loads(raw_meta)
                except json.JSONDecodeError as exc:
                    raise qc_compare.QcCompareValidationError(
                        f"Invalid meta_json: {exc}",
                        code="invalid_meta_json",
                    ) from exc
                if not isinstance(loaded_meta, dict):
                    raise qc_compare.QcCompareValidationError(
                        "meta_json must be a JSON object.",
                        code="invalid_meta_json",
                    )
                meta = loaded_meta

            project_id = str(meta.get("project_id") or form.get("project_id") or "").strip()
            branch = str(meta.get("branch") or form.get("branch") or "main").strip() or "main"
            source_id = str(
                meta.get("source_id") or form.get("source_id") or "__default__"
            ).strip() or "__default__"
            title = str(meta.get("title") or form.get("title") or "").strip()
            raw_threshold = meta.get("similarity_threshold")
            if raw_threshold is None or raw_threshold == "":
                raw_threshold = form.get("similarity_threshold")
            similarity_threshold = (
                float(raw_threshold)
                if raw_threshold not in (None, "")
                else qc_compare.DEFAULT_SIMILARITY_THRESHOLD
            )
            raw_tiebreak = meta.get("use_llm_tiebreak")
            if raw_tiebreak is None:
                raw_tiebreak = form.get("use_llm_tiebreak")
            use_llm_tiebreak = _parse_bool_flag(raw_tiebreak, default=False)
            raw_bg = meta.get("background")
            if raw_bg is None:
                raw_bg = form.get("background")
            body_background = _parse_bool_flag(raw_bg, default=False)
            match_strategy = str(
                meta.get("match_strategy")
                or form.get("match_strategy")
                or "hybrid_deterministic"
            ).strip().lower()
            set_ids = list(meta.get("set_ids") or [])
            cycle_ids = list(meta.get("cycle_ids") or []) + list(meta.get("uat_cycle_ids") or [])
            inline_sources = meta.get("inline_sources")
            inline_testcases = meta.get("inline_testcases")
            raw_sheet_name = meta.get("sheet_name") or form.get("sheet_name")
            sheet_name = (
                str(raw_sheet_name).strip()
                if isinstance(raw_sheet_name, str) and raw_sheet_name.strip()
                else None
            )
            raw_header_row = meta.get("header_row")
            if raw_header_row in (None, ""):
                raw_header_row = form.get("header_row")
            header_row = _parse_optional_int(raw_header_row, field_name="header_row")

            raw_use_proj_reqs = meta.get("use_project_requirements")
            if raw_use_proj_reqs is None:
                raw_use_proj_reqs = form.get("use_project_requirements")
            use_project_requirements = _parse_bool_flag(raw_use_proj_reqs, default=False)

            raw_ref_doc_key = meta.get("reference_doc_key")
            if raw_ref_doc_key in (None, ""):
                raw_ref_doc_key = form.get("reference_doc_key")
            reference_doc_key = (
                str(raw_ref_doc_key).strip()
                if isinstance(raw_ref_doc_key, str) and raw_ref_doc_key.strip()
                else None
            )

            raw_ref_req_ids = meta.get("reference_requirement_ids")
            if raw_ref_req_ids is None:
                raw_form_req_ids = form.get("reference_requirement_ids")
                if isinstance(raw_form_req_ids, str) and raw_form_req_ids.strip():
                    try:
                        raw_ref_req_ids = json.loads(raw_form_req_ids)
                    except json.JSONDecodeError as exc:
                        raise qc_compare.QcCompareValidationError(
                            f"Invalid reference_requirement_ids: {exc}",
                            code="invalid_reference_requirement_ids",
                        ) from exc
            if raw_ref_req_ids is not None and not isinstance(raw_ref_req_ids, list):
                raise qc_compare.QcCompareValidationError(
                    "reference_requirement_ids must be a list of strings.",
                    code="invalid_reference_requirement_ids",
                )
            reference_requirement_ids = (
                [str(r).strip() for r in raw_ref_req_ids if str(r or "").strip()]
                if raw_ref_req_ids
                else None
            )

            proj, account = _authorize_qa_mutation(
                request,
                project_id=project_id,
                capability="qa:run",
                source_id=source_id,
            )

            authors: List[str] = []
            raw_authors = form.get("authors_json")
            if isinstance(raw_authors, str) and raw_authors.strip():
                try:
                    loaded_authors = json.loads(raw_authors)
                except json.JSONDecodeError as exc:
                    raise qc_compare.QcCompareValidationError(
                        f"Invalid authors_json: {exc}",
                        code="invalid_authors_json",
                    ) from exc
                if not isinstance(loaded_authors, list):
                    raise qc_compare.QcCompareValidationError(
                        "authors_json must be a JSON list.",
                        code="invalid_authors_json",
                    )
                authors = [str(a or "").strip() for a in loaded_authors]

            raw_files = form.getlist("files") or form.getlist("file")
            file_items = [
                f for f in raw_files if hasattr(f, "filename") and hasattr(f, "read")
            ]
            if len(file_items) > qc_compare.MAX_COMPARE_SOURCES:
                raise qc_compare.QcCompareValidationError(
                    f"Too many uploaded files (max {qc_compare.MAX_COMPARE_SOURCES}).",
                    code="invalid_source_count",
                )
            max_file_bytes = qc_compare._get_max_compare_bytes()
            for idx, uf in enumerate(file_items):
                fname = str(uf.filename or "").strip()
                if not fname:
                    raise qc_compare.QcCompareValidationError(
                        f"Uploaded file #{idx + 1} is missing a filename.",
                        code="missing_filename",
                    )
                author = (
                    authors[idx]
                    if idx < len(authors) and authors[idx]
                    else (Path(fname).stem or f"member_{idx + 1}")
                )
                raw_bytes = await _read_upload_bounded(uf, max_file_bytes)
                items, _hmap, f_warnings = await asyncio.to_thread(
                    qc_compare.parse_testcase_file,
                    fname,
                    raw_bytes,
                    author_member=author,
                    sheet_name=sheet_name,
                    header_row=header_row,
                )
                parse_warnings.extend(f"{author}:{w}" for w in f_warnings)
                uploaded_sources.append(
                    {
                        "set_id": "",
                        "label": fname,
                        "author_member": author,
                        "source_type": "upload",
                        "testcases": items,
                    }
                )
        else:
            try:
                raw_body = await request.json()
            except Exception as exc:
                raise qc_compare.QcCompareValidationError(
                    f"Invalid JSON request body: {exc}",
                    code="invalid_json",
                ) from exc
            try:
                req = CompareTestcasesRequest.model_validate(raw_body)
            except PydanticValidationError as exc:
                return JSONResponse(
                    status_code=422,
                    content={"detail": exc.errors(), "error": "validation_error"},
                )
            proj, account = _authorize_qa_mutation(
                request,
                project_id=req.project_id,
                capability="qa:run",
                source_id=req.source_id,
            )
            branch = req.branch
            source_id = req.source_id
            title = str(req.title or "").strip()
            similarity_threshold = float(req.similarity_threshold)
            use_llm_tiebreak = bool(req.use_llm_tiebreak)
            body_background = bool(req.background)
            match_strategy = str(req.match_strategy or "hybrid_deterministic").strip().lower()
            set_ids = list(req.set_ids or [])
            cycle_ids = list(req.cycle_ids or []) + list(req.uat_cycle_ids or [])
            inline_sources = req.inline_sources
            inline_testcases = req.inline_testcases
            use_project_requirements = bool(req.use_project_requirements)
            reference_doc_key = (
                str(req.reference_doc_key).strip()
                if req.reference_doc_key and str(req.reference_doc_key).strip()
                else None
            )
            reference_requirement_ids = (
                [str(r).strip() for r in req.reference_requirement_ids if str(r or "").strip()]
                if req.reference_requirement_ids
                else None
            )

        sources: List[Dict[str, Any]] = []
        for sid in set_ids:
            clean_sid = str(sid or "").strip()
            if not clean_sid:
                continue
            tc_set = qc_compare.get_testcase_set(proj, clean_sid)
            sources.append(
                {
                    "set_id": clean_sid,
                    "label": str(tc_set.get("title") or clean_sid),
                    "author_member": str(tc_set.get("author_member") or clean_sid),
                    "source_type": str(tc_set.get("source_type") or "upload"),
                    "testcases": tc_set.get("testcases") or [],
                }
            )
        for cid in cycle_ids:
            clean_cid = str(cid or "").strip()
            if not clean_cid:
                continue
            sources.append(_uat_cycle_to_compare_source(proj, clean_cid))
        sources.extend(uploaded_sources)
        sources.extend(_extract_inline_sources(inline_sources, inline_testcases))

        if (
            len(sources) < qc_compare.MIN_COMPARE_SOURCES
            or len(sources) > qc_compare.MAX_COMPARE_SOURCES
        ):
            raise qc_compare.QcCompareValidationError(
                f"Comparison requires between {qc_compare.MIN_COMPARE_SOURCES} and "
                f"{qc_compare.MAX_COMPARE_SOURCES} sources (got {len(sources)}).",
                code="invalid_source_count",
            )

        if (
            not math.isfinite(similarity_threshold)
            or similarity_threshold <= 0.0
            or similarity_threshold > 1.0
        ):
            raise qc_compare.QcCompareValidationError(
                "similarity_threshold must be in (0.0, 1.0].",
                code="invalid_similarity_threshold",
            )
        if match_strategy not in qc_compare.VALID_MATCH_STRATEGIES:
            raise qc_compare.QcCompareValidationError(
                f"Invalid match_strategy '{match_strategy}'. "
                f"Must be one of: {', '.join(sorted(qc_compare.VALID_MATCH_STRATEGIES))}",
                code="invalid_match_strategy",
            )
        if reference_requirement_ids and len(reference_requirement_ids) > 500:
            raise qc_compare.QcCompareValidationError(
                "reference_requirement_ids exceeds maximum of 500 entries.",
                code="too_many_reference_requirement_ids",
            )

        reference_requirements: List[Dict[str, Any]] = []
        seen_ref_keys: Set[str] = set()

        def _append_ref_reqs(items: List[Dict[str, Any]]) -> None:
            for it in items:
                if not isinstance(it, dict):
                    continue
                rk = str(
                    it.get("id") or it.get("req_code") or it.get("title") or ""
                ).strip().lower()
                if rk and rk in seen_ref_keys:
                    continue
                if rk:
                    seen_ref_keys.add(rk)
                reference_requirements.append(it)

        eff_branch = (branch or "main").strip() or "main"
        eff_source = source_id if source_id and source_id != "__default__" else None
        run_in_background = bool(query_background or body_background)

        auth_doc_scope: Optional[Dict[str, Any]] = None
        denied_doc_keys: Set[str] = set()
        authorized_doc_keys: Optional[Set[str]] = None
        scope_restricted = False
        is_trainee = False

        if reference_doc_key or use_project_requirements or reference_requirement_ids:
            from . import sources as sources_routes

            is_trainee = sources_routes._is_approved_only_account(account)
            principal = sources_routes._extract_scope_principal(account)
            auth_doc_scope = doc_scope_engine.resolve_authorized_doc_keys(
                proj,
                username=principal["username"],
                role=principal["role"],
                persona=principal["persona"],
                branch=eff_branch,
                source_id=eff_source,
                approved_only=is_trainee,
            )
            denied_doc_keys = {
                str(k).strip()
                for k in (auth_doc_scope.get("denied_doc_keys") or set())
                if str(k).strip()
            }
            raw_auth_keys = auth_doc_scope.get("authorized_doc_keys")
            authorized_doc_keys = (
                {str(k).strip() for k in raw_auth_keys if str(k).strip()}
                if raw_auth_keys is not None
                else None
            )
            scope_restricted = bool(auth_doc_scope.get("restricted"))

        def _filter_reqs_by_doc_acl(reqs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            if auth_doc_scope is None:
                return reqs
            filtered: List[Dict[str, Any]] = []
            for r in reqs:
                if not isinstance(r, dict):
                    continue
                dk = str(r.get("doc_key") or "").strip()
                if dk:
                    if dk in denied_doc_keys:
                        continue
                    if scope_restricted and (
                        authorized_doc_keys is None or dk not in authorized_doc_keys
                    ):
                        continue
                filtered.append(r)
            return filtered

        if reference_doc_key:
            from . import sources as sources_routes

            reference_doc_key = validate_doc_key(reference_doc_key)
            sources_routes._enforce_doc_access(
                proj,
                reference_doc_key,
                account=account,
                branch=eff_branch,
                source_id=eff_source,
                approved_only=is_trainee,
            )
            with tenant_context(proj, _effective_root_branch()):
                doc_req_res = ba_rtm.list_requirements(
                    proj,
                    branch=eff_branch,
                    doc_key=reference_doc_key,
                    limit=500,
                )
            doc_reqs = _filter_reqs_by_doc_acl(
                list(doc_req_res.get("requirements") or [])
            )
            if not doc_reqs:
                used_fallback_src = False
                doc_versions = doc_versioning.list_document_versions(
                    project_id=proj,
                    doc_key=reference_doc_key,
                    branch=eff_branch,
                    source_id=eff_source,
                    include_archived=False,
                    approved_only=is_trainee,
                )
                if not doc_versions and eff_source is not None:
                    used_fallback_src = True
                    doc_versions = doc_versioning.list_document_versions(
                        project_id=proj,
                        doc_key=reference_doc_key,
                        branch=eff_branch,
                        source_id=None,
                        include_archived=False,
                        approved_only=is_trainee,
                    )
                if doc_versions:
                    chosen_ver = next(
                        (
                            v
                            for v in doc_versions
                            if str(v.get("status") or "").strip().lower() == "active"
                        ),
                        doc_versions[0],
                    )
                    ver_str = str(chosen_ver.get("version") or "").strip()
                    ver_src = str(chosen_ver.get("source_id") or "").strip() or eff_source
                    if ver_str:
                        if used_fallback_src or ver_src != eff_source:
                            sources_routes._enforce_doc_access(
                                proj,
                                reference_doc_key,
                                account=account,
                                branch=eff_branch,
                                source_id=ver_src,
                                approved_only=is_trainee,
                            )
                        md_chunks: List[str] = []
                        unit_offset = 0
                        for _page in range(4):
                            content = doc_versioning.get_document_content(
                                project_id=proj,
                                doc_key=reference_doc_key,
                                version=ver_str,
                                branch=eff_branch,
                                source_id=ver_src,
                                unit_offset=unit_offset,
                                unit_limit=500,
                                format="markdown",
                                approved_only=is_trainee,
                            )
                            chunk_md = str(content.get("markdown_content") or "").strip()
                            if chunk_md:
                                md_chunks.append(chunk_md)
                            if not content.get("has_more"):
                                break
                            unit_offset += int(content.get("unit_limit") or 500)
                        doc_reqs = qc_compare.extract_requirements_from_markdown(
                            "\n\n".join(md_chunks),
                            doc_key=reference_doc_key,
                        )
                else:
                    parse_warnings.append(f"reference_doc_not_found:{reference_doc_key}")
            _append_ref_reqs(doc_reqs)

        if use_project_requirements or reference_requirement_ids:
            with tenant_context(proj, _effective_root_branch()):
                proj_req_res = ba_rtm.list_requirements(
                    proj,
                    branch=eff_branch,
                    limit=500,
                )
            proj_reqs = list(proj_req_res.get("requirements") or [])
            if reference_requirement_ids:
                wanted_req_ids = {rid.lower() for rid in reference_requirement_ids}
                proj_reqs = [
                    r
                    for r in proj_reqs
                    if str(r.get("id") or "").strip().lower() in wanted_req_ids
                    or str(r.get("req_code") or "").strip().lower() in wanted_req_ids
                ]
            proj_reqs = _filter_reqs_by_doc_acl(proj_reqs)
            _append_ref_reqs(proj_reqs)

        sync_llm_caller = None
        if use_llm_tiebreak or match_strategy == "hybrid_llm":
            actor_key = str(
                (account or {}).get("username")
                or (request.client.host if request.client else "anonymous")
            )
            _compare_llm_rate_limiter.check_or_raise(
                actor_key,
                "qa_compare_llm",
                limit=_get_compare_llm_rate_limit(),
                window_seconds=60.0,
            )
            loop = asyncio.get_running_loop()
            llm_username = str((account or {}).get("username") or "system").strip() or "system"
            async_llm_caller, _llm_label = await _resolve_qa_llm_caller(
                username=llm_username,
                project_id=proj,
            )
            if async_llm_caller is not None:

                def _sync_llm_bridge(prompt: str) -> str:
                    fut = asyncio.run_coroutine_threadsafe(async_llm_caller(prompt), loop)
                    try:
                        return fut.result(timeout=30.0)
                    except TimeoutError:
                        fut.cancel()
                        raise
                    except Exception:
                        if not fut.done():
                            fut.cancel()
                        raise

                sync_llm_caller = _sync_llm_bridge

        actor = _actor_meta(account)
        uses_llm = bool(sync_llm_caller is not None)

        if run_in_background:
            job = _create_compare_job(
                project_id=proj,
                branch=branch,
                title=title,
                uses_llm=uses_llm,
                created_by=actor["actor_username"],
            )
            job_id = job["job_id"]
            cancel_event: threading.Event = job["cancel_event"]

            def _progress_cb(pct: int, phase: str, message: str) -> None:
                eff_pct = min(int(pct), 99)
                eff_phase = "saving" if int(pct) >= 100 else phase
                eff_msg = "Saving comparison results..." if int(pct) >= 100 else message
                _update_compare_job(
                    job_id,
                    progress=eff_pct,
                    phase=eff_phase,
                    message=eff_msg,
                )

            async def _run_compare_job() -> None:
                try:
                    cmp_result = await asyncio.to_thread(
                        qc_compare.compare_testcase_sources,
                        sources,
                        similarity_threshold=similarity_threshold,
                        match_strategy=match_strategy,
                        use_llm_tiebreak=use_llm_tiebreak,
                        llm_caller=sync_llm_caller,
                        reference_requirements=reference_requirements or None,
                        cancel_event=cancel_event,
                        progress_callback=_progress_cb,
                    )
                    if cancel_event.is_set():
                        _update_compare_job(
                            job_id,
                            status="cancelled",
                            phase="cancelled",
                            message="Cancelled by user",
                        )
                        return
                    all_warnings = list(parse_warnings) + list(cmp_result.get("warnings") or [])
                    if all_warnings:
                        cmp_result["warnings"] = all_warnings
                    saved_bg = await asyncio.to_thread(
                        qc_compare.save_comparison,
                        proj,
                        cmp_result,
                        title=title,
                        branch=branch,
                        source_id=source_id,
                        created_by=actor["actor_username"],
                    )
                    if all_warnings:
                        saved_bg["warnings"] = all_warnings
                    _update_compare_job(
                        job_id,
                        status="completed",
                        progress=100,
                        phase="done",
                        message="Comparison completed.",
                        comparison_id=saved_bg.get("id") or saved_bg.get("comparison_id"),
                        comparison=saved_bg,
                        warnings=all_warnings,
                        uses_llm=bool(
                            (saved_bg.get("summary_metrics") or {}).get("uses_llm", uses_llm)
                        ),
                    )
                except qc_compare.QcCompareCancelledError:
                    _update_compare_job(
                        job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user",
                    )
                except Exception as exc:
                    logger.exception("Background comparison job '%s' failed", job_id)
                    _update_compare_job(
                        job_id,
                        status="failed",
                        phase="failed",
                        message="Comparison failed.",
                        error=str(exc)[:400],
                    )

            task = asyncio.create_task(_run_compare_job())
            _COMPARE_JOB_TASKS.add(task)
            task.add_done_callback(_COMPARE_JOB_TASKS.discard)

            return JSONResponse(
                status_code=202,
                content={
                    "job_id": job_id,
                    "project_id": proj,
                    "status": "running",
                    "progress": 5,
                    "phase": "matching",
                    "uses_llm": uses_llm,
                    "message": "Comparison started in background.",
                },
            )

        cmp_result = await asyncio.to_thread(
            qc_compare.compare_testcase_sources,
            sources,
            similarity_threshold=similarity_threshold,
            match_strategy=match_strategy,
            use_llm_tiebreak=use_llm_tiebreak,
            llm_caller=sync_llm_caller,
            reference_requirements=reference_requirements or None,
        )
        all_warnings = list(parse_warnings) + list(cmp_result.get("warnings") or [])
        if all_warnings:
            cmp_result["warnings"] = all_warnings

        saved = qc_compare.save_comparison(
            proj,
            cmp_result,
            title=title,
            branch=branch,
            source_id=source_id,
            created_by=actor["actor_username"],
        )
        if all_warnings:
            saved["warnings"] = all_warnings
        return JSONResponse(status_code=201, content=saved)
    except Exception as exc:
        return _handle_domain_error(exc, "post_compare_testcases")


@router.get("/compare/jobs")
async def get_compare_jobs(
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """List active and recent background comparison jobs scoped to `project_id`."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    with _COMPARE_JOBS_LOCK:
        jobs = [
            _serialize_compare_job(job, include_comparison=False)
            for job in _COMPARE_JOBS.values()
            if job.get("project_id") == proj
        ]
    jobs.sort(key=lambda j: (int(j.get("created_at") or 0), j.get("job_id") or ""), reverse=True)
    return {"project_id": proj, "total": len(jobs), "jobs": jobs}


@router.get("/compare/jobs/{job_id}")
async def get_compare_job_detail(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Fetch status, progress, and completed comparison payload for a background compare job."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    with _COMPARE_JOBS_LOCK:
        job = _COMPARE_JOBS.get(job_id)
        if job is None or job.get("project_id") != proj:
            raise HTTPException(
                status_code=404,
                detail=f"Comparison job '{job_id}' not found in project '{proj}'.",
            )
        payload = _serialize_compare_job(job, include_comparison=True)
    return payload


@router.post("/compare/jobs/{job_id}/cancel")
async def cancel_compare_job(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Request cancellation of a running background comparison job."""
    proj, _ = _authorize_qa_mutation(
        request,
        project_id=project_id,
        capability="qa:run",
    )
    with _COMPARE_JOBS_LOCK:
        job = _COMPARE_JOBS.get(job_id)
        if job is None or job.get("project_id") != proj:
            raise HTTPException(
                status_code=404,
                detail=f"Comparison job '{job_id}' not found in project '{proj}'.",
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
        _COMPARE_JOBS.move_to_end(job_id)
        return {"job_id": job_id, "status": "cancelling"}


@router.get("/comparisons")
async def get_comparisons(
    request: Request,
    project_id: str = Query(..., min_length=1),
    branch: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
):
    """List saved multi-member testcase comparisons (omitting heavy clusters payload)."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    try:
        comparisons = qc_compare.list_comparisons(
            proj,
            branch=branch,
            status=status,
            limit=limit,
        )
        return {
            "project_id": proj,
            "total": len(comparisons),
            "comparisons": comparisons,
        }
    except Exception as exc:
        return _handle_domain_error(exc, "get_comparisons")


@router.get("/comparisons/{comparison_id}")
async def get_comparison_detail(
    comparison_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Fetch a full testcase comparison including clusters and conflict resolutions."""
    proj, _ = _authorize_qa(request, min_role="reader", project_id=project_id)
    try:
        comp = qc_compare.get_comparison(proj, comparison_id)
        return {**comp, "comparison": comp}
    except Exception as exc:
        return _handle_domain_error(exc, "get_comparison_detail")


@router.patch("/comparisons/{comparison_id}/resolutions")
async def patch_comparison_resolutions(
    comparison_id: str,
    req: PatchResolutionsRequest,
    request: Request,
):
    """Apply conflict resolutions onto comparison clusters."""
    proj, account = _authorize_qa_mutation(
        request,
        project_id=req.project_id,
        capability="qa:run",
    )
    actor = _actor_meta(account)
    try:
        result = qc_compare.apply_comparison_resolutions(
            proj,
            comparison_id,
            [item.model_dump() for item in req.resolutions],
            actor_username=actor["actor_username"],
        )
        return result
    except Exception as exc:
        return _handle_domain_error(exc, "patch_comparison_resolutions")


@router.post("/comparisons/{comparison_id}/merge")
async def post_merge_comparison(
    comparison_id: str,
    req: MergeComparisonRequest,
    request: Request,
):
    """Merge a comparison into a Golden Suite testcase set and optionally push to a UAT cycle."""
    proj, account = _authorize_qa_mutation(
        request,
        project_id=req.project_id,
        capability="qa:run",
    )
    if req.push_to_cycle_id and str(req.push_to_cycle_id).strip():
        _authorize_qa_mutation(
            request,
            project_id=req.project_id,
            capability="uat:write",
        )
    actor = _actor_meta(account)
    try:
        result = qc_compare.merge_comparison_golden_suite(
            proj,
            comparison_id,
            merged_title=req.merged_title,
            include_unanimous=req.include_unanimous,
            include_unique=req.include_unique,
            default_conflict_strategy=req.default_conflict_strategy,
            push_to_cycle_id=req.push_to_cycle_id,
            actor_username=actor["actor_username"],
        )
        return result
    except Exception as exc:
        return _handle_domain_error(exc, "post_merge_comparison")


@router.post("/comparisons/{comparison_id}/export")
async def post_export_comparison(
    comparison_id: str,
    req: ExportComparisonRequest,
    request: Request,
):
    """Export a comparison report or merged Golden Suite as `.xlsx` (or template-filled) or `.md`."""
    proj, _ = _authorize_qa(
        request,
        min_role="reader",
        capability="export:download",
        project_id=req.project_id,
    )
    try:
        fmt = str(req.format or "xlsx").strip().lower().lstrip(".")
        if fmt == "markdown":
            fmt = "md"
        if fmt not in ("xlsx", "md"):
            raise qc_compare.QcCompareValidationError(
                f"Unsupported export format '{req.format}'. Must be 'xlsx' or 'md'.",
                code="invalid_export_format",
            )
        comp = qc_compare.get_comparison(proj, comparison_id)
        safe_proj = sanitize_project_slug(proj)
        raw_title = str(comp.get("title") or comparison_id).strip() or comparison_id
        try:
            safe_title_slug = sanitize_project_slug(raw_title)
        except HTTPException:
            safe_title_slug = "comparison"
        ext = ".xlsx" if fmt == "xlsx" else ".md"
        safe_filename = sanitize_download_filename(f"{safe_title_slug}_{safe_proj}{ext}")
        if not safe_filename.lower().endswith(ext):
            safe_filename = f"{safe_filename}{ext}"

        if fmt == "md":
            md_text = await asyncio.to_thread(
                qc_compare.export_comparison_markdown,
                comp,
                include_merged_only=req.include_merged_only,
            )
            return StreamingResponse(
                io.BytesIO(md_text.encode("utf-8")),
                media_type="text/markdown; charset=utf-8",
                headers=_safe_download_headers(safe_filename),
            )

        tpl: Optional[Dict[str, Any]] = None
        if req.template_id or req.template_key:
            tpl = template_hub.resolve_effective_template(
                proj,
                template_id=req.template_id,
                template_key=req.template_key,
                target_persona="qc",
                doc_role="test_plan",
            )
            if tpl is None:
                raise template_hub.TemplateNotFoundError(
                    "Requested QC export template was not found in this project."
                )

        xlsx_bytes = await asyncio.to_thread(
            qc_compare.export_comparison_xlsx,
            comp,
            template=tpl,
            include_merged_only=req.include_merged_only,
        )
        return StreamingResponse(
            io.BytesIO(xlsx_bytes),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=_safe_download_headers(safe_filename),
        )
    except Exception as exc:
        return _handle_domain_error(exc, "post_export_comparison")


@router.delete("/comparisons/{comparison_id}")
async def delete_comparison_endpoint(
    comparison_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Delete a saved QC comparison scoped to `project_id`."""
    proj, _ = _authorize_qa_mutation(
        request,
        project_id=project_id,
        capability="qa:run",
    )
    try:
        deleted = qc_compare.delete_comparison(proj, comparison_id)
        if not deleted:
            raise qc_compare.QcCompareNotFoundError(
                f"Comparison '{comparison_id}' not found in project '{proj}'."
            )
        return {"status": "deleted", "id": comparison_id}
    except Exception as exc:
        return _handle_domain_error(exc, "delete_comparison_endpoint")
