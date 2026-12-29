# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Translation Studio REST Routes (`/translate/*`) for Project-Brain."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import hashlib
import io
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ...ai.runtime_settings import (
    _CLOUD_LLM_PROVIDERS,
    _call_explicit_provider,
    _pick_ollama_model,
    _probe_ollama_async,
    _select_auto_llm_candidate,
    get_effective_ai_settings,
    is_odc_local_only,
    sanitize_secret,
)
from ...graphify_engine import doc_governance, doc_versioning, translator
from ..security_guards import (
    SlidingWindowRateLimiter,
    resolve_project_jailed_path,
    sanitize_download_filename,
    validate_doc_key,
    validate_upload_bytes,
)
from . import auth, sources
from .pm import _SSE_HEADERS, _format_sse_event

logger = logging.getLogger("server.routes.translate")

router = APIRouter(prefix="/translate", tags=["translate"])

# Dedicated sliding-window rate limiter for translation endpoints.
translate_rate_limiter = SlidingWindowRateLimiter()

_RESTRICTED_PERSONAS = frozenset({"auditor", "trainee"})
_RESTRICTED_MEMBERSHIP_ROLES = frozenset({"kb_reader", "doc_reader"})
_MAX_GLOSSARY_IMPORT_BYTES = 10 * 1024 * 1024
_DEFAULT_TEXT_RATE_LIMIT = 30
_DEFAULT_FILE_RATE_LIMIT = 15
_DEFAULT_RATE_WINDOW_SECONDS = 60.0

# In-memory LRU active background translation job registry (matches qa_uat.py).
_TR_ACTIVE_JOBS_MAX = 200
_TR_ACTIVE_JOBS_LOCK = threading.Lock()
_TR_ACTIVE_JOBS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_TR_ACTIVE_JOB_TASKS: Set[asyncio.Task[Any]] = set()
_TERMINAL_JOB_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


def _prune_active_jobs_locked() -> None:
    while len(_TR_ACTIVE_JOBS) > _TR_ACTIVE_JOBS_MAX:
        evict_key: Optional[str] = None
        for k, v in _TR_ACTIVE_JOBS.items():
            if v.get("status") in _TERMINAL_JOB_STATUSES:
                evict_key = k
                break
        if evict_key is None:
            evict_key = next(iter(_TR_ACTIVE_JOBS))
        _TR_ACTIVE_JOBS.pop(evict_key, None)


def _sanitize_active_job_result(res: Any) -> Any:
    if not isinstance(res, dict):
        return res
    out = dict(res)
    out.pop("output_bytes", None)
    artifact_key = out.pop("output_artifact_key", None)
    if artifact_key is not None or "has_artifact" in out or "download_url" in out:
        out["has_artifact"] = bool(
            out.get("has_artifact") or out.get("download_url") or artifact_key
        )
    return out


def _serialize_active_job(
    job: Dict[str, Any],
    *,
    include_result: bool = False,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "job_id": job["job_id"],
        "bg_job_id": job["job_id"],
        "project_id": job["project_id"],
        "branch": job["branch"],
        "source_id": job["source_id"],
        "input_type": job["input_type"],
        "filename": job.get("filename") or "",
        "status": job["status"],
        "progress": job["progress"],
        "phase": job["phase"],
        "message": job["message"],
        "created_by": job["created_by"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "result_job_id": job.get("result_job_id"),
        "error": job.get("error"),
    }
    if include_result and job["status"] == "completed":
        out["result"] = _sanitize_active_job_result(job.get("result"))
    return out


def _create_active_job(
    *,
    project_id: str,
    branch: str,
    source_id: str,
    input_type: str,
    phase: str,
    message: str,
    created_by: str,
    filename: str = "",
    acl_doc_keys: Optional[Tuple[Tuple[str, Optional[str], str], ...]] = None,
) -> Dict[str, Any]:
    job_id = f"trbg_{uuid.uuid4().hex}"
    now_ms = int(time.time() * 1000)
    job: Dict[str, Any] = {
        "job_id": job_id,
        "bg_job_id": job_id,
        "project_id": project_id,
        "branch": branch,
        "source_id": source_id,
        "input_type": input_type,
        "filename": filename,
        "status": "running",
        "progress": 5,
        "phase": phase,
        "message": message,
        "created_by": created_by,
        "created_at": now_ms,
        "updated_at": now_ms,
        "result": None,
        "result_job_id": None,
        "error": None,
        "cancel_event": threading.Event(),
        "acl_doc_keys": acl_doc_keys,
    }
    with _TR_ACTIVE_JOBS_LOCK:
        _TR_ACTIVE_JOBS[job_id] = job
        _TR_ACTIVE_JOBS.move_to_end(job_id)
        _prune_active_jobs_locked()
    return job


def _update_active_job(job_id: str, **updates: Any) -> None:
    now_ms = int(time.time() * 1000)
    with _TR_ACTIVE_JOBS_LOCK:
        job = _TR_ACTIVE_JOBS.get(job_id)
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
        _TR_ACTIVE_JOBS.move_to_end(job_id)


def _make_progress_callback(job_id: str) -> Callable[[int, str, str], None]:
    def _progress_cb(pct: int, phase: str, message: str) -> None:
        try:
            pct_int = max(0, min(100, int(pct)))
        except (TypeError, ValueError):
            pct_int = 0
        eff_pct = min(pct_int, 99)
        eff_phase = "saving" if pct_int >= 100 else str(phase or "translating")
        eff_msg = (
            "Finalizing translation results..."
            if pct_int >= 100
            else str(message or "")[:300]
        )
        _update_active_job(
            job_id,
            progress=eff_pct,
            phase=eff_phase,
            message=eff_msg,
        )

    return _progress_cb


def _register_bg_task(task: asyncio.Task[Any]) -> None:
    _TR_ACTIVE_JOB_TASKS.add(task)
    task.add_done_callback(_TR_ACTIVE_JOB_TASKS.discard)


def _accepted_bg_response(job: Dict[str, Any]) -> JSONResponse:
    return JSONResponse(
        status_code=202,
        content={
            "bg_job_id": job["job_id"],
            "job_id": job["job_id"],
            "project_id": job["project_id"],
            "input_type": job["input_type"],
            "status": job["status"],
            "progress": job["progress"],
            "phase": job["phase"],
            "message": job["message"],
        },
    )


def _format_bg_failure(exc: Exception, job_id: str) -> Tuple[str, str]:
    if isinstance(
        exc,
        (
            translator.TranslatorError,
            doc_governance.GovernancePermissionError,
            doc_governance.ValidationError,
            doc_governance.NotFoundError,
            doc_governance.ConflictError,
            doc_versioning.ConflictError,
            PermissionError,
            KeyError,
            LookupError,
            ValueError,
        ),
    ):
        msg = str(exc)[:400]
        return msg[:300] or "Translation failed.", msg
    correlation_id = uuid.uuid4().hex[:12]
    logger.exception(
        "Background translation job '%s' failed [correlation_id=%s]",
        job_id,
        correlation_id,
    )
    return (
        "Translation failed.",
        f"Internal server error (correlation_id={correlation_id}).",
    )


def _is_active_job_acl_allowed(
    proj: str,
    acl_doc_keys: Optional[Tuple[Tuple[str, Optional[str], str], ...]],
    account: Optional[Dict[str, Any]],
) -> bool:
    if not acl_doc_keys:
        return True
    is_trainee = _is_trainee_account(account)
    for dk, sid, br in acl_doc_keys:
        try:
            sources._enforce_doc_access(
                proj,
                dk,
                account=account,
                branch=br,
                source_id=sid,
                approved_only=is_trainee,
            )
        except HTTPException as exc:
            if exc.status_code == 403:
                return False
            raise
    return True


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class TranslateTextRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    text: str = ""
    source_lang: str = "auto"
    target_lang: str = "vi"
    tone_preset: str = "technical_spec"
    use_glossary: bool = True
    preserve_markdown: bool = True
    domain_role: str = "general"
    save_job: bool = False
    branch: str = "main"
    source_id: str = "__default__"


class TranslateDmsDocRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    branch: str = "main"
    source_id: Optional[str] = None
    doc_key: str = Field(..., min_length=1)
    version: Optional[str] = "latest"
    source_lang: str = "auto"
    target_lang: str = "vi"
    tone_preset: str = "technical_spec"
    use_glossary: bool = True
    domain_role: str = "general"
    save_as_doc: bool = False
    target_doc_key: Optional[str] = None
    target_title: Optional[str] = None
    target_folder_path: Optional[str] = None
    background: bool = False


class DeltaRetranslateDmsDocRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    translated_doc_key: str = Field(..., min_length=1)
    source_id: Optional[str] = None
    branch: str = "main"
    tone_preset: str = "technical_spec"
    use_glossary: bool = True
    preserve_markdown: bool = True
    background: bool = False


class GlossaryTermRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    source_term: str = Field(..., min_length=1)
    target_term: str = ""
    source_lang: str = "auto"
    target_lang: str = "vi"
    do_not_translate: bool = False
    context_note: str = ""
    domain_role: str = "general"
    case_sensitive: bool = False
    is_active: bool = True


class GlossaryTermUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    source_term: Optional[str] = None
    target_term: Optional[str] = None
    source_lang: Optional[str] = None
    target_lang: Optional[str] = None
    do_not_translate: Optional[bool] = None
    context_note: Optional[str] = None
    domain_role: Optional[str] = None
    case_sensitive: Optional[bool] = None
    is_active: Optional[bool] = None


class AutoExtractGlossaryRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    doc_keys: Optional[List[str]] = Field(default=None, max_length=50)
    branch: str = "main"
    source_id: str = "__default__"
    source_lang: str = "auto"
    target_lang: str = "vi"
    max_candidates: int = Field(default=50, ge=1, le=200)
    use_llm: bool = False


# ---------------------------------------------------------------------------
# Security, RBAC, Rate-Limit & Error Helpers
# ---------------------------------------------------------------------------


def _env_int(name: str, default: int, *, low: int = 1, high: int = 10_000) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(low, min(high, val))


def _env_float(name: str, default: float, *, low: float = 1.0, high: float = 86_400.0) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return max(low, min(high, val))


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


def _authorize_translate(
    request: Request,
    *,
    min_role: str = "reader",
    project_id: Optional[str],
    capability: Optional[str] = None,
    source_id: Optional[str] = None,
    require_project: bool = True,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    proj = (
        _require_project_id(project_id)
        if require_project
        else str(project_id or "").strip()
    )
    eff_source = str(source_id).strip() or None if source_id is not None else None
    account = auth._require_capability(
        request,
        min_role=min_role,
        capability=capability,
        project_id=proj or None,
        source_id=eff_source,
    )
    if account is not None:
        role = str(account.get("role") or "").strip().lower()
        caps = set(account.get("capabilities") or [])
        persona = str(account.get("primary_persona") or "").strip().lower()
        if role != "admin" and ("portal:only" in caps or persona == "client"):
            detail = "Permission denied: Client portal-only accounts cannot access Translation Studio endpoints."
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


def _is_restricted_role(account: Optional[Dict[str, Any]]) -> bool:
    """Return True for read-only/restricted accounts (auditor, trainee, kb_reader, doc_reader)."""
    if account is None:
        return False
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    persona = str(account.get("primary_persona") or "").strip().lower()
    membership_role = str(account.get("project_membership_role") or "").strip().lower()
    return (
        persona in _RESTRICTED_PERSONAS
        or membership_role in _RESTRICTED_MEMBERSHIP_ROLES
    )


def _is_trainee_account(account: Optional[Dict[str, Any]]) -> bool:
    if account is None:
        return False
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    persona = str(account.get("primary_persona") or "").strip().lower()
    return persona == "trainee"


def _actor_username(account: Optional[Dict[str, Any]]) -> str:
    if not account:
        return "system"
    return str(account.get("username") or "system").strip() or "system"


def _scoped_job_creator(account: Optional[Dict[str, Any]]) -> Optional[str]:
    """Return caller username when job visibility must be scoped to own jobs."""
    if _is_restricted_role(account):
        return _actor_username(account)
    return None


def _rate_limit_actor(request: Request, account: Optional[Dict[str, Any]]) -> str:
    if account is not None:
        uname = str(account.get("username") or "").strip()
        if uname:
            return uname
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    return str(host or "anonymous")


def _enforce_rate_limit(
    request: Request,
    account: Optional[Dict[str, Any]],
    bucket: str,
) -> None:
    actor = _rate_limit_actor(request, account)
    window = _env_float(
        "PB_TRANSLATE_RATE_WINDOW_SECONDS", _DEFAULT_RATE_WINDOW_SECONDS
    )
    if bucket == "translate_file":
        limit = _env_int("PB_TRANSLATE_FILE_RATE_LIMIT", _DEFAULT_FILE_RATE_LIMIT)
    else:
        limit = _env_int("PB_TRANSLATE_TEXT_RATE_LIMIT", _DEFAULT_TEXT_RATE_LIMIT)
    translate_rate_limiter.check_or_raise(actor, bucket, limit, window)


def _safe_download_headers(filename: str) -> Dict[str, str]:
    safe_name = sanitize_download_filename(filename or "download")
    return {
        "Content-Disposition": f'attachment; filename="{safe_name}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    }


def _sanitized_error_response(exc: Exception, context: str) -> JSONResponse:
    correlation_id = uuid.uuid4().hex[:12]
    logger.exception(
        "Unhandled error in translate route '%s' [correlation_id=%s]",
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
    if isinstance(exc, translator.TranslatorNotFoundError):
        raise HTTPException(
            status_code=404,
            detail={"error": exc.error_code, "message": str(exc)},
        )
    if isinstance(exc, translator.TranslatorValidationError):
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.error_code, "message": str(exc)},
        )
    if isinstance(exc, translator.TranslatorError):
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.error_code, "message": str(exc)},
        )
    if isinstance(exc, (doc_governance.ConflictError, doc_versioning.ConflictError)):
        raise HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, (doc_governance.GovernancePermissionError, PermissionError)):
        raise HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (doc_governance.NotFoundError, KeyError, LookupError)):
        msg = str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)
        raise HTTPException(status_code=404, detail=msg)
    if isinstance(exc, (doc_governance.ValidationError, ValueError)):
        raise HTTPException(status_code=400, detail=str(exc))
    return _sanitized_error_response(exc, context)


async def _read_upload_bounded(upload: UploadFile, max_bytes: int) -> bytes:
    """Read an uploaded file enforcing ``max_bytes`` without unbounded buffering."""
    buf = bytearray()
    chunk_size = 64 * 1024
    try:
        while True:
            chunk = await upload.read(chunk_size)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise translator.TranslatorValidationError(
                    f"Uploaded file exceeds maximum allowed size ({max_bytes} bytes)"
                )
    finally:
        await upload.close()
    return bytes(buf)


def _strip_file_result(res: Dict[str, Any]) -> Dict[str, Any]:
    """Remove raw binary ``output_bytes`` and internal storage keys before returning JSON."""
    out = dict(res)
    out.pop("output_bytes", None)
    artifact_key = out.pop("output_artifact_key", None)
    out["has_artifact"] = bool(
        out.get("has_artifact") or out.get("download_url") or artifact_key
    )
    return out


def _sanitize_job_response(job: Dict[str, Any]) -> Dict[str, Any]:
    """Strip internal storage keys from job records before returning external HTTP JSON."""
    out = dict(job)
    artifact_key = out.pop("output_artifact_key", None)
    out["has_artifact"] = bool(
        out.get("has_artifact") or out.get("download_url") or artifact_key
    )
    return out


# ---------------------------------------------------------------------------
# LLM Caller Resolution (Graceful Offline Fallback)
# ---------------------------------------------------------------------------


async def _resolve_translation_llm_caller(
    *,
    username: Optional[str] = None,
    project_id: Optional[str] = None,
) -> Tuple[Optional[Callable[..., Any]], Optional[Callable[..., Any]], str, str]:
    """Resolve `(sync_caller, async_caller, provider_used, model_used)`.

    Returns `(None, None, "", "")` whenever no LLM provider is configured,
    allowed, or reachable so callers cleanly degrade to offline glossary mode.
    """
    try:
        eff = get_effective_ai_settings()
    except Exception:
        return None, None, "", ""

    prov = str(eff.get("provider") or "auto").strip().lower() or "auto"
    if prov == "local_rag":
        return None, None, "", ""

    if prov == "auto":
        try:
            cand = await _select_auto_llm_candidate(eff)
        except Exception:
            return None, None, "", ""
        if cand is None:
            return None, None, "", ""
        target_prov, target_eff = cand
        target_eff = dict(target_eff)
    else:
        target_prov, target_eff = prov, dict(eff)
        if is_odc_local_only() and target_prov in _CLOUD_LLM_PROVIDERS:
            return None, None, "", ""
        if target_prov == "gemini" and not target_eff.get("gemini_key"):
            return None, None, "", ""
        if target_prov == "openai" and not target_eff.get("openai_key"):
            return None, None, "", ""
        if target_prov == "minimax" and not target_eff.get("minimax_key"):
            return None, None, "", ""
        if target_prov == "local_ai" and not target_eff.get("local_ai_base_url"):
            return None, None, "", ""
        if target_prov == "ollama":
            try:
                reachable, models = await _probe_ollama_async(
                    target_eff.get("ollama_url") or "",
                    timeout=0.75,
                )
            except Exception:
                return None, None, "", ""
            if not reachable:
                return None, None, "", ""
            if models:
                target_eff["ollama_model"] = _pick_ollama_model(
                    target_eff.get("ollama_model") or "", models
                )
        elif target_prov not in {
            "gemini",
            "openai",
            "minimax",
            "local_ai",
            "ollama",
            "gateway",
        }:
            return None, None, "", ""

    if is_odc_local_only() and target_prov in _CLOUD_LLM_PROVIDERS:
        return None, None, "", ""

    if target_prov == "ollama":
        model_name = str(target_eff.get("ollama_model") or "")
    elif target_prov == "local_ai":
        model_name = str(target_eff.get("local_ai_model") or "default")
    elif target_prov == "gateway":
        model_name = str(target_eff.get("gateway_model") or "gateway")
    else:
        model_name = str(target_eff.get(f"{target_prov}_model") or target_prov)

    secrets_tuple = (
        target_eff.get("gemini_key"),
        target_eff.get("openai_key"),
        target_eff.get("minimax_key"),
        target_eff.get("local_ai_api_key"),
    )
    loop = asyncio.get_running_loop()

    async def _async_caller(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        messages: List[Dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_prompt})
        try:
            reply, prov_out, model_out, _ = await _call_explicit_provider(
                target_prov,
                messages,
                target_eff,
                username=username,
                project_id=project_id,
            )
            return {
                "text": reply,
                "provider_used": prov_out or target_prov,
                "model_used": model_out or model_name,
            }
        except Exception as exc:
            clean_err = sanitize_secret(exc, *secrets_tuple).strip() or type(exc).__name__
            raise RuntimeError(clean_err[:400]) from exc

    def _sync_caller(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        fut = asyncio.run_coroutine_threadsafe(
            _async_caller(user_prompt, system_prompt=system_prompt),
            loop,
        )
        try:
            return fut.result(timeout=180)
        except BaseException:
            fut.cancel()
            raise

    return _sync_caller, _async_caller, target_prov, model_name


def _validate_text_request_params(req: TranslateTextRequest) -> None:
    if not isinstance(req.text, str) or not req.text.strip():
        raise translator.TranslatorValidationError("text is required and cannot be empty")
    if len(req.text) > translator.MAX_TEXT_CHARS:
        raise translator.TranslatorValidationError(
            f"text exceeds maximum length ({translator.MAX_TEXT_CHARS} characters)"
        )
    translator.validate_lang_code(req.source_lang, allow_auto=True)
    translator.validate_lang_code(req.target_lang, allow_auto=False)
    translator._validate_tone_preset(req.tone_preset)
    translator._validate_domain_role(req.domain_role)


def _resolve_dms_doc_version(
    project_id: str,
    doc_key: str,
    requested_version: Optional[str],
    *,
    branch: str,
    source_id: Optional[str],
    approved_only: bool,
) -> Optional[str]:
    req_ver = str(requested_version or "").strip()
    if req_ver and req_ver.lower() != "latest":
        return req_ver
    rows = doc_versioning.list_document_versions(
        project_id=project_id,
        doc_key=doc_key,
        branch=branch,
        source_id=source_id,
        include_archived=False,
        approved_only=approved_only,
    )
    if not rows:
        return None
    for row in rows:
        if str(row.get("status") or "").strip().lower() == "active":
            ver = str(row.get("version") or "").strip()
            if ver:
                return ver
    first = str(rows[0].get("version") or "").strip()
    return first or None


def _load_full_dms_markdown(
    project_id: str,
    doc_key: str,
    version: str,
    *,
    branch: str,
    source_id: Optional[str],
    approved_only: bool,
) -> Tuple[str, Dict[str, Any]]:
    """Paginate through `get_document_content` up to `MAX_TEXT_CHARS`."""
    page_limit = 200
    offset = 0
    chunks: List[str] = []
    total_len = 0
    meta: Dict[str, Any] = {}

    while True:
        res = doc_versioning.get_document_content(
            project_id=project_id,
            doc_key=doc_key,
            version=version,
            branch=branch,
            source_id=source_id,
            unit_offset=offset,
            unit_limit=page_limit,
            format="markdown",
            approved_only=approved_only,
        )
        if not meta:
            meta = res
        part = str(res.get("markdown_content") or "").strip()
        if part:
            chunks.append(part)
            total_len += len(part)
            if total_len >= translator.MAX_TEXT_CHARS:
                break
        if not res.get("has_more"):
            break
        offset += page_limit

    combined = "\n\n".join(chunks)
    if len(combined) > translator.MAX_TEXT_CHARS:
        combined = combined[: translator.MAX_TEXT_CHARS]
    return combined, meta


# ---------------------------------------------------------------------------
# Text & Streaming Translation Endpoints
# ---------------------------------------------------------------------------


@router.post("")
async def post_translate_text(req: TranslateTextRequest, request: Request):
    """Translate text with shielding, glossary enforcement, and honest offline fallback."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=req.project_id,
        source_id=req.source_id,
    )
    if req.save_job:
        _check_read_only()
        if _is_restricted_role(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Restricted or read-only accounts cannot save translation jobs.",
            )
    _enforce_rate_limit(request, account, "translate_text")

    try:
        _validate_text_request_params(req)
        actor = _actor_username(account)
        sync_caller, _, prov_used, model_used = await _resolve_translation_llm_caller(
            username=actor,
            project_id=proj,
        )
        result = await asyncio.to_thread(
            translator.translate_text,
            proj,
            req.text,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
            tone_preset=req.tone_preset,
            use_glossary=req.use_glossary,
            preserve_markdown=req.preserve_markdown,
            domain_role=req.domain_role,
            llm_caller=sync_caller,
            provider_used=prov_used,
            model_used=model_used,
            branch=req.branch or "main",
            source_id=req.source_id or "__default__",
            created_by=actor,
            save_job=bool(req.save_job),
        )
        return result
    except Exception as exc:
        return _handle_domain_error(exc, "post_translate_text")


@router.post("/stream")
async def post_translate_text_stream(req: TranslateTextRequest, request: Request):
    """Stream text translation over SSE (`meta` -> `delta` -> `done`/`error`)."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=req.project_id,
        source_id=req.source_id,
    )
    if req.save_job:
        _check_read_only()
        if _is_restricted_role(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Restricted or read-only accounts cannot save translation jobs.",
            )
    _enforce_rate_limit(request, account, "translate_text")

    try:
        _validate_text_request_params(req)
    except Exception as exc:
        return _handle_domain_error(exc, "post_translate_text_stream")

    actor = _actor_username(account)
    _, async_caller, prov_used, model_used = await _resolve_translation_llm_caller(
        username=actor,
        project_id=proj,
    )

    async def _event_generator():
        try:
            async for evt in translator.translate_text_stream(
                proj,
                req.text,
                source_lang=req.source_lang,
                target_lang=req.target_lang,
                tone_preset=req.tone_preset,
                use_glossary=req.use_glossary,
                preserve_markdown=req.preserve_markdown,
                domain_role=req.domain_role,
                llm_caller=async_caller,
                provider_used=prov_used,
                model_used=model_used,
                branch=req.branch or "main",
                source_id=req.source_id or "__default__",
                created_by=actor,
                save_job=bool(req.save_job),
            ):
                if await request.is_disconnected():
                    logger.info(
                        "Client disconnected during /translate/stream for project '%s'",
                        proj,
                    )
                    break
                evt_name = str(evt.get("event") or "delta")
                payload = {k: v for k, v in evt.items() if k != "event"}
                yield _format_sse_event(evt_name, payload)
        except Exception as exc:
            correlation_id = uuid.uuid4().hex[:12]
            logger.exception(
                "Error in /translate/stream [correlation_id=%s]: %s",
                correlation_id,
                exc,
            )
            yield _format_sse_event(
                "error",
                {
                    "error": "Translation stream failed.",
                    "correlation_id": correlation_id,
                },
            )

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


# ---------------------------------------------------------------------------
# File Translation Endpoint
# ---------------------------------------------------------------------------


@router.post("/file")
async def post_translate_file(
    request: Request,
    project_id: str = Form(..., min_length=1),
    branch: str = Form(default="main"),
    source_id: str = Form(default="__default__"),
    source_lang: str = Form(default="auto"),
    target_lang: str = Form(default="vi"),
    tone_preset: str = Form(default="technical_spec"),
    output_mode: str = Form(default="replace"),
    use_glossary: bool = Form(default=True),
    translate_headers: bool = Form(default=True),
    strict: bool = Form(default=False),
    save_job: bool = Form(default=True),
    background: bool = Form(default=False),
    file: UploadFile = File(...),
):
    """Translate an uploaded Office/Markdown/Text/CSV/PDF/PPTX file preserving format."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=project_id,
        source_id=source_id,
    )
    if save_job:
        _check_read_only()
        if _is_restricted_role(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Restricted or read-only accounts cannot save translation job artifacts.",
            )
    _enforce_rate_limit(request, account, "translate_file")

    filename = str(file.filename or "").strip()
    if not filename:
        await file.close()
        raise HTTPException(status_code=400, detail="Uploaded filename is required")

    try:
        max_bytes = translator._get_max_translate_bytes()
        data = await _read_upload_bounded(file, max_bytes)
        if not data:
            raise translator.TranslatorValidationError("Uploaded file is empty")

        eff_branch = branch or "main"
        eff_source_id = source_id or "__default__"

        if background:
            # Synchronously validate language, tone, mode, macros, and upload bytes BEFORE enqueueing.
            translator.validate_lang_code(source_lang, allow_auto=True)
            translator.validate_lang_code(target_lang, allow_auto=False)
            translator._validate_tone_preset(tone_preset)
            translator._validate_output_mode(output_mode)
            translator._assert_no_office_macros(filename, data)
            ext = validate_upload_bytes(filename, data)
            if ext not in translator.ALLOWED_TRANSLATE_EXTENSIONS:
                raise translator.TranslatorValidationError(
                    f"Extension '{ext}' is not supported for translation. "
                    f"Allowed: {', '.join(sorted(translator.ALLOWED_TRANSLATE_EXTENSIONS))}"
                )

            actor = _actor_username(account)
            sync_caller, _, prov_used, model_used = await _resolve_translation_llm_caller(
                username=actor,
                project_id=proj,
            )
            bg_job = _create_active_job(
                project_id=proj,
                branch=eff_branch,
                source_id=eff_source_id,
                input_type="file",
                phase="preparing",
                message="File translation started in background.",
                created_by=actor,
                filename=sanitize_download_filename(filename),
            )
            bg_job_id = bg_job["job_id"]
            cancel_event: threading.Event = bg_job["cancel_event"]
            progress_cb = _make_progress_callback(bg_job_id)

            async def _run_file_job() -> None:
                try:
                    raw_res = await asyncio.to_thread(
                        translator.translate_file_bytes,
                        proj,
                        filename,
                        data,
                        source_lang=source_lang,
                        target_lang=target_lang,
                        tone_preset=tone_preset,
                        output_mode=output_mode,
                        use_glossary=use_glossary,
                        translate_headers=translate_headers,
                        strict=strict,
                        llm_caller=sync_caller,
                        provider_used=prov_used,
                        model_used=model_used,
                        branch=eff_branch,
                        source_id=eff_source_id,
                        created_by=actor,
                        save_job=bool(save_job),
                        cancel_event=cancel_event,
                        progress_callback=progress_cb,
                    )
                    if cancel_event.is_set():
                        _update_active_job(
                            bg_job_id,
                            status="cancelled",
                            phase="cancelled",
                            message="Cancelled by user",
                        )
                        return
                    clean_res = _strip_file_result(raw_res)
                    _update_active_job(
                        bg_job_id,
                        status="completed",
                        progress=100,
                        phase="done",
                        message="File translation completed.",
                        result=clean_res,
                        result_job_id=clean_res.get("job_id"),
                    )
                except translator.TranslationCancelledError:
                    _update_active_job(
                        bg_job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user",
                    )
                except Exception as exc:
                    msg, err = _format_bg_failure(exc, bg_job_id)
                    _update_active_job(
                        bg_job_id,
                        status="failed",
                        phase="failed",
                        message=msg,
                        error=err,
                    )

            _register_bg_task(asyncio.create_task(_run_file_job()))
            return _accepted_bg_response(bg_job)

        actor = _actor_username(account)
        sync_caller, _, prov_used, model_used = await _resolve_translation_llm_caller(
            username=actor,
            project_id=proj,
        )
        result = await asyncio.to_thread(
            translator.translate_file_bytes,
            proj,
            filename,
            data,
            source_lang=source_lang,
            target_lang=target_lang,
            tone_preset=tone_preset,
            output_mode=output_mode,
            use_glossary=use_glossary,
            translate_headers=translate_headers,
            strict=strict,
            llm_caller=sync_caller,
            provider_used=prov_used,
            model_used=model_used,
            branch=eff_branch,
            source_id=eff_source_id,
            created_by=actor,
            save_job=bool(save_job),
        )
        return _strip_file_result(result)
    except Exception as exc:
        return _handle_domain_error(exc, "post_translate_file")


@router.post("/batch")
async def post_translate_batch(
    request: Request,
    project_id: str = Form(..., min_length=1),
    branch: str = Form(default="main"),
    source_id: str = Form(default="__default__"),
    source_lang: str = Form(default="auto"),
    target_lang: str = Form(default="vi"),
    tone_preset: str = Form(default="technical_spec"),
    output_mode: str = Form(default="replace"),
    use_glossary: bool = Form(default=True),
    translate_headers: bool = Form(default=True),
    background: bool = Form(default=False),
    files: List[UploadFile] = File(...),
):
    """Batch-translate 1..N files or a single `.zip` archive into a jailed downloadable `.zip`."""
    _check_read_only()
    proj, account = _authorize_translate(
        request,
        min_role="collaborator",
        capability="copilot:ask",
        project_id=project_id,
        source_id=source_id,
    )
    if _is_restricted_role(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Restricted or read-only accounts cannot run batch translations.",
        )
    _enforce_rate_limit(request, account, "translate_file")

    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")

    try:
        max_files = max(1, int(translator.MAX_BATCH_FILES))
        max_total = max(1, int(translator.MAX_BATCH_TOTAL_BYTES))
        if len(files) > max_files:
            raise translator.TranslatorValidationError(
                f"Batch exceeds maximum allowed file count ({max_files})",
                error_code="batch_file_limit_exceeded",
            )

        files_list: List[Tuple[str, bytes]] = []
        total_read = 0
        for upload in files:
            fname = str(upload.filename or "").strip()
            if not fname:
                raise HTTPException(status_code=400, detail="Uploaded filename is required")
            remaining = max_total - total_read
            if remaining <= 0:
                raise translator.TranslatorValidationError(
                    f"Batch total size exceeds maximum allowed ({max_total} bytes)",
                    error_code="batch_size_limit_exceeded",
                )
            data = await _read_upload_bounded(upload, remaining)
            total_read += len(data)
            files_list.append((fname, data))

        eff_branch = branch or "main"
        eff_source_id = source_id or "__default__"

        if background:
            # Synchronously validate params, zip archive, macros, and every inner upload BEFORE enqueueing.
            translator.validate_lang_code(source_lang, allow_auto=True)
            translator.validate_lang_code(target_lang, allow_auto=False)
            translator._validate_tone_preset(tone_preset)
            translator._validate_output_mode(output_mode)
            entries, _, source_label = translator._collect_batch_entries(
                files_list,
                max_files=max_files,
                max_total_bytes=max_total,
            )
            for rel_path, raw in entries:
                translator._assert_no_office_macros(rel_path, raw)
                if raw:
                    try:
                        validate_upload_bytes(rel_path, raw)
                    except HTTPException as exc:
                        raise translator._convert_security_http_exc(
                            exc, default_code="invalid_upload"
                        ) from exc

            actor = _actor_username(account)
            sync_caller, _, prov_used, model_used = await _resolve_translation_llm_caller(
                username=actor,
                project_id=proj,
            )
            bg_job = _create_active_job(
                project_id=proj,
                branch=eff_branch,
                source_id=eff_source_id,
                input_type="batch",
                phase="preparing",
                message="Batch translation started in background.",
                created_by=actor,
                filename=source_label,
            )
            bg_job_id = bg_job["job_id"]
            cancel_event: threading.Event = bg_job["cancel_event"]
            progress_cb = _make_progress_callback(bg_job_id)

            async def _run_batch_job() -> None:
                try:
                    raw_res = await asyncio.to_thread(
                        translator.translate_batch_files,
                        proj,
                        files_list,
                        source_lang=source_lang,
                        target_lang=target_lang,
                        tone_preset=tone_preset,
                        output_mode=output_mode,
                        use_glossary=use_glossary,
                        translate_headers=translate_headers,
                        llm_caller=sync_caller,
                        provider_used=prov_used,
                        model_used=model_used,
                        actor_username=actor,
                        branch=eff_branch,
                        source_id=eff_source_id,
                        cancel_event=cancel_event,
                        progress_callback=progress_cb,
                    )
                    if cancel_event.is_set():
                        _update_active_job(
                            bg_job_id,
                            status="cancelled",
                            phase="cancelled",
                            message="Cancelled by user",
                        )
                        return
                    clean_res = _sanitize_job_response(raw_res)
                    _update_active_job(
                        bg_job_id,
                        status="completed",
                        progress=100,
                        phase="done",
                        message="Batch translation completed.",
                        result=clean_res,
                        result_job_id=clean_res.get("job_id"),
                    )
                except translator.TranslationCancelledError:
                    _update_active_job(
                        bg_job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user",
                    )
                except Exception as exc:
                    msg, err = _format_bg_failure(exc, bg_job_id)
                    _update_active_job(
                        bg_job_id,
                        status="failed",
                        phase="failed",
                        message=msg,
                        error=err,
                    )

            _register_bg_task(asyncio.create_task(_run_batch_job()))
            return _accepted_bg_response(bg_job)

        actor = _actor_username(account)
        sync_caller, _, prov_used, model_used = await _resolve_translation_llm_caller(
            username=actor,
            project_id=proj,
        )
        result = await asyncio.to_thread(
            translator.translate_batch_files,
            proj,
            files_list,
            source_lang=source_lang,
            target_lang=target_lang,
            tone_preset=tone_preset,
            output_mode=output_mode,
            use_glossary=use_glossary,
            translate_headers=translate_headers,
            llm_caller=sync_caller,
            provider_used=prov_used,
            model_used=model_used,
            actor_username=actor,
            branch=eff_branch,
            source_id=eff_source_id,
        )
        return _sanitize_job_response(result)
    except Exception as exc:
        return _handle_domain_error(exc, "post_translate_batch")
    finally:
        for upload in files:
            try:
                await upload.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# DMS Document Translation Endpoint
# ---------------------------------------------------------------------------


def _persist_dms_translation_result(
    proj: str,
    *,
    eff_branch: str,
    eff_src: str,
    eff_doc_key: str,
    resolved_ver: str,
    source_lang: str,
    eff_tgt: str,
    tone_preset: str,
    markdown_src: str,
    translated_md: str,
    translation_source_ref: str,
    saved_doc_key: Optional[str],
    saved_doc_version: Optional[str],
    tr_result: Dict[str, Any],
    actor: str,
    persist_job: bool,
) -> Dict[str, Any]:
    job_id: Optional[str] = None
    download_url: Optional[str] = None
    if persist_job:
        out_bytes = translated_md.encode("utf-8")
        artifact_key = f"{uuid.uuid4().hex}.md"
        dest_path = resolve_project_jailed_path(
            translator.get_translation_artifacts_root(),
            proj,
            artifact_key,
            allow_subdirs=False,
        )
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(out_bytes)

        job = translator.create_translation_job(
            proj,
            branch=eff_branch,
            source_id=eff_src,
            input_type="dms_doc",
            source_lang=source_lang,
            detected_source_lang=tr_result.get("detected_source_lang"),
            target_lang=eff_tgt,
            tone_preset=tone_preset,
            glossary_terms_applied=int(tr_result.get("glossary_terms_applied") or 0),
            source_filename=f"{eff_doc_key}.md",
            source_doc_key=eff_doc_key,
            source_doc_version=resolved_ver,
            saved_doc_key=saved_doc_key,
            saved_doc_version=saved_doc_version,
            output_mode="replace",
            output_format="md",
            output_artifact_key=artifact_key,
            output_sha256=hashlib.sha256(out_bytes).hexdigest(),
            output_size_bytes=len(out_bytes),
            source_char_count=len(markdown_src),
            translated_char_count=len(translated_md),
            chunk_count=int(tr_result.get("chunk_count") or 1),
            continuations_used=int(tr_result.get("continuations_used") or 0),
            provider_used=str(tr_result.get("provider_used") or ""),
            model_used=str(tr_result.get("model_used") or ""),
            fallback_reason=tr_result.get("fallback_reason"),
            is_partial_offline=bool(tr_result.get("is_partial_offline")),
            status=str(tr_result.get("status") or "completed"),
            source_preview=markdown_src[:500],
            translated_preview=translated_md[:500],
            warnings=tr_result.get("warnings") or [],
            created_by=actor,
        )
        job_id = job["id"]
        download_url = f"/translate/jobs/{job_id}/download"

    return {
        "job_id": job_id,
        "translated_markdown": translated_md,
        "translation_source_ref": translation_source_ref,
        "source_doc_key": eff_doc_key,
        "source_doc_version": resolved_ver,
        "saved_doc_key": saved_doc_key,
        "saved_doc_version": saved_doc_version,
        "has_artifact": bool(download_url),
        "download_url": download_url,
        "detected_source_lang": tr_result.get("detected_source_lang"),
        "target_lang": eff_tgt,
        "tone_preset": tr_result.get("tone_preset"),
        "glossary_terms_applied": tr_result.get("glossary_terms_applied", 0),
        "glossary_terms_matched": int(tr_result.get("glossary_terms_matched") or 0),
        "glossary_terms_repaired": int(tr_result.get("glossary_terms_repaired") or 0),
        "glossary_terms_missed": list(tr_result.get("glossary_terms_missed") or []),
        "glossary_applied_details": list(tr_result.get("glossary_applied_details") or []),
        "chunk_count": tr_result.get("chunk_count", 1),
        "continuations_used": tr_result.get("continuations_used", 0),
        "provider_used": tr_result.get("provider_used", ""),
        "model_used": tr_result.get("model_used", ""),
        "fallback_reason": tr_result.get("fallback_reason"),
        "is_partial_offline": bool(tr_result.get("is_partial_offline")),
        "status": tr_result.get("status", "completed"),
        "warnings": tr_result.get("warnings") or [],
    }


@router.post("/dms-doc")
async def post_translate_dms_doc(
    req: TranslateDmsDocRequest,
    request: Request,
    background: bool = Query(default=False),
):
    """Translate an ACL-checked DMS document and optionally save as a linked translated version."""
    run_in_background = bool(req.background or background)
    eff_branch = str(req.branch or "main").strip() or "main"
    eff_doc_key = str(req.doc_key or "").strip()
    if not eff_doc_key:
        raise HTTPException(status_code=400, detail="doc_key is required")
    eff_doc_key = validate_doc_key(eff_doc_key)
    validated_target_doc_key: Optional[str] = None
    if req.target_doc_key is not None and str(req.target_doc_key).strip():
        validated_target_doc_key = validate_doc_key(str(req.target_doc_key).strip())

    if req.save_as_doc:
        _check_read_only()
        proj, account = _authorize_translate(
            request,
            min_role="collaborator",
            capability="doc:write",
            project_id=req.project_id,
            source_id=req.source_id,
        )
        if _is_restricted_role(account):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Restricted or read-only accounts cannot save translated DMS documents.",
            )
    else:
        proj, account = _authorize_translate(
            request,
            min_role="reader",
            capability="copilot:ask",
            project_id=req.project_id,
            source_id=req.source_id,
        )

    _enforce_rate_limit(request, account, "translate_text")
    is_trainee = _is_trainee_account(account)
    is_restricted = _is_restricted_role(account)

    # INV-SEC-06: Enforce document ACL BEFORE reading any version metadata or content.
    sources._enforce_doc_access(
        proj,
        eff_doc_key,
        account=account,
        branch=eff_branch,
        source_id=req.source_id,
        approved_only=is_trainee,
    )

    try:
        eff_tgt = translator.validate_lang_code(req.target_lang, allow_auto=False)
        translator.validate_lang_code(req.source_lang, allow_auto=True)
        translator._validate_tone_preset(req.tone_preset)
        translator._validate_domain_role(req.domain_role)

        resolved_ver = _resolve_dms_doc_version(
            proj,
            eff_doc_key,
            req.version,
            branch=eff_branch,
            source_id=req.source_id,
            approved_only=is_trainee,
        )
        if not resolved_ver:
            raise HTTPException(
                status_code=404,
                detail=f"Document '{eff_doc_key}' not found on branch '{eff_branch}'",
            )

        markdown_src, doc_meta = _load_full_dms_markdown(
            proj,
            eff_doc_key,
            resolved_ver,
            branch=eff_branch,
            source_id=req.source_id,
            approved_only=is_trainee,
        )
        if not markdown_src.strip():
            raise translator.TranslatorValidationError(
                f"Document '{eff_doc_key}@{resolved_ver}' has no readable text content"
            )

        eff_src = str(doc_meta.get("source_id") or req.source_id or "__default__")
        translation_source_ref = f"{eff_doc_key}@{eff_src}:{resolved_ver}"
        doc_title = str(doc_meta.get("title") or eff_doc_key)
        doc_folder = str(doc_meta.get("folder_path") or "/")
        doc_role = str(doc_meta.get("doc_role") or "general")

        actor = _actor_username(account)
        actor_role = str(
            (account or {}).get("effective_project_role")
            or (account or {}).get("role")
            or "collaborator"
        )
        actor_persona = str((account or {}).get("primary_persona") or "developer")
        auth_method = str((account or {}).get("auth_method") or "internal")
        target_dk = (
            validated_target_doc_key
            or validate_doc_key(
                f"{eff_doc_key}_{eff_tgt.lower().replace('-', '_')}"[:128].rstrip("-_")
            )
        )
        target_title = str(req.target_title or "").strip() or f"{doc_title} ({eff_tgt})"
        target_folder = str(req.target_folder_path or "").strip() or doc_folder

        sync_caller, _, prov_used, model_used = await _resolve_translation_llm_caller(
            username=actor,
            project_id=proj,
        )

        if run_in_background:
            bg_job = _create_active_job(
                project_id=proj,
                branch=eff_branch,
                source_id=eff_src,
                input_type="dms_doc",
                phase="translating",
                message="DMS document translation started in background.",
                created_by=actor,
                filename=eff_doc_key,
                acl_doc_keys=((eff_doc_key, eff_src, eff_branch),),
            )
            bg_job_id = bg_job["job_id"]
            cancel_event: threading.Event = bg_job["cancel_event"]
            progress_cb = _make_progress_callback(bg_job_id)

            async def _run_dms_job() -> None:
                try:
                    tr_result = await asyncio.to_thread(
                        translator.translate_text,
                        proj,
                        markdown_src,
                        source_lang=req.source_lang,
                        target_lang=eff_tgt,
                        tone_preset=req.tone_preset,
                        use_glossary=req.use_glossary,
                        preserve_markdown=True,
                        domain_role=req.domain_role,
                        llm_caller=sync_caller,
                        provider_used=prov_used,
                        model_used=model_used,
                        branch=eff_branch,
                        source_id=eff_src,
                        created_by=actor,
                        save_job=False,
                        cancel_event=cancel_event,
                        progress_callback=progress_cb,
                    )
                    if cancel_event.is_set():
                        _update_active_job(
                            bg_job_id,
                            status="cancelled",
                            phase="cancelled",
                            message="Cancelled by user",
                        )
                        return

                    translated_md = str(tr_result.get("translated_text") or "")
                    saved_doc_key: Optional[str] = None
                    saved_doc_version: Optional[str] = None

                    if req.save_as_doc:
                        _update_active_job(
                            bg_job_id,
                            progress=92,
                            phase="saving",
                            message="Saving translated DMS document version...",
                        )
                        ingested = await doc_versioning.ingest_document_versioned(
                            filename=f"{target_dk}.md",
                            markdown_content=translated_md,
                            project_id=proj,
                            branch=eff_branch,
                            source_id=eff_src,
                            doc_key=target_dk,
                            doc_role=doc_role,
                            title=target_title,
                            folder_path=target_folder,
                            language=eff_tgt,
                            translation_source_ref=translation_source_ref,
                            created_by_username=actor,
                            author=actor,
                            actor_role=actor_role,
                            actor_persona=actor_persona,
                            auth_method=auth_method,
                            change_summary=f"Translated from {translation_source_ref} to {eff_tgt}",
                        )
                        saved_doc_key = str(ingested.get("doc_key") or target_dk)
                        saved_doc_version = str(ingested.get("doc_version") or "")

                    if cancel_event.is_set():
                        _update_active_job(
                            bg_job_id,
                            status="cancelled",
                            phase="cancelled",
                            message="Cancelled by user",
                        )
                        return

                    payload = await asyncio.to_thread(
                        _persist_dms_translation_result,
                        proj,
                        eff_branch=eff_branch,
                        eff_src=eff_src,
                        eff_doc_key=eff_doc_key,
                        resolved_ver=resolved_ver,
                        source_lang=req.source_lang,
                        eff_tgt=eff_tgt,
                        tone_preset=req.tone_preset,
                        markdown_src=markdown_src,
                        translated_md=translated_md,
                        translation_source_ref=translation_source_ref,
                        saved_doc_key=saved_doc_key,
                        saved_doc_version=saved_doc_version,
                        tr_result=tr_result,
                        actor=actor,
                        persist_job=not is_restricted,
                    )
                    _update_active_job(
                        bg_job_id,
                        status="completed",
                        progress=100,
                        phase="done",
                        message="DMS document translation completed.",
                        result=payload,
                        result_job_id=payload.get("job_id"),
                    )
                except translator.TranslationCancelledError:
                    _update_active_job(
                        bg_job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user",
                    )
                except Exception as exc:
                    msg, err = _format_bg_failure(exc, bg_job_id)
                    _update_active_job(
                        bg_job_id,
                        status="failed",
                        phase="failed",
                        message=msg,
                        error=err,
                    )

            _register_bg_task(asyncio.create_task(_run_dms_job()))
            return _accepted_bg_response(bg_job)

        tr_result = await asyncio.to_thread(
            translator.translate_text,
            proj,
            markdown_src,
            source_lang=req.source_lang,
            target_lang=eff_tgt,
            tone_preset=req.tone_preset,
            use_glossary=req.use_glossary,
            preserve_markdown=True,
            domain_role=req.domain_role,
            llm_caller=sync_caller,
            provider_used=prov_used,
            model_used=model_used,
            branch=eff_branch,
            source_id=eff_src,
            created_by=actor,
            save_job=False,
        )

        translated_md = str(tr_result.get("translated_text") or "")
        saved_doc_key: Optional[str] = None
        saved_doc_version: Optional[str] = None

        if req.save_as_doc:
            ingested = await doc_versioning.ingest_document_versioned(
                filename=f"{target_dk}.md",
                markdown_content=translated_md,
                project_id=proj,
                branch=eff_branch,
                source_id=eff_src,
                doc_key=target_dk,
                doc_role=doc_role,
                title=target_title,
                folder_path=target_folder,
                language=eff_tgt,
                translation_source_ref=translation_source_ref,
                created_by_username=actor,
                author=actor,
                actor_role=actor_role,
                actor_persona=actor_persona,
                auth_method=auth_method,
                change_summary=f"Translated from {translation_source_ref} to {eff_tgt}",
            )
            saved_doc_key = str(ingested.get("doc_key") or target_dk)
            saved_doc_version = str(ingested.get("doc_version") or "")

        return _persist_dms_translation_result(
            proj,
            eff_branch=eff_branch,
            eff_src=eff_src,
            eff_doc_key=eff_doc_key,
            resolved_ver=resolved_ver,
            source_lang=req.source_lang,
            eff_tgt=eff_tgt,
            tone_preset=req.tone_preset,
            markdown_src=markdown_src,
            translated_md=translated_md,
            translation_source_ref=translation_source_ref,
            saved_doc_key=saved_doc_key,
            saved_doc_version=saved_doc_version,
            tr_result=tr_result,
            actor=actor,
            persist_job=not is_restricted,
        )
    except Exception as exc:
        return _handle_domain_error(exc, "post_translate_dms_doc")


# ---------------------------------------------------------------------------
# Smart Delta Re-Translation Endpoints
# ---------------------------------------------------------------------------


@router.get("/stale-docs")
async def get_stale_translations(
    request: Request,
    project_id: str = Query(..., min_length=1),
    branch: str = Query(default="main"),
    source_id: Optional[str] = Query(default=None),
):
    """List ACL-filtered translated DMS documents whose linked source version has advanced."""
    eff_branch = str(branch or "main").strip() or "main"
    eff_source_id = str(source_id).strip() or None if source_id is not None else None
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=project_id,
        source_id=eff_source_id,
    )

    try:
        stale_items = await asyncio.to_thread(
            translator.list_stale_translations,
            proj,
            branch=eff_branch,
            source_id=eff_source_id,
        )
        filtered_docs: List[Dict[str, Any]] = []
        for item in stale_items:
            t_dk = str(item.get("doc_key") or "").strip()
            t_sid = str(item.get("source_id") or eff_source_id or "__default__").strip() or "__default__"
            s_dk = str(item.get("source_doc_key") or "").strip()
            s_sid = str(item.get("source_doc_source_id") or t_sid).strip() or t_sid
            item_branch = str(item.get("branch") or eff_branch).strip() or eff_branch
            if not t_dk or not s_dk:
                continue
            # INV-SEC-06: Require M9 ACL access on BOTH translated doc and linked source doc.
            if not _is_active_job_acl_allowed(
                proj,
                ((t_dk, t_sid, item_branch), (s_dk, s_sid, item_branch)),
                account,
            ):
                continue
            filtered_docs.append(item)

        return {
            "status": "ok",
            "project_id": proj,
            "stale_docs": filtered_docs,
            "count": len(filtered_docs),
        }
    except Exception as exc:
        return _handle_domain_error(exc, "get_stale_translations")


@router.post("/dms-doc/delta-retranslate")
async def post_translate_dms_doc_delta_retranslate(
    req: DeltaRetranslateDmsDocRequest,
    request: Request,
    background: bool = Query(default=False),
):
    """Incrementally re-translate only changed/added DMS units (strict doc:write + M9 ACL on both docs)."""
    _check_read_only()
    proj, account = _authorize_translate(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=req.project_id,
        source_id=req.source_id,
    )
    if _is_restricted_role(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Restricted or read-only accounts cannot delta re-translate DMS documents.",
        )
    _enforce_rate_limit(request, account, "translate_text")

    eff_branch = str(req.branch or "main").strip() or "main"
    raw_t_dk = str(req.translated_doc_key or "").strip()
    if not raw_t_dk:
        raise HTTPException(status_code=400, detail="translated_doc_key is required")
    t_doc_key = validate_doc_key(raw_t_dk)
    is_trainee = _is_trainee_account(account)
    run_in_background = bool(req.background or background)

    # INV-SEC-06: Enforce M9 ACL on translated_doc_key BEFORE reading any metadata/versions.
    sources._enforce_doc_access(
        proj,
        t_doc_key,
        account=account,
        branch=eff_branch,
        source_id=req.source_id,
        approved_only=is_trainee,
    )

    try:
        translator._validate_tone_preset(req.tone_preset)

        t_versions = doc_versioning.list_document_versions(
            proj,
            t_doc_key,
            branch=eff_branch,
            source_id=req.source_id,
            approved_only=is_trainee,
        )
        if not t_versions:
            raise HTTPException(
                status_code=404,
                detail=f"Translated document '{t_doc_key}' not found on branch '{eff_branch}'",
            )
        t_active = next(
            (v for v in t_versions if str(v.get("status") or "").strip().lower() == "active"),
            t_versions[0],
        )
        t_cur_ver = str(t_active.get("version") or "").strip()
        t_eff_src = str(t_active.get("source_id") or req.source_id or "__default__").strip() or "__default__"

        if req.source_id is None:
            sources._enforce_doc_access(
                proj,
                t_doc_key,
                account=account,
                branch=eff_branch,
                source_id=t_eff_src,
                approved_only=is_trainee,
            )

        t_meta = doc_versioning.get_document_content(
            proj,
            t_doc_key,
            version=t_cur_ver,
            branch=eff_branch,
            source_id=t_eff_src,
            unit_offset=0,
            unit_limit=1,
            format="markdown",
            approved_only=is_trainee,
        )
        trans_ref = str(t_meta.get("translation_source_ref") or "").strip()
        if not trans_ref:
            raise translator.TranslatorValidationError(
                f"Document '{t_doc_key}' has no translation_source_ref; cannot run delta re-translation",
                error_code="missing_translation_source_ref",
            )

        src_doc_key_raw, src_source_id, old_ver = translator._parse_translation_source_ref(
            trans_ref, default_source_id=t_eff_src
        )
        if not src_doc_key_raw or not old_ver:
            raise translator.TranslatorValidationError(
                f"Invalid translation_source_ref '{trans_ref}' on '{t_doc_key}'; "
                "expected 'doc_key:version' or 'doc_key@source:version'",
                error_code="invalid_translation_source_ref",
            )
        src_doc_key = validate_doc_key(src_doc_key_raw)

        if src_source_id and src_source_id != t_eff_src and src_source_id not in ("__default__", "__shared__"):
            auth._require_capability(
                request,
                min_role="reader",
                capability="copilot:ask",
                project_id=proj,
                source_id=src_source_id,
            )

        # INV-SEC-06: Enforce M9 ACL on referenced source_doc_key BEFORE running or enqueueing.
        sources._enforce_doc_access(
            proj,
            src_doc_key,
            account=account,
            branch=eff_branch,
            source_id=src_source_id,
            approved_only=is_trainee,
        )

        actor = _actor_username(account)
        sync_caller, _, prov_used, model_used = await _resolve_translation_llm_caller(
            username=actor,
            project_id=proj,
        )

        if run_in_background:
            bg_job = _create_active_job(
                project_id=proj,
                branch=eff_branch,
                source_id=t_eff_src,
                input_type="dms_delta",
                phase="loading",
                message="Delta re-translation started in background.",
                created_by=actor,
                filename=t_doc_key,
                acl_doc_keys=(
                    (t_doc_key, t_eff_src, eff_branch),
                    (src_doc_key, src_source_id, eff_branch),
                ),
            )
            bg_job_id = bg_job["job_id"]
            cancel_event: threading.Event = bg_job["cancel_event"]
            progress_cb = _make_progress_callback(bg_job_id)

            async def _run_delta_job() -> None:
                try:
                    raw_res = await asyncio.to_thread(
                        translator.retranslate_dms_delta,
                        proj,
                        t_doc_key,
                        source_id=t_eff_src,
                        branch=eff_branch,
                        tone_preset=req.tone_preset,
                        use_glossary=req.use_glossary,
                        preserve_markdown=req.preserve_markdown,
                        llm_caller=sync_caller,
                        provider_used=prov_used,
                        model_used=model_used,
                        created_by=actor,
                        cancel_event=cancel_event,
                        progress_callback=progress_cb,
                    )
                    if cancel_event.is_set():
                        _update_active_job(
                            bg_job_id,
                            status="cancelled",
                            phase="cancelled",
                            message="Cancelled by user",
                        )
                        return
                    clean_res = _sanitize_active_job_result(raw_res)
                    _update_active_job(
                        bg_job_id,
                        status="completed",
                        progress=100,
                        phase="done",
                        message="Delta re-translation completed.",
                        result=clean_res,
                        result_job_id=clean_res.get("job_id") if isinstance(clean_res, dict) else None,
                    )
                except translator.TranslationCancelledError:
                    _update_active_job(
                        bg_job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user",
                    )
                except Exception as exc:
                    msg, err = _format_bg_failure(exc, bg_job_id)
                    _update_active_job(
                        bg_job_id,
                        status="failed",
                        phase="failed",
                        message=msg,
                        error=err,
                    )

            _register_bg_task(asyncio.create_task(_run_delta_job()))
            return _accepted_bg_response(bg_job)

        return await asyncio.to_thread(
            translator.retranslate_dms_delta,
            proj,
            t_doc_key,
            source_id=t_eff_src,
            branch=eff_branch,
            tone_preset=req.tone_preset,
            use_glossary=req.use_glossary,
            preserve_markdown=req.preserve_markdown,
            llm_caller=sync_caller,
            provider_used=prov_used,
            model_used=model_used,
            created_by=actor,
        )
    except Exception as exc:
        return _handle_domain_error(exc, "post_translate_dms_doc_delta_retranslate")


# ---------------------------------------------------------------------------
# Active Background Translation Jobs Endpoints
# ---------------------------------------------------------------------------


@router.get("/active-jobs")
async def get_active_translation_jobs(
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """List active and recent background translation jobs scoped to `project_id`."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        project_id=project_id,
    )
    scoped_creator = _scoped_job_creator(account)
    with _TR_ACTIVE_JOBS_LOCK:
        candidates = [
            (
                _serialize_active_job(job, include_result=False),
                job.get("acl_doc_keys"),
            )
            for job in _TR_ACTIVE_JOBS.values()
            if job.get("project_id") == proj
            and (scoped_creator is None or job.get("created_by") == scoped_creator)
        ]

    jobs = [
        payload
        for payload, acl_doc_keys in candidates
        if _is_active_job_acl_allowed(proj, acl_doc_keys, account)
    ]
    jobs.sort(key=lambda j: (int(j.get("created_at") or 0), j.get("job_id") or ""), reverse=True)
    return {"project_id": proj, "total": len(jobs), "jobs": jobs}


@router.get("/active-jobs/{job_id}")
async def get_active_translation_job_detail(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Fetch status, progress, and completed payload for a background translation job."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        project_id=project_id,
    )
    scoped_creator = _scoped_job_creator(account)
    with _TR_ACTIVE_JOBS_LOCK:
        job = _TR_ACTIVE_JOBS.get(job_id)
        if (
            job is None
            or job.get("project_id") != proj
            or (scoped_creator is not None and job.get("created_by") != scoped_creator)
        ):
            raise HTTPException(
                status_code=404,
                detail=f"Active translation job '{job_id}' not found in project '{proj}'.",
            )
        acl_doc_keys = job.get("acl_doc_keys")
        payload = _serialize_active_job(job, include_result=True)

    if not _is_active_job_acl_allowed(proj, acl_doc_keys, account):
        raise HTTPException(
            status_code=404,
            detail=f"Active translation job '{job_id}' not found in project '{proj}'.",
        )
    return payload


@router.post("/active-jobs/{job_id}/cancel")
async def cancel_active_translation_job(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Request cancellation of a running background translation job."""
    _check_read_only()
    proj, account = _authorize_translate(
        request,
        min_role="collaborator",
        capability="copilot:ask",
        project_id=project_id,
    )
    if _is_restricted_role(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Restricted or read-only accounts cannot cancel translation jobs.",
        )

    with _TR_ACTIVE_JOBS_LOCK:
        job = _TR_ACTIVE_JOBS.get(job_id)
        if job is None or job.get("project_id") != proj:
            raise HTTPException(
                status_code=404,
                detail=f"Active translation job '{job_id}' not found in project '{proj}'.",
            )
        acl_doc_keys = job.get("acl_doc_keys")

    if not _is_active_job_acl_allowed(proj, acl_doc_keys, account):
        raise HTTPException(
            status_code=404,
            detail=f"Active translation job '{job_id}' not found in project '{proj}'.",
        )

    with _TR_ACTIVE_JOBS_LOCK:
        job = _TR_ACTIVE_JOBS.get(job_id)
        if job is None or job.get("project_id") != proj:
            raise HTTPException(
                status_code=404,
                detail=f"Active translation job '{job_id}' not found in project '{proj}'.",
            )
        cur_status = str(job.get("status") or "")
        if cur_status in _TERMINAL_JOB_STATUSES:
            return {
                "job_id": job_id,
                "bg_job_id": job_id,
                "project_id": proj,
                "status": cur_status,
            }
        cancel_ev: Optional[threading.Event] = job.get("cancel_event")
        if cancel_ev is not None:
            cancel_ev.set()
        job["status"] = "cancelling"
        job["phase"] = "cancelling"
        job["message"] = "Cancellation requested."
        job["updated_at"] = int(time.time() * 1000)
        _TR_ACTIVE_JOBS.move_to_end(job_id)
        return {
            "job_id": job_id,
            "bg_job_id": job_id,
            "project_id": proj,
            "status": "cancelling",
        }


# ---------------------------------------------------------------------------
# Translation Jobs History & Artifact Download Endpoints
# ---------------------------------------------------------------------------


@router.get("/jobs")
async def get_translation_jobs(
    request: Request,
    project_id: str = Query(..., min_length=1),
    input_type: Optional[str] = Query(default=None),
    target_lang: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
):
    """List translation jobs (caller-scoped for trainee/doc_reader/kb_reader/auditor)."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        project_id=project_id,
    )
    try:
        jobs = [
            _sanitize_job_response(j)
            for j in translator.list_translation_jobs(
                proj,
                input_type=input_type,
                target_lang=target_lang,
                created_by=_scoped_job_creator(account),
                limit=limit,
            )
        ]
        return {"project_id": proj, "total": len(jobs), "jobs": jobs}
    except Exception as exc:
        return _handle_domain_error(exc, "get_translation_jobs")


@router.get("/jobs/{job_id}")
async def get_translation_job_detail(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Fetch details for a single translation job (caller-scoped for restricted roles)."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        project_id=project_id,
    )
    try:
        job = _sanitize_job_response(
            translator.get_translation_job(
                proj,
                job_id,
                created_by=_scoped_job_creator(account),
            )
        )
        return {"job": job, **job}
    except Exception as exc:
        return _handle_domain_error(exc, "get_translation_job_detail")


@router.get("/jobs/{job_id}/download")
async def download_translation_job_artifact(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Stream a persisted translation artifact from project-jailed storage with safe headers."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        capability="export:download",
        project_id=project_id,
    )
    try:
        content_bytes, media_type, dl_name = translator.read_job_artifact_bytes(
            proj,
            job_id,
            created_by=_scoped_job_creator(account),
        )
        return StreamingResponse(
            io.BytesIO(content_bytes),
            media_type=media_type,
            headers=_safe_download_headers(dl_name),
        )
    except Exception as exc:
        return _handle_domain_error(exc, "download_translation_job_artifact")


# ---------------------------------------------------------------------------
# Translation Glossary CRUD & Import/Export Endpoints
# ---------------------------------------------------------------------------


@router.get("/glossary")
async def get_translation_glossary(
    request: Request,
    project_id: str = Query(..., min_length=1),
    source_lang: Optional[str] = Query(default=None),
    target_lang: Optional[str] = Query(default=None),
    domain_role: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
):
    """List project-scoped translation glossary terms."""
    proj, _ = _authorize_translate(
        request,
        min_role="reader",
        project_id=project_id,
    )
    try:
        terms = translator.list_glossary_terms(
            proj,
            source_lang=source_lang,
            target_lang=target_lang,
            domain_role=domain_role,
            q=q,
        )
        return {"project_id": proj, "total": len(terms), "terms": terms}
    except Exception as exc:
        return _handle_domain_error(exc, "get_translation_glossary")


@router.get("/glossary/sample")
async def download_glossary_sample(
    request: Request,
    format: str = Query(default="xlsx"),
    style: str = Query(default="multilingual_ja_vi_en"),
    project_id: Optional[str] = Query(default=None),
):
    """Download a CWE-1236-sanitized sample glossary template (`.xlsx`, `.csv`, or `.json`)."""
    _authorize_translate(
        request,
        min_role="reader",
        project_id=project_id,
        require_project=bool(project_id and project_id.strip()),
    )
    try:
        data, media_type, dl_name = await asyncio.to_thread(
            translator.generate_glossary_sample_bytes,
            format,
            style=style,
        )
        return StreamingResponse(
            io.BytesIO(data),
            media_type=media_type,
            headers=_safe_download_headers(dl_name),
        )
    except Exception as exc:
        return _handle_domain_error(exc, "download_glossary_sample")


@router.post("/glossary/auto-extract")
async def post_glossary_auto_extract(
    req: AutoExtractGlossaryRequest,
    request: Request,
):
    """Auto-extract glossary term candidates from ACL-authorized project DMS documents."""
    proj, account = _authorize_translate(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=req.project_id,
        source_id=req.source_id,
    )
    _enforce_rate_limit(request, account, "translate_text")

    eff_branch = str(req.branch or "main").strip() or "main"
    eff_source_id = str(req.source_id or "__default__").strip() or "__default__"
    is_trainee = _is_trainee_account(account)

    try:
        translator.validate_lang_code(req.source_lang, allow_auto=True)
        translator.validate_lang_code(req.target_lang, allow_auto=False)

        texts: List[str] = []
        scanned_doc_keys: List[str] = []
        skipped_unauthorized = 0
        total_chars = 0
        max_total_chars = int(translator._MAX_EXTRACT_TOTAL_CHARS)

        if req.doc_keys:
            seen_dks: set[str] = set()
            for raw_dk in req.doc_keys:
                if total_chars >= max_total_chars:
                    break
                dk = validate_doc_key(str(raw_dk or "").strip())
                if dk in seen_dks:
                    continue
                seen_dks.add(dk)
                # INV-SEC-06: Enforce document ACL BEFORE reading metadata/content; fail 403 on explicit doc_key.
                sources._enforce_doc_access(
                    proj,
                    dk,
                    account=account,
                    branch=eff_branch,
                    source_id=eff_source_id,
                    approved_only=is_trainee,
                )
                resolved_ver = _resolve_dms_doc_version(
                    proj,
                    dk,
                    "latest",
                    branch=eff_branch,
                    source_id=eff_source_id,
                    approved_only=is_trainee,
                )
                if not resolved_ver:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Document '{dk}' not found on branch '{eff_branch}'",
                    )
                md_text, _ = _load_full_dms_markdown(
                    proj,
                    dk,
                    resolved_ver,
                    branch=eff_branch,
                    source_id=eff_source_id,
                    approved_only=is_trainee,
                )
                if md_text.strip():
                    remaining = max_total_chars - total_chars
                    if remaining <= 0:
                        break
                    chunk = md_text[:remaining]
                    if chunk.strip():
                        texts.append(chunk)
                        total_chars += len(chunk)
                        scanned_doc_keys.append(dk)
        else:
            docs = doc_versioning.list_documents(
                project_id=proj,
                branch=eff_branch,
                status="active",
                source_id=eff_source_id,
                approved_only=is_trainee,
            )
            seen_pairs: set[Tuple[str, str]] = set()
            max_docs = 15
            for doc in docs:
                if len(scanned_doc_keys) >= max_docs or total_chars >= max_total_chars:
                    break
                dk = str(doc.get("doc_key") or "").strip()
                doc_sid = str(doc.get("source_id") or eff_source_id).strip() or eff_source_id
                if not dk or (dk, doc_sid) in seen_pairs:
                    continue
                seen_pairs.add((dk, doc_sid))
                # INV-SEC-06: Enforce document ACL BEFORE reading any doc content when auto-scanning.
                try:
                    sources._enforce_doc_access(
                        proj,
                        dk,
                        account=account,
                        branch=eff_branch,
                        source_id=doc_sid,
                        approved_only=is_trainee,
                    )
                except HTTPException as exc:
                    if exc.status_code == 403:
                        skipped_unauthorized += 1
                        continue
                    raise
                ver = str(doc.get("version") or "").strip() or _resolve_dms_doc_version(
                    proj,
                    dk,
                    "latest",
                    branch=eff_branch,
                    source_id=doc_sid,
                    approved_only=is_trainee,
                )
                if not ver:
                    continue
                md_text, _ = _load_full_dms_markdown(
                    proj,
                    dk,
                    ver,
                    branch=eff_branch,
                    source_id=doc_sid,
                    approved_only=is_trainee,
                )
                if md_text.strip():
                    remaining = max_total_chars - total_chars
                    if remaining <= 0:
                        break
                    chunk = md_text[:remaining]
                    if chunk.strip():
                        texts.append(chunk)
                        total_chars += len(chunk)
                        scanned_doc_keys.append(dk)

        sync_caller: Optional[Callable[..., Any]] = None
        if req.use_llm:
            actor = _actor_username(account)
            sync_caller, _, _, _ = await _resolve_translation_llm_caller(
                username=actor,
                project_id=proj,
            )

        result = await asyncio.to_thread(
            translator.extract_glossary_candidates_from_texts,
            proj,
            texts,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
            max_candidates=req.max_candidates,
            llm_caller=sync_caller,
        )
        return {
            "project_id": proj,
            "docs_scanned": len(scanned_doc_keys),
            "doc_keys_scanned": scanned_doc_keys,
            "skipped_unauthorized": skipped_unauthorized,
            **result,
        }
    except Exception as exc:
        return _handle_domain_error(exc, "post_glossary_auto_extract")


@router.get("/glossary/export")
async def export_translation_glossary(
    request: Request,
    project_id: str = Query(..., min_length=1),
    format: str = Query(default="csv"),
    source_lang: Optional[str] = Query(default=None),
    target_lang: Optional[str] = Query(default=None),
    domain_role: Optional[str] = Query(default=None),
):
    """Export project glossary as CWE-1236-sanitized CSV or JSON with safe headers."""
    proj, _ = _authorize_translate(
        request,
        min_role="reader",
        capability="export:download",
        project_id=project_id,
    )
    try:
        data, media_type, dl_name = translator.export_glossary_bytes(
            proj,
            fmt=format,
            source_lang=source_lang,
            target_lang=target_lang,
            domain_role=domain_role,
        )
        return StreamingResponse(
            io.BytesIO(data),
            media_type=media_type,
            headers=_safe_download_headers(dl_name),
        )
    except Exception as exc:
        return _handle_domain_error(exc, "export_translation_glossary")


@router.post("/glossary/import")
async def import_translation_glossary(
    request: Request,
    project_id: str = Form(..., min_length=1),
    bidirectional: bool = Form(default=False),
    file: UploadFile = File(...),
):
    """Import glossary entries from a `.csv`, `.xlsx`, or `.json` file (max 5,000 rows)."""
    _check_read_only()
    proj, account = _authorize_translate(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=project_id,
    )
    if _is_restricted_role(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Restricted or read-only accounts cannot import glossary terms.",
        )

    filename = str(file.filename or "").strip()
    if not filename:
        await file.close()
        raise HTTPException(status_code=400, detail="Uploaded filename is required")

    try:
        data = await _read_upload_bounded(file, _MAX_GLOSSARY_IMPORT_BYTES)
        result = await asyncio.to_thread(
            translator.import_glossary_file,
            proj,
            filename,
            data,
            actor_username=_actor_username(account),
            bidirectional=bool(bidirectional),
        )
        return {"project_id": proj, **result}
    except Exception as exc:
        return _handle_domain_error(exc, "import_translation_glossary")


@router.post("/glossary", status_code=201)
async def create_translation_glossary_term(
    req: GlossaryTermRequest,
    request: Request,
    upsert: bool = Query(default=True),
):
    """Create (or upsert) a project-scoped glossary entry."""
    _check_read_only()
    proj, account = _authorize_translate(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=req.project_id,
    )
    if _is_restricted_role(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Restricted or read-only accounts cannot modify glossary terms.",
        )
    try:
        term = translator.upsert_glossary_term(
            proj,
            source_term=req.source_term,
            target_term=req.target_term,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
            do_not_translate=req.do_not_translate,
            context_note=req.context_note,
            domain_role=req.domain_role,
            case_sensitive=req.case_sensitive,
            is_active=req.is_active,
            actor_username=_actor_username(account),
            upsert=upsert,
        )
        term.pop("_was_updated", None)
        return {"term": term}
    except Exception as exc:
        return _handle_domain_error(exc, "create_translation_glossary_term")


@router.put("/glossary/{term_id}")
async def update_translation_glossary_term(
    term_id: str,
    req: GlossaryTermUpdateRequest,
    request: Request,
):
    """Update an existing project-scoped glossary entry."""
    _check_read_only()
    proj, account = _authorize_translate(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=req.project_id,
    )
    if _is_restricted_role(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Restricted or read-only accounts cannot modify glossary terms.",
        )
    patch = req.model_dump(exclude_unset=True, exclude={"project_id"})
    try:
        term = translator.update_glossary_term(
            proj,
            term_id,
            patch,
            actor_username=_actor_username(account),
        )
        return {"term": term}
    except Exception as exc:
        return _handle_domain_error(exc, "update_translation_glossary_term")


@router.delete("/glossary/{term_id}")
async def delete_translation_glossary_term(
    term_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Delete a project-scoped glossary entry."""
    _check_read_only()
    proj, account = _authorize_translate(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=project_id,
    )
    if _is_restricted_role(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Restricted or read-only accounts cannot delete glossary terms.",
        )
    try:
        deleted = translator.delete_glossary_term(proj, term_id)
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail=f"Glossary term '{term_id}' not found",
            )
        return {"status": "deleted", "id": term_id}
    except Exception as exc:
        return _handle_domain_error(exc, "delete_translation_glossary_term")
