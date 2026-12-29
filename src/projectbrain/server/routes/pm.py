# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
import asyncio
import inspect
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from ...ai.gemini import GeminiAdapter  # Kept for backward compatibility
from ...ai.runtime_settings import (
    DEFAULT_RAG_GRAPH_LIMIT,
    DEFAULT_RAG_MAX_CONTEXT_TOKENS,
    MAX_RAG_GRAPH_LIMIT,
    MAX_REWRITE_DRAFT_CHARS,
    MAX_REWRITE_INSTRUCTION_CHARS,
    _compact_rag_memory_lines,
    _parse_bool,
    _stitch_draft_continuation,
    get_public_ai_settings_async,
    get_rag_default_limit,
    get_rag_default_min_score,
    get_rag_max_chunks_per_doc,
    get_rag_max_context_tokens,
    get_rag_max_context_tokens_cap,
    get_rag_max_limit,
    get_rag_pinned_max_chars,
    lookup_project_graph_matches,
    run_pm_doc_generation,
    run_pm_doc_generation_stream,
    run_rag_chat,
    run_rag_chat_stream,
    sanitize_conversation_history,
    sanitize_secret,
    test_ai_provider,
    update_ai_settings,
)
from ...core.db import db
from ...core.tenant_manager import parse_tenant_spec
from ...graphify_engine import doc_governance, doc_scope_engine, doc_versioning, pm_release, template_hub
from ...graphify_engine.v31_contracts import get_learned_rules_provider
from ...main import Memory
from ...memory.hsg import resolve_cross_source_relations_summary
from ..security_guards import strip_external_markdown_images, validate_doc_key
from . import auth

router = APIRouter(tags=["pm"])
mem = Memory()
logger = logging.getLogger("server")

_SPEC_JOBS_MAX = 200
_SPEC_JOBS_LOCK = threading.Lock()
_SPEC_JOBS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_SPEC_JOB_TASKS: Set[asyncio.Task[Any]] = set()
_SPEC_TERMINAL_JOB_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


def _prune_spec_jobs_locked() -> None:
    while len(_SPEC_JOBS) > _SPEC_JOBS_MAX:
        evict_key: Optional[str] = None
        for k, v in _SPEC_JOBS.items():
            if v.get("status") in _SPEC_TERMINAL_JOB_STATUSES:
                evict_key = k
                break
        if evict_key is None:
            evict_key = next(iter(_SPEC_JOBS))
        _SPEC_JOBS.pop(evict_key, None)


def _serialize_spec_job(
    job: Dict[str, Any],
    *,
    include_result: bool = False,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "job_id": job["job_id"],
        "project_id": job["project_id"],
        "branch": job["branch"],
        "source_id": job["source_id"],
        "doc_type": job["doc_type"],
        "template_key": job["template_key"],
        "save_as_doc": bool(job["save_as_doc"]),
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


def _create_spec_job(
    *,
    project_id: str,
    branch: str,
    source_id: Optional[str],
    doc_type: str,
    template_key: str,
    save_as_doc: bool,
    created_by: str,
    acl_doc_keys: Optional[Sequence[str]] = None,
    acl_doc_sources: Optional[Dict[str, Tuple[Optional[str], str]]] = None,
) -> Dict[str, Any]:
    job_id = f"specj_{uuid.uuid4().hex}"
    now_ms = int(time.time() * 1000)
    job: Dict[str, Any] = {
        "job_id": job_id,
        "project_id": project_id,
        "branch": branch,
        "source_id": source_id,
        "doc_type": doc_type,
        "template_key": template_key,
        "save_as_doc": bool(save_as_doc),
        "status": "queued",
        "progress": 0,
        "phase": "queued",
        "message": "Document generation queued in background.",
        "created_by": created_by,
        "acl_doc_keys": list(acl_doc_keys or []),
        "acl_doc_sources": dict(acl_doc_sources or {}),
        "created_at": now_ms,
        "updated_at": now_ms,
        "result": None,
        "error": None,
        "cancel_event": threading.Event(),
    }
    with _SPEC_JOBS_LOCK:
        _SPEC_JOBS[job_id] = job
        _SPEC_JOBS.move_to_end(job_id)
        _prune_spec_jobs_locked()
    return job


def _update_spec_job(job_id: str, **updates: Any) -> None:
    now_ms = int(time.time() * 1000)
    with _SPEC_JOBS_LOCK:
        job = _SPEC_JOBS.get(job_id)
        if job is None:
            return
        cur_status = str(job.get("status") or "")
        next_status = updates.get("status")
        if cur_status in _SPEC_TERMINAL_JOB_STATUSES:
            return
        if cur_status in ("cancelling", "cancelled") and next_status in ("queued", "running"):
            updates.pop("status", None)
        if cur_status == "cancelling" and next_status is None:
            updates.pop("phase", None)
            updates.pop("message", None)
        job.update(updates)
        job["updated_at"] = now_ms
        _SPEC_JOBS.move_to_end(job_id)

SUPPORTED_PM_DOC_TYPES: Tuple[str, ...] = (
    "status_report",
    "prd",
    "srs",
    "brd",
    "user_story",
    "gherkin_ac",
    "gap_analysis",
    "api_contract",
    "change_request",
    "adr",
    "test_plan",
    "uat_checklist",
    "release_notes",
    "roadmap",
)

_CORE_LOCAL_RAG_DOC_TYPES = frozenset({"status_report", "prd", "user_story", "roadmap"})

_DOC_ROLE_BY_TEMPLATE: Dict[str, str] = {
    "status_report": "status_report",
    "prd": "prd",
    "srs": "srs",
    "brd": "brd",
    "user_story": "spec",
    "gherkin_ac": "spec",
    "gap_analysis": "spec",
    "api_contract": "api_contract",
    "change_request": "spec",
    "adr": "adr",
    "test_plan": "test_plan",
    "uat_checklist": "test_plan",
    "release_notes": "release_notes",
    "roadmap": "roadmap",
}

_EXTENDED_DOC_TITLES: Dict[str, str] = {
    "srs": "Software Requirements Specification (SRS)",
    "brd": "Business Requirements Document (BRD)",
    "gherkin_ac": "Gherkin Acceptance Criteria (BDD)",
    "gap_analysis": "Current vs Target Gap Analysis",
    "api_contract": "API & Event Contract Specification",
    "change_request": "Change Request (CR) & Impact Summary",
    "adr": "Architecture Decision Record (ADR)",
    "test_plan": "QA / QC Test Plan",
    "uat_checklist": "UAT Verification & Sign-Off Checklist",
    "release_notes": "Release Notes & Changelog",
}


class PMSearchRequest(BaseModel):
    query: str
    user_id: Optional[str] = None
    project_id: Optional[str] = None
    branch: str = "main"
    limit: Optional[int] = Field(default=None, ge=1)
    min_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    max_context_tokens: Optional[int] = Field(default=None, ge=2048)
    max_chunks_per_doc: Optional[int] = Field(default=None, ge=1, le=50)
    author: Optional[str] = None
    source_id: Optional[str] = None
    persona: Optional[str] = None
    visibility_filter: Optional[str] = None
    include_shared_docs: bool = True
    relation_depth: int = 1
    relation_types: Optional[List[str]] = None
    working_set_id: Optional[str] = None
    doc_keys: Optional[List[str]] = None
    use_active_working_set: bool = True
    doc_versions: Optional[Dict[str, str]] = None
    include_source_code: bool = True
    graph_limit: Optional[int] = None
    conversation_history: Optional[List[Dict[str, str]]] = None
    rewrite_draft: Optional[str] = None
    rewrite_instruction: Optional[str] = None


class PMDocRequest(BaseModel):
    prompt: str
    doc_type: Optional[str] = None
    template_id: Optional[str] = None
    template_key: Optional[str] = None
    user_id: Optional[str] = None
    project_id: Optional[str] = None
    branch: str = "main"
    author: Optional[str] = None
    source_id: Optional[str] = None
    persona: Optional[str] = None
    visibility_filter: Optional[str] = None
    include_shared_docs: bool = True
    relation_depth: int = 1
    relation_types: Optional[List[str]] = None
    working_set_id: Optional[str] = None
    doc_keys: Optional[List[str]] = None
    use_active_working_set: bool = True
    doc_versions: Optional[Dict[str, str]] = None
    include_source_code: bool = True
    graph_limit: Optional[int] = None
    save_as_doc: bool = False
    doc_key: Optional[str] = None
    title: Optional[str] = None
    folder_path: str = "/"
    scope: str = "project_shared"
    doc_role: Optional[str] = None
    language: str = "en"
    change_summary: str = ""
    continue_from_text: Optional[str] = None
    background: bool = False


class CopilotUnifiedSearchRequest(BaseModel):
    project_id: Optional[str] = None
    user_id: Optional[str] = None
    query: str = ""
    branch: str = "main"
    source_id: Optional[str] = None
    doc_role: Optional[str] = None
    folder_prefix: Optional[str] = None
    top_k: int = 12
    include_source_code: bool = True
    use_active_working_set: bool = True
    working_set_id: Optional[str] = None


class ReleaseWaiveRequest(BaseModel):
    project_id: str
    release_tag: str
    blocker_type: str
    blocker_ref: str
    severity: str = "high"
    reason: str
    mitigation_plan: str = ""
    expires_at: Optional[int] = None
    second_approver_username: Optional[str] = None
    co_approved_by: Optional[str] = None
    second_approver_role: Optional[str] = None
    requested_by: Optional[str] = None
    approver_role: Optional[str] = None


class ReleaseWaiverRevokeRequest(BaseModel):
    project_id: str
    reason: str = ""


class ReleaseNotesGenerateRequest(BaseModel):
    project_id: str
    from_ref: str
    to_ref: str
    branch: str = "main"
    release_tag: Optional[str] = None
    save_as_doc: bool = False
    doc_key: Optional[str] = None
    template_id: Optional[str] = None
    template_key: Optional[str] = None


class AISettingsUpdateRequest(BaseModel):
    provider: Optional[str] = None
    fallback_to_local_rag: Optional[bool] = None
    emb_kind: Optional[str] = None
    gemini_key: Optional[str] = None
    clear_gemini_key: Optional[bool] = None
    gemini_model: Optional[str] = None
    gemini_base_url: Optional[str] = None
    openai_key: Optional[str] = None
    clear_openai_key: Optional[bool] = None
    openai_base_url: Optional[str] = None
    openai_model: Optional[str] = None
    ollama_url: Optional[str] = None
    ollama_model: Optional[str] = None
    ollama_vision_model: Optional[str] = None
    minimax_key: Optional[str] = None
    clear_minimax_key: Optional[bool] = None
    minimax_base_url: Optional[str] = None
    minimax_model: Optional[str] = None
    local_ai_base_url: Optional[str] = None
    local_ai_model: Optional[str] = None
    local_ai_api_key: Optional[str] = None
    clear_local_ai_key: Optional[bool] = None


class AISettingsTestRequest(AISettingsUpdateRequest):
    pass


def _dump_request_dict(model_obj: Optional[BaseModel]) -> Dict[str, Any]:
    if model_obj is None:
        return {}
    if hasattr(model_obj, "model_dump"):
        return model_obj.model_dump(exclude_unset=True)
    return model_obj.dict(exclude_unset=True)


def _is_portal_only(account: Optional[Dict[str, Any]]) -> bool:
    if not account:
        return False
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    caps = set(account.get("capabilities") or ())
    persona = str(account.get("primary_persona") or "").strip().lower()
    return ("portal:only" in caps) or (persona == "client")


def _is_approved_only_account(account: Optional[Dict[str, Any]]) -> bool:
    """Return True when caller may only view/cite approved active document versions (client/trainee)."""
    if not account:
        return False
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    persona = str(account.get("primary_persona") or "").strip().lower()
    return _is_portal_only(account) or persona in ("client", "trainee")


def _redact_active_scope(
    scope: Optional[Dict[str, Any]],
    account: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Strip denied/unauthorized document key names from `active_scope` for non-admin callers."""
    if not isinstance(scope, dict):
        return scope
    role = str((account or {}).get("role") or "").strip().lower()
    if role == "admin":
        return scope
    redacted = dict(scope)
    if "denied_doc_keys" in redacted:
        redacted["denied_doc_keys"] = []
    if "revoked_or_unauthorized_doc_keys" in redacted:
        redacted["revoked_or_unauthorized_doc_keys"] = []
    return redacted


def _can_download_documents(account: Optional[Dict[str, Any]]) -> bool:
    """Return True iff caller holds `export:download` capability (or anonymous mode is enabled)."""
    if account is None:
        return not auth._is_rest_auth_required()
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return True
    caps = set(account.get("capabilities") or ())
    return "export:download" in caps


def _version_sort_tuple(version: str) -> Tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", str(version or ""))]
    return tuple(nums) if nums else (0,)


def _batch_fetch_citation_versions(
    *,
    base_proj: str,
    candidates: Dict[str, Dict[str, Any]],
    req_source_id: Optional[str],
    eff_branch: str,
    include_shared_docs: bool,
    approved_only: bool,
) -> Dict[str, Tuple[List[Dict[str, Any]], str]]:
    """Batch-fetch `document_versions` for cited docs using `WHERE doc_key IN (...)`."""
    resolved: Dict[str, Tuple[List[Dict[str, Any]], str]] = {}
    if not candidates:
        return resolved

    # Cache branch lineage per (cand_br, cand_src) to avoid repeated master lookups
    lineage_cache: Dict[Tuple[str, str], List[str]] = {}

    def _get_branches(cand_br: str, cand_src: Optional[str]) -> List[str]:
        lk = (cand_br, cand_src or "__default__")
        cached = lineage_cache.get(lk)
        if cached is not None:
            return cached
        brs: List[str] = [cand_br]
        try:
            for anc_br in doc_versioning._get_doc_branch_lineage(base_proj, cand_br, lk[1]):
                if anc_br and anc_br not in brs:
                    brs.append(anc_br)
        except Exception:
            pass
        lineage_cache[lk] = brs
        return brs

    def _get_sources(cand_src: Optional[str]) -> List[Optional[str]]:
        srcs: List[Optional[str]] = [cand_src]
        if include_shared_docs and "__shared__" not in srcs:
            srcs.append("__shared__")
        if req_source_id is None and None not in srcs:
            srcs.append(None)
        return srcs

    # Build ordered attempt lists per doc_key and group by priority tier so common docs resolve in 1 SQL query
    per_doc_attempts: Dict[str, List[Tuple[str, Optional[str]]]] = {}
    max_attempts = 0
    for dk, entry in candidates.items():
        c_src = entry["source_id"] or req_source_id
        c_br = entry["branch"] or eff_branch
        attempts = [
            (br_try, src_try)
            for br_try in _get_branches(c_br, c_src)
            for src_try in _get_sources(c_src)
        ]
        per_doc_attempts[dk] = attempts
        if len(attempts) > max_attempts:
            max_attempts = len(attempts)

    from ...core.db import db as _pb_db
    from ...core.tenant_manager import tenant_context as _tenant_ctx, tenant_manager as _tm

    _BATCH_SIZE = 200
    for tier_idx in range(max_attempts):
        buckets: Dict[Tuple[str, Optional[str]], List[str]] = {}
        for dk, attempts in per_doc_attempts.items():
            if dk in resolved or tier_idx >= len(attempts):
                continue
            buckets.setdefault(attempts[tier_idx], []).append(dk)
        if not buckets:
            break

        for (br_try, src_try), dks in buckets.items():
            eff_src = src_try.strip() if isinstance(src_try, str) and src_try.strip() else None
            is_child = bool(eff_src and eff_src not in ("__default__", "__shared__"))
            ctx_src = doc_versioning._ctx_source_arg(eff_src)
            if is_child:
                try:
                    if not _tm.has_branch(base_proj, br_try, source_id=ctx_src):
                        continue
                except Exception:
                    continue

            grouped_rows: Dict[str, List[Dict[str, Any]]] = {}
            try:
                _pb_db.connect()
                with _tenant_ctx(base_proj, br_try, source_id=ctx_src):
                    for start in range(0, len(dks), _BATCH_SIZE):
                        batch = dks[start : start + _BATCH_SIZE]
                        ph = ",".join("?" for _ in batch)
                        clauses = [
                            "project_id=?",
                            "branch=?",
                            f"doc_key IN ({ph})",
                            "status != 'archived'",
                        ]
                        params: List[Any] = [base_proj, br_try, *batch]
                        if eff_src:
                            clauses.append("COALESCE(source_id, '__default__')=?")
                            params.append(eff_src)
                        if approved_only:
                            clauses.append("status = 'active'")
                            clauses.append("approval_status IN ('approved', 'auto_approved')")
                        sql = (
                            f"SELECT * FROM document_versions WHERE {' AND '.join(clauses)} "
                            "ORDER BY created_at DESC"
                        )
                        rows = _pb_db.fetchall(sql, tuple(params))
                        for r in rows:
                            r_dk = str(r.get("doc_key") or "").strip()
                            if not r_dk:
                                continue
                            tagged = doc_versioning._tag_doc_row(
                                r,
                                default_source=eff_src or "__default__",
                                default_scope=(
                                    "project_shared" if eff_src == "__shared__" else "source"
                                ),
                            )
                            grouped_rows.setdefault(r_dk, []).append(tagged)
            except Exception as exc:
                logger.debug(
                    "Batched citation version lookup failed (%s/%s): %s",
                    br_try,
                    src_try,
                    exc,
                )
                continue

            for r_dk, found_rows in grouped_rows.items():
                if found_rows and r_dk not in resolved:
                    resolved[r_dk] = (found_rows, br_try)

    return resolved


def _build_source_document_citations(
    *,
    base_proj: Optional[str],
    branch: str,
    req_source_id: Optional[str],
    include_shared_docs: bool,
    account: Optional[Dict[str, Any]],
    scope: Dict[str, Any],
    mems: List[Dict[str, Any]],
    pinned_docs_meta: List[Dict[str, Any]],
    preloaded_auth: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Build verifiable, ACL-filtered `source_documents` citations with provenance & gated actions.

    Always returned even when `PB_SILENT_RAG=true` (while `source_memories` stays `[]`),
    and strictly filtered through M9 Document ACL using the pre-resolved `scope`/`preloaded_auth`
    (falling back to `is_doc_authorized` only if called without a resolved scope)
    plus `approved_only` enforcement for `client`/`trainee`.
    """
    if not base_proj:
        return []

    eff_branch = (branch or "main").strip() or "main"
    username = str((account or {}).get("username") or "anonymous").strip() or "anonymous"
    role = str((account or {}).get("role") or "collaborator").strip().lower() or "collaborator"
    persona = str((account or {}).get("primary_persona") or "developer").strip().lower() or "developer"
    approved_only = _is_approved_only_account(account)
    can_download = _can_download_documents(account)

    denied_set: Set[str] = {
        str(k).strip() for k in (scope.get("denied_doc_keys") or []) if str(k).strip()
    }
    raw_allowed = scope.get("allowed_doc_keys")
    allowed_set: Optional[Set[str]] = (
        {str(k).strip() for k in raw_allowed if str(k).strip()}
        if raw_allowed is not None
        else None
    )

    candidates: Dict[str, Dict[str, Any]] = {}

    def _ensure_candidate(
        raw_dk: Any,
        *,
        version: Optional[str] = None,
        source_id: Optional[str] = None,
        doc_branch: Optional[str] = None,
        pinned: bool = False,
    ) -> Optional[Dict[str, Any]]:
        dk = str(raw_dk or "").strip()
        if not dk:
            return None
        try:
            validate_doc_key(dk)
        except HTTPException:
            return None
        entry = candidates.get(dk)
        if entry is None:
            entry = {
                "doc_key": dk,
                "preferred_version": None,
                "pinned": False,
                "source_id": None,
                "branch": None,
                "cited_sections": [],
            }
            candidates[dk] = entry
        clean_ver = str(version or "").strip() or None
        if clean_ver and (pinned or not entry["preferred_version"]):
            entry["preferred_version"] = clean_ver
            if pinned:
                entry["pinned"] = True
        clean_src = str(source_id or "").strip() or None
        if clean_src and (pinned or not entry["source_id"]):
            entry["source_id"] = clean_src
        clean_br = str(doc_branch or "").strip() or None
        if clean_br and (pinned or not entry["branch"]):
            entry["branch"] = clean_br
        return entry

    # 1. Explicitly pinned documents (preserve pinned version precedence)
    for p_meta in (pinned_docs_meta or []):
        if not isinstance(p_meta, dict):
            continue
        _ensure_candidate(
            p_meta.get("doc_key"),
            version=p_meta.get("version"),
            source_id=p_meta.get("source_id"),
            doc_branch=p_meta.get("branch"),
            pinned=True,
        )

    # 2. Retrieved RAG memories (extract doc_key + cited unit_heading / section_path / unit_title)
    for item in (mems or []):
        if not isinstance(item, dict):
            continue
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        entry = _ensure_candidate(
            meta.get("doc_key") or item.get("doc_key"),
            version=meta.get("doc_version") or meta.get("version") or item.get("version"),
            source_id=meta.get("source_id") or item.get("source_id"),
            doc_branch=meta.get("branch") or item.get("branch"),
            pinned=bool(meta.get("pinned")),
        )
        if entry is None:
            continue
        heading = ""
        for field in ("unit_heading", "section_path", "unit_title"):
            cand = str(meta.get(field) or item.get(field) or "").strip()
            if cand:
                heading = cand
                break
        if heading and heading not in entry["cited_sections"]:
            entry["cited_sections"].append(heading)

    # 3. Active/explicit working set documents (authorized subset)
    if scope.get("working_set_id"):
        for ws_dk in (scope.get("allowed_doc_keys") or []):
            _ensure_candidate(ws_dk, source_id=req_source_id, doc_branch=eff_branch)

    if not candidates:
        return []

    scope_is_preresolved = preloaded_auth is not None or ("acl_mode" in scope)
    auth_denied_set: Set[str] = (
        {str(k).strip() for k in (preloaded_auth.get("denied_doc_keys") or set()) if str(k).strip()}
        if preloaded_auth is not None
        else set()
    )
    auth_restricted = bool(preloaded_auth.get("restricted")) if preloaded_auth is not None else False
    auth_allowed_set: Optional[Set[str]] = (
        {str(k).strip() for k in (preloaded_auth.get("authorized_doc_keys") or set()) if str(k).strip()}
        if (preloaded_auth is not None and auth_restricted)
        else None
    )
    auth_approved_keys: Optional[Set[str]] = (
        {
            str(d.get("doc_key") or "").strip()
            for d in (preloaded_auth.get("authorized_docs") or [])
            if str(d.get("doc_key") or "").strip()
        }
        if (preloaded_auth is not None and approved_only)
        else None
    )

    # First filter all candidate doc_keys in O(1) using pre-resolved ACL scope
    authorized_candidates: Dict[str, Dict[str, Any]] = {}
    for dk, entry in candidates.items():
        if dk in denied_set or dk in auth_denied_set:
            continue
        if allowed_set is not None and dk not in allowed_set:
            continue

        if scope_is_preresolved:
            if auth_allowed_set is not None and dk not in auth_allowed_set:
                continue
            if auth_approved_keys is not None and dk not in auth_approved_keys:
                continue
        else:
            cand_src = entry["source_id"] or req_source_id
            cand_br = entry["branch"] or eff_branch
            # Fallback strict M9 check only when caller did not supply a pre-resolved scope
            try:
                authorized = doc_scope_engine.is_doc_authorized(
                    base_proj,
                    dk,
                    username=username,
                    role=role,
                    persona=persona,
                    branch=cand_br,
                    source_id=cand_src,
                    approved_only=approved_only,
                )
            except Exception as exc:
                logger.debug("Citation ACL check failed closed for '%s': %s", dk, exc)
                continue
            if not authorized:
                continue
        authorized_candidates[dk] = entry

    if not authorized_candidates:
        return []

    # Batch-fetch document_versions for all authorized cited docs in 1 query per tier
    batched_versions = _batch_fetch_citation_versions(
        base_proj=base_proj,
        candidates=authorized_candidates,
        req_source_id=req_source_id,
        eff_branch=eff_branch,
        include_shared_docs=include_shared_docs,
        approved_only=approved_only,
    )

    citations: List[Dict[str, Any]] = []
    for dk, entry in authorized_candidates.items():
        hit = batched_versions.get(dk)
        if not hit:
            continue
        ver_rows, resolved_br = hit

        sorted_vers = sorted(
            ver_rows,
            key=lambda r: (
                int(r.get("created_at") or 0),
                _version_sort_tuple(str(r.get("version") or "")),
                str(r.get("version") or ""),
            ),
            reverse=True,
        )

        # Pick exact pinned/retrieved version when present, otherwise newest active row
        pref_ver = entry["preferred_version"]
        current: Optional[Dict[str, Any]] = None
        if pref_ver:
            current = next(
                (r for r in sorted_vers if str(r.get("version") or "") == pref_ver),
                None,
            )
        if current is None:
            current = next(
                (r for r in sorted_vers if str(r.get("status") or "").lower() == "active"),
                sorted_vers[0],
            )

        cur_ver = str(current.get("version") or "").strip()
        if not cur_ver:
            continue

        # Double-check draft/approval isolation for approved_only callers
        if approved_only:
            cur_status = str(current.get("status") or "").lower()
            cur_ap = str(current.get("approval_status") or "").lower()
            if cur_status != "active" or cur_ap not in ("approved", "auto_approved"):
                continue

        # Restrict version list to same source_id bucket when multiple sources exist
        eff_src = str(current.get("source_id") or "__default__").strip() or "__default__"
        same_src_vers = [
            r
            for r in sorted_vers
            if (str(r.get("source_id") or "__default__").strip() or "__default__") == eff_src
        ]
        if same_src_vers:
            sorted_vers = same_src_vers

        version_count = len(sorted_vers)
        cur_parent = str(current.get("parent_version") or "").strip()
        other_vers = {
            str(r.get("version") or "").strip()
            for r in sorted_vers
            if str(r.get("version") or "").strip() != cur_ver
        }
        if cur_parent and cur_parent in other_vers:
            previous_version: Optional[str] = cur_parent
        else:
            cur_idx = next(
                (i for i, r in enumerate(sorted_vers) if str(r.get("version") or "").strip() == cur_ver),
                0,
            )
            if cur_idx + 1 < version_count:
                previous_version = str(sorted_vers[cur_idx + 1].get("version") or "").strip() or None
            else:
                previous_version = None

        has_changes = bool(previous_version is not None and version_count > 1)
        can_diff = has_changes

        eff_doc_branch = str(current.get("branch") or resolved_br or eff_branch).strip() or eff_branch
        eff_scope = str(
            current.get("scope") or ("project_shared" if eff_src == "__shared__" else "source")
        ).strip()
        eff_approval = str(current.get("approval_status") or "").strip()
        raw_status = str(current.get("status") or "active").strip()
        citation_status = eff_approval if eff_approval else raw_status

        q_dk = quote(dk, safe="")
        q_ver = quote(cur_ver, safe="")
        qs = f"project_id={quote(base_proj, safe='')}&branch={quote(eff_doc_branch, safe='')}"
        if eff_src != "__default__":
            qs += f"&source_id={quote(eff_src, safe='')}"

        view_url = f"/app/docs?doc_key={q_dk}&version={q_ver}"
        content_api = f"/sources/documents/{q_dk}/versions/{q_ver}/content?{qs}"
        download_api = f"/sources/documents/{q_dk}/versions/{q_ver}/download?{qs}" if can_download else None
        diff_url = (
            f"/app/docs?doc_key={q_dk}&diff_from={quote(previous_version, safe='')}&diff_to={q_ver}"
            if (can_diff and previous_version)
            else None
        )

        raw_approved_at = current.get("approved_at")
        citations.append(
            {
                "doc_key": dk,
                "title": str(current.get("title") or current.get("filename") or dk),
                "filename": str(current.get("filename") or f"{dk}.md"),
                "folder_path": str(current.get("folder_path") or "/"),
                "source_id": eff_src,
                "scope": eff_scope,
                "doc_role": str(current.get("doc_role") or "general"),
                "version": cur_ver,
                "status": citation_status,
                "uploaded_by": str(current.get("created_by_username") or current.get("author") or "system"),
                "created_at": int(current.get("created_at") or 0),
                "approved_by": current.get("approved_by"),
                "approved_at": int(raw_approved_at) if raw_approved_at is not None else None,
                "version_count": version_count,
                "has_changes": has_changes,
                "previous_version": previous_version,
                "change_summary": str(current.get("change_summary") or ""),
                "cited_sections": list(entry["cited_sections"]),
                "can_view": True,
                "can_download": can_download,
                "can_diff": can_diff,
                "view_url": view_url,
                "content_api": content_api,
                "download_api": download_api,
                "diff_url": diff_url,
            }
        )

    return citations


def _authorize_pm(
    request: Optional[Request],
    *,
    min_role: str = "reader",
    capability: Optional[str] = None,
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
    block_default_seed_token: bool = False,
    require_auth: bool = False,
) -> Optional[Dict[str, Any]]:
    account = auth._require_capability(
        request,
        min_role=min_role,
        capability=capability,
        project_id=project_id,
        source_id=source_id,
        block_default_seed_token=block_default_seed_token,
        require_auth=require_auth,
    )
    if _is_portal_only(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access internal PM endpoints.",
        )
    return account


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


def _enforce_admin_if_authenticated(request: Optional[Request]) -> Optional[Dict[str, Any]]:
    account = auth.get_authenticated_account(request)
    if account and account.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Permission denied: Admin role required.")
    if auth._is_rest_auth_required() and not account:
        raise HTTPException(
            status_code=401,
            detail="Authentication required: Valid admin token required.",
        )
    return account


def _resolve_project_and_branch(
    project_id: Optional[str],
    user_id: Optional[str],
    branch: Optional[str] = "main",
) -> Tuple[Optional[str], Optional[str], str]:
    """Return `(mem_user_id, base_project_id, effective_branch)` preserving backward compatibility."""
    raw = (project_id or user_id or "").strip()
    req_branch = (branch or "main").strip() or "main"
    if not raw:
        return None, None, req_branch

    base_proj, _, parsed_branch = parse_tenant_spec(raw, default_branch=req_branch)
    eff_branch = req_branch if (":" not in raw or (branch and branch != "main")) else parsed_branch
    if ":" in raw and raw == user_id and not project_id:
        mem_user_id = raw
    else:
        mem_user_id = f"{base_proj}:{eff_branch}" if eff_branch else base_proj
    return mem_user_id, base_proj, eff_branch


def _filter_supported_kwargs(fn: Any, candidate_kwargs: Dict[str, Any]) -> Dict[str, Any]:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidate_kwargs)
    return {k: v for k, v in candidate_kwargs.items() if k in params}


_DOC_NODE_KINDS = frozenset({"document", "shared_doc", "doc_section", "markdown"})
_DOC_FILE_EXTS = (".md", ".markdown", ".pdf", ".docx", ".txt", ".xlsx", ".pptx", ".rst")


def _resolve_graph_limit(
    raw_limit: Optional[int],
    default: int = DEFAULT_RAG_GRAPH_LIMIT,
) -> int:
    if raw_limit is None:
        val = default
    else:
        try:
            val = int(raw_limit)
        except (TypeError, ValueError):
            val = default
    return max(1, min(val, MAX_RAG_GRAPH_LIMIT))


def _resolve_pm_include_sources(
    base_proj: Optional[str],
    *,
    source_id: Optional[str],
    include_shared_docs: bool,
    mem_user_id: Optional[str],
) -> Optional[List[str]]:
    if source_id is not None or not base_proj or "%" in (mem_user_id or ""):
        return None
    sources: List[str] = ["__default__"]
    try:
        from ...core.tenant_manager import tenant_manager

        for s_meta in tenant_manager.list_project_sources(base_proj):
            sid = str(s_meta.get("source_id") or "").strip()
            if sid and sid not in ("__default__", "__shared__") and sid not in sources:
                sources.append(sid)
    except Exception:
        pass
    if include_shared_docs and "__shared__" not in sources:
        sources.append("__shared__")
    return sources


def _resolve_pm_doc_scope_with_auth(
    base_proj: Optional[str],
    *,
    account: Optional[Dict[str, Any]],
    branch: str,
    source_id: Optional[str],
    working_set_id: Optional[str],
    doc_keys: Optional[List[str]],
    use_active_working_set: bool,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], Optional[List[Dict[str, Any]]]]:
    is_approved_only = _is_approved_only_account(account)
    if base_proj:
        username = str((account or {}).get("username") or "anonymous").strip() or "anonymous"
        role = str((account or {}).get("role") or "collaborator").strip().lower() or "collaborator"
        persona = str((account or {}).get("primary_persona") or "developer").strip().lower() or "developer"
        cand_docs = doc_scope_engine._load_candidate_documents(
            base_proj,
            branch=branch,
            source_id=source_id,
            approved_only=is_approved_only,
        )
        auth = doc_scope_engine.resolve_authorized_doc_keys(
            base_proj,
            username=username,
            role=role,
            persona=persona,
            branch=branch,
            source_id=source_id,
            approved_only=is_approved_only,
            preloaded_candidates=cand_docs,
        )
        scope = doc_scope_engine.resolve_effective_doc_scope(
            base_proj,
            username=username,
            role=role,
            persona=persona,
            branch=branch,
            source_id=source_id,
            working_set_id=working_set_id,
            doc_keys=doc_keys,
            use_active_working_set=use_active_working_set,
            approved_only=is_approved_only,
            preloaded_auth=auth,
        )
        return scope, auth, cand_docs
    return (
        _resolve_pm_doc_scope(
            base_proj,
            account=account,
            branch=branch,
            source_id=source_id,
            working_set_id=working_set_id,
            doc_keys=doc_keys,
            use_active_working_set=use_active_working_set,
        ),
        None,
        None,
    )


def _resolve_pm_doc_scope(
    base_proj: Optional[str],
    *,
    account: Optional[Dict[str, Any]],
    branch: str,
    source_id: Optional[str],
    working_set_id: Optional[str],
    doc_keys: Optional[List[str]],
    use_active_working_set: bool,
) -> Dict[str, Any]:
    is_approved_only = _is_approved_only_account(account)
    if base_proj:
        return doc_scope_engine.resolve_effective_doc_scope(
            base_proj,
            username=str((account or {}).get("username") or "anonymous").strip() or "anonymous",
            role=str((account or {}).get("role") or "collaborator").strip().lower()
            or "collaborator",
            persona=str((account or {}).get("primary_persona") or "developer").strip().lower()
            or "developer",
            branch=branch,
            source_id=source_id,
            working_set_id=working_set_id,
            doc_keys=doc_keys,
            use_active_working_set=use_active_working_set,
            approved_only=is_approved_only,
        )
    explicit_keys = (
        list(dict.fromkeys(str(k).strip() for k in doc_keys if str(k).strip()))
        if doc_keys
        else None
    )
    return {
        "is_scoped": bool(explicit_keys),
        "restricted_by_acl": False,
        "allowed_doc_keys": explicit_keys,
        "denied_doc_keys": [],
        "working_set_id": None,
        "working_set_name": None,
        "total_project_docs": 0,
        "authorized_docs_count": 0,
        "selected_docs_count": len(explicit_keys or []),
        "effective_docs_count": len(explicit_keys or []),
        "revoked_count": 0,
        "revoked_or_unauthorized_doc_keys": [],
        "acl_mode": "legacy_open",
    }


def _merge_requested_doc_keys(
    doc_keys: Optional[List[str]],
    doc_versions: Optional[Dict[str, str]],
) -> Optional[List[str]]:
    merged: List[str] = []
    seen: Set[str] = set()
    for raw in (doc_keys or []):
        dk = str(raw or "").strip()
        if dk and dk not in seen:
            seen.add(dk)
            merged.append(dk)
    if isinstance(doc_versions, dict):
        for raw in doc_versions.keys():
            dk = str(raw or "").strip()
            if dk and dk not in seen:
                seen.add(dk)
                merged.append(dk)
    return merged or None


def _load_pinned_doc_memories(
    project_id: Optional[str],
    *,
    doc_versions: Optional[Dict[str, str]],
    allowed_doc_keys: Optional[List[str]],
    denied_doc_keys: Optional[List[str]],
    branch: str = "main",
    source_id: Optional[str] = None,
    approved_only: bool = False,
    max_total_chars: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Load pinned document versions as RAG memory items while strictly enforcing M9 ACL and aggregate cap."""
    if not project_id or not isinstance(doc_versions, dict) or not doc_versions:
        return [], []

    denied_set: Set[str] = {
        str(k).strip() for k in (denied_doc_keys or []) if str(k).strip()
    }
    allowed_set: Optional[Set[str]] = (
        {str(k).strip() for k in allowed_doc_keys if str(k).strip()}
        if allowed_doc_keys is not None
        else None
    )

    pinned_mems: List[Dict[str, Any]] = []
    pinned_meta: List[Dict[str, Any]] = []
    eff_max_total = max(
        1000,
        int(max_total_chars) if max_total_chars is not None else get_rag_pinned_max_chars(),
    )
    used_chars = 0

    for raw_dk, raw_ver in doc_versions.items():
        if used_chars >= eff_max_total:
            break
        dk = str(raw_dk or "").strip()
        ver = str(raw_ver or "").strip()
        if not dk or not ver:
            continue
        if dk in denied_set:
            continue
        if allowed_set is not None and dk not in allowed_set:
            continue

        try:
            doc_data = doc_versioning.get_document_content(
                project_id=project_id,
                doc_key=dk,
                version=ver,
                branch=branch,
                source_id=source_id,
                format="markdown",
                unit_offset=0,
                unit_limit=25,
                approved_only=approved_only,
            )
        except Exception as exc:
            logger.debug(
                "Skipping pinned doc '%s' version '%s' on project '%s': %s",
                dk,
                ver,
                project_id,
                exc,
            )
            continue

        md = str(doc_data.get("markdown_content") or "").strip()
        if not md:
            md = str(doc_data.get("change_summary") or doc_data.get("title") or "").strip()
        if not md:
            continue

        eff_src = str(doc_data.get("source_id") or source_id or "__default__")
        eff_br = str(doc_data.get("branch") or branch or "main")
        title = str(doc_data.get("title") or dk)
        filename = str(doc_data.get("filename") or f"{dk}.md")

        remaining = eff_max_total - used_chars
        per_doc_cap = min(12000, max(600, remaining))
        content_text = f"[Pinned Document: {title} ({dk} @ {ver})]\n{md}"[:per_doc_cap]
        used_chars += len(content_text)

        pinned_mems.append(
            {
                "id": f"pinned::{dk}::{ver}",
                "content": content_text,
                "score": 0.99,
                "primary_sector": "semantic",
                "source_id": eff_src,
                "metadata": {
                    "doc_key": dk,
                    "version": ver,
                    "source_id": eff_src,
                    "branch": eff_br,
                    "pinned": True,
                    "filename": filename,
                    "title": title,
                },
            }
        )
        pinned_meta.append(
            {
                "doc_key": dk,
                "version": ver,
                "title": title,
                "filename": filename,
                "source_id": eff_src,
                "branch": eff_br,
                "total_units": int(doc_data.get("total_units") or 0),
                "content_length": len(md),
            }
        )

    return pinned_mems, pinned_meta


def _prepend_pinned_memories(
    pinned_mems: List[Dict[str, Any]],
    mems: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    if not pinned_mems:
        return list(mems or [])

    pinned_versions: Dict[str, str] = {}
    seen_ids: Set[str] = set()
    combined: List[Dict[str, Any]] = []

    for item in pinned_mems:
        mid = str(item.get("id") or "")
        if mid:
            seen_ids.add(mid)
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        dk = str(meta.get("doc_key") or "").strip()
        ver = str(meta.get("version") or "").strip()
        if dk and ver:
            pinned_versions[dk] = ver
        combined.append(item)

    for item in (mems or []):
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "")
        if mid and mid in seen_ids:
            continue
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        dk = str(meta.get("doc_key") or item.get("doc_key") or "").strip()
        if dk and dk in pinned_versions:
            ver = str(meta.get("version") or item.get("version") or "").strip()
            if ver and ver != pinned_versions[dk]:
                continue
        if mid:
            seen_ids.add(mid)
        combined.append(item)

    return combined


def _slugify_doc_token(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(raw or "").lower()).strip("_")


def _filter_graph_nodes_by_doc_scope(
    graph_nodes: List[Dict[str, Any]],
    scope: Dict[str, Any],
    *,
    project_id: Optional[str],
    branch: str,
    source_id: Optional[str],
    preloaded_candidate_docs: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    allowed_keys = scope.get("allowed_doc_keys")
    denied_set: Set[str] = {
        str(k).strip() for k in (scope.get("denied_doc_keys") or []) if str(k).strip()
    }
    allowed_set: Optional[Set[str]] = (
        {str(k).strip() for k in allowed_keys if str(k).strip()}
        if allowed_keys is not None
        else None
    )
    if allowed_set is None and not denied_set:
        return graph_nodes
    if not graph_nodes:
        return []

    filename_to_keys: Dict[str, Set[str]] = {}
    slug_to_keys: Dict[str, Set[str]] = {}
    if project_id:
        try:
            cand_docs = (
                list(preloaded_candidate_docs)
                if preloaded_candidate_docs is not None
                else doc_scope_engine._load_candidate_documents(
                    project_id,
                    branch=branch,
                    source_id=source_id,
                    approved_only=False,
                )
            )
            for doc in cand_docs:
                dk = str(doc.get("doc_key") or "").strip()
                if not dk:
                    continue
                fname = str(doc.get("filename") or "").strip()
                if fname:
                    norm_fn = fname.replace("\\", "/").lower()
                    filename_to_keys.setdefault(norm_fn, set()).add(dk)
                    filename_to_keys.setdefault(Path(norm_fn).name, set()).add(dk)
                    fn_slug = _slugify_doc_token(Path(fname).stem)
                    if fn_slug:
                        slug_to_keys.setdefault(f"doc_{fn_slug}", set()).add(dk)
                dk_slug = _slugify_doc_token(dk)
                if dk_slug:
                    slug_to_keys.setdefault(f"doc_{dk_slug}", set()).add(dk)
        except Exception:
            pass

    sorted_slug_prefixes = sorted(slug_to_keys.keys(), key=len, reverse=True)

    def _is_key_allowed(dk: str) -> bool:
        if dk in denied_set:
            return False
        if allowed_set is not None:
            return dk in allowed_set
        return True

    filtered: List[Dict[str, Any]] = []
    for node in graph_nodes:
        if not isinstance(node, dict):
            continue
        meta = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
        nid = str(node.get("id") or "").strip()
        kind = str(node.get("kind") or meta.get("kind") or "").strip().lower()
        src_file = str(node.get("source_file") or "").replace("\\", "/").strip()
        src_file_low = src_file.lower()

        explicit_dk = str(node.get("doc_key") or meta.get("doc_key") or "").strip()
        if not explicit_dk and nid.startswith("shared_doc::"):
            parts = nid.split("::")
            if len(parts) >= 2 and parts[1].strip():
                explicit_dk = parts[1].strip()

        if explicit_dk:
            if _is_key_allowed(explicit_dk):
                filtered.append(node)
            continue

        matched_dks: Set[str] = set()
        if src_file_low:
            matched_dks.update(filename_to_keys.get(src_file_low, set()))
            matched_dks.update(filename_to_keys.get(Path(src_file_low).name, set()))
        if not matched_dks and nid.startswith("doc_"):
            for pref in sorted_slug_prefixes:
                if nid == pref or nid.startswith(pref + "_"):
                    matched_dks.update(slug_to_keys[pref])
                    break

        if matched_dks:
            if any(_is_key_allowed(dk) for dk in matched_dks):
                filtered.append(node)
            continue

        is_doc_node = (
            kind in _DOC_NODE_KINDS
            or nid.startswith(("doc_", "shared_doc::"))
            or src_file_low.endswith(_DOC_FILE_EXTS)
        )
        if is_doc_node:
            if allowed_set is not None:
                continue
            stem_dk = Path(src_file).stem.strip() if src_file else ""
            if stem_dk and stem_dk in denied_set:
                continue
            filtered.append(node)
            continue

        filtered.append(node)

    return filtered


def _format_rule_attribution(rule: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "rule_id": rule.get("id"),
        "rule_code": rule.get("rule_code"),
        "visibility": rule.get("visibility", "internal"),
        "contributed_by": rule.get("contributed_by_username"),
        "persona": rule.get("contributed_by_persona"),
        "approved_by": rule.get("approved_by_username"),
        "responsible_owner": rule.get("responsible_owner"),
        "approved_at": rule.get("approved_at"),
        "verified_correction": rule.get("verified_correction"),
    }


async def _retrieve_applied_learned_rules(
    *,
    project_id: Optional[str],
    query: str,
    source_id: Optional[str],
    doc_key: Optional[str],
    persona: Optional[str],
    visibility_filter: Optional[str],
    source_surface: str,
    actor_username: Optional[str],
) -> List[Dict[str, Any]]:
    if not project_id:
        return []
    try:
        provider = get_learned_rules_provider(fallback_noop=True)
        if provider is None:
            return []
        rules = await provider.retrieve_matching_rules(
            project_id=project_id,
            query=query,
            source_id=source_id,
            doc_key=doc_key,
            persona=persona,
            visibility_filter=visibility_filter,
            top_k=5,
            source_surface=source_surface,
            actor_username=actor_username,
        )
        return [_format_rule_attribution(r) for r in (rules or [])]
    except Exception:
        return []


def _load_document_template(
    template_key: str, project_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    try:
        templates = doc_governance.list_templates(project_id=project_id)
        for tpl in templates:
            if str(tpl.get("template_key") or "").strip().lower() == template_key:
                return tpl
    except Exception:
        pass
    return None


def _parse_template_schema_dict(raw_schema: Any) -> Optional[Dict[str, Any]]:
    """Safely parse `schema_json` (dict or JSON string) into a non-empty dict or None."""
    if isinstance(raw_schema, dict):
        return raw_schema if raw_schema else None
    if isinstance(raw_schema, str) and raw_schema.strip():
        try:
            parsed = json.loads(raw_schema)
            if isinstance(parsed, dict) and parsed:
                return parsed
        except Exception:
            return None
    return None


def _format_template_applied(tpl_row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return safe, OS-path-free `template_applied` metadata for PM doc responses."""
    if not tpl_row:
        return None
    return {
        "id": tpl_row.get("id"),
        "template_key": tpl_row.get("template_key"),
        "title": tpl_row.get("title"),
        "format_type": tpl_row.get("format_type") or "markdown",
        "version": int(tpl_row.get("version") or 1),
    }


def _has_local_rag_template(
    tpl_row: Optional[Dict[str, Any]],
    template_schema: Optional[Dict[str, Any]],
) -> bool:
    """Return True when `synthesize_local_pm_doc()` will render via template_markdown or template_schema."""
    if str((tpl_row or {}).get("markdown_template") or "").strip():
        return True
    return isinstance(template_schema, dict) and bool(
        template_schema.get("headings")
        or template_schema.get("sheets")
        or template_schema.get("tables")
    )


def _render_extended_local_pm_doc(
    prompt: str,
    template_key: str,
    template_row: Optional[Dict[str, Any]],
    memories: List[Dict[str, Any]],
    graph_nodes: List[Dict[str, Any]],
    cross_source_relations: List[Dict[str, Any]],
    applied_rules: List[Dict[str, Any]],
) -> str:
    """Render structured Markdown for extended v3.1 PM/BA/QC/Arch template keys in Local RAG mode."""
    title = (
        str(template_row.get("title") or "").strip()
        if template_row
        else ""
    ) or _EXTENDED_DOC_TITLES.get(template_key, template_key.replace("_", " ").title())
    desc = str((template_row or {}).get("description") or "").strip()
    raw_tpl = str((template_row or {}).get("markdown_template") or "").strip()
    tpl_schema = _parse_template_schema_dict((template_row or {}).get("schema_json"))

    lines: List[str] = [f"# {title}", f"**Scope / Request:** {prompt}", f"**Template:** `{template_key}`"]
    if desc:
        lines.append(f"**Summary:** {desc}")
    lines.append("")

    mem_bullets = [
        f"- [{m.get('primary_sector', 'semantic')}] {' '.join(str(m.get('content') or '').split())[:220]}"
        for m in memories[:8]
        if m.get("content")
    ]
    sym_bullets: List[str] = []
    for n in graph_nodes[:20]:
        loc_str = f" ({n['source_location']})" if n.get("source_location") else ""
        src_id = str(n.get("source_id") or "").strip()
        src_str = f" [source: `{src_id}`]" if src_id and src_id != "__default__" else ""
        sym_bullets.append(
            f"- `{n.get('label')}` (`{n.get('kind', 'symbol')}`) in `{n.get('source_file') or 'n/a'}`{loc_str}{src_str}"
        )

    if raw_tpl:
        # Preserve template headings while filling {{var}} placeholders cleanly.
        rendered_tpl = re.sub(
            r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}",
            lambda m: prompt if m.group(1).lower() in ("feature_name", "system_name", "initiative_name", "title", "topic", "project_name", "story_title", "feature_title", "service_name", "scope") else f"[{m.group(1).replace('_', ' ')}]",
            raw_tpl,
        )
        # Drop top H1 only when it duplicates the emitted title line verbatim.
        tpl_lines = rendered_tpl.splitlines()
        if (
            tpl_lines
            and tpl_lines[0].startswith("# ")
            and tpl_lines[0][2:].strip().lower() == title.strip().lower()
        ):
            tpl_lines = tpl_lines[1:]
        lines.extend(tpl_lines)
        lines.append("")
    elif tpl_schema:
        schema_headings = [
            h for h in (tpl_schema.get("headings") or [])
            if isinstance(h, dict) and str(h.get("text") or "").strip()
        ]
        for h in schema_headings[:30]:
            lvl = max(2, min(int(h.get("level") or 2), 6))
            lines.append(f"{'#' * lvl} {str(h.get('text')).strip()}")
            lines.append("")
        sheets = tpl_schema.get("sheets") or []
        tables = tpl_schema.get("tables") or []
        cols: List[str] = []
        if sheets and isinstance(sheets[0], dict):
            cols = [
                str(c.get("header") or "").strip()
                for c in (sheets[0].get("columns") or [])
                if isinstance(c, dict) and str(c.get("header") or "").strip()
            ]
        elif tables and isinstance(tables[0], dict):
            cols = [
                str(h or "").strip()
                for h in (tables[0].get("headers") or [])
                if str(h or "").strip()
            ]
        if cols:
            safe_cols = [c.replace("|", "\\|") for c in cols]
            lines.append("| " + " | ".join(safe_cols) + " |")
            lines.append("| " + " | ".join("---" for _ in safe_cols) + " |")
            lines.append("| " + " | ".join(f"[TODO: {c}]" for c in safe_cols) + " |")
            lines.append("")

    lines.append("## Grounded Project Context")
    lines.extend(mem_bullets or [f"- No pre-existing project memories matched `{prompt}`; generated structured scaffold."])
    if sym_bullets:
        lines.extend(["", "## Referenced Code & Knowledge Graph Symbols", *sym_bullets])
    if cross_source_relations:
        lines.extend(["", "## Cross-Source Dependencies & Contracts"])
        for rel in cross_source_relations[:8]:
            f_src = rel.get("from_source") or rel.get("src_source_id") or "?"
            t_src = rel.get("to_source") or rel.get("dst_source_id") or "?"
            r_type = rel.get("relation_type") or "relates_to"
            ck = rel.get("contract_key") or ""
            lines.append(f"- `{f_src}` --[{r_type} {ck}]--> `{t_src}`")
    if applied_rules:
        lines.extend(["", "## Applied Verified Knowledge Rules (M8)"])
        for rule in applied_rules:
            lines.append(
                f"- `[{rule.get('rule_code')}]` {rule.get('verified_correction') or ''}"
            )
    return strip_external_markdown_images("\n".join(lines).strip()) + "\n"


def _resolve_second_approver_role(username: Optional[str]) -> Optional[str]:
    if not username:
        return None
    try:
        if db.conn is None:
            db.connect()
        row = db.fetchone(
            "SELECT username, role, status FROM mcp_accounts WHERE username = ?",
            (username,),
        )
        if not row:
            return None
        if str(row.get("status") or "active").lower() == "suspended":
            raise HTTPException(status_code=403, detail=f"Second approver '{username}' is suspended.")
        base_role = str(row.get("role") or "reader").strip().lower()
        if base_role == "admin":
            return "admin"
        persona_info = auth._resolve_persona_for_account(username, base_role, base_role)
        return str(persona_info.get("primary_persona") or base_role).strip().lower()
    except HTTPException:
        raise
    except Exception:
        return None


def _raise_pm_release_http_error(exc: Exception) -> None:
    if isinstance(exc, pm_release.GovernancePermissionError):
        raise HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, pm_release.ValidationError):
        raise HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, pm_release.NotFoundError):
        raise HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, pm_release.ConflictError):
        raise HTTPException(status_code=409, detail=str(exc))
    raise exc


@router.get("/ai-settings")
async def get_ai_settings_endpoint(
    request: Request = None,
    probe_ollama: bool = Query(default=True),
    project_id: Optional[str] = Query(default=None),
):
    effective_pid = (project_id.strip() or None) if isinstance(project_id, str) else None
    if effective_pid is None and request is not None:
        acct = auth.get_authenticated_account(request)
        if (
            acct
            and str(acct.get("role") or "").strip().lower() != "admin"
            and not _is_portal_only(acct)
        ):
            raw_allowed = str(acct.get("allowed_projects") or "*").strip() or "*"
            if raw_allowed not in ("*", "__none__"):
                for cand in raw_allowed.split(","):
                    cleaned = cand.strip()
                    if cleaned and cleaned not in ("*", "__none__"):
                        effective_pid = cleaned
                        break
    _authorize_pm(request, min_role="reader", project_id=effective_pid)
    return await get_public_ai_settings_async(probe_ollama=probe_ollama)


@router.put("/ai-settings")
async def put_ai_settings_endpoint(
    req: AISettingsUpdateRequest,
    request: Request = None,
    probe_ollama: bool = Query(default=False),
):
    account = _enforce_admin_if_authenticated(request)
    _check_read_only()
    payload = _dump_request_dict(req)
    try:
        _, audit_summary = update_ai_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    audit_fn = getattr(auth, "_record_audit", None) or getattr(auth, "_log_audit", None)
    if callable(audit_fn):
        audit_fn(
            "ai_settings_updated",
            "success",
            actor_username=(account or {}).get("username"),
            request=request,
            details=audit_summary,
        )

    public_settings = await get_public_ai_settings_async(probe_ollama=probe_ollama)
    return {"status": "success", "settings": public_settings, **public_settings}


@router.post("/ai-settings/test")
async def test_ai_settings_endpoint(
    req: Optional[AISettingsTestRequest] = Body(default=None),
    request: Request = None,
):
    _enforce_admin_if_authenticated(request)
    overrides = _dump_request_dict(req)
    return await test_ai_provider(overrides=overrides or None)


_SSE_HEADERS: Dict[str, str] = {
    "Content-Type": "text/event-stream",
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


def _format_sse_event(event_name: str, data: Dict[str, Any]) -> str:
    """Format a structured Server-Sent Event frame."""
    return f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _is_silent_rag_enabled() -> bool:
    """Return whether Silent RAG mode is active via `PB_SILENT_RAG`."""
    return _parse_bool(os.getenv("PB_SILENT_RAG"), False)


def _sanitize_conversation_history(
    raw_history: Optional[Sequence[Dict[str, Any]]],
) -> List[Dict[str, str]]:
    """Permit only `user`/`assistant` roles (dropping `system`/`developer`/etc.), last 20 turns, 8k chars/turn."""
    return sanitize_conversation_history(raw_history)


def _trim_optional_text(val: Optional[str], max_chars: int) -> Optional[str]:
    if val is None:
        return None
    cleaned = str(val).strip()
    if not cleaned:
        return None
    return cleaned[:max_chars].strip() or None


def _build_pm_retrieval_query(
    query: str,
    conversation_history: Sequence[Dict[str, str]],
    rewrite_draft: Optional[str],
    rewrite_instruction: Optional[str],
) -> str:
    """Enrich short follow-up or rewrite queries with the most recent prior user topic for RAG retrieval."""
    base_q = (query or "").strip()
    is_rewrite = bool(rewrite_draft)
    parts: List[str] = []
    if conversation_history and (len(base_q) < 120 or is_rewrite):
        prior_user = next(
            (
                str(turn.get("content") or "").strip()
                for turn in reversed(conversation_history)
                if turn.get("role") == "user" and str(turn.get("content") or "").strip()
            ),
            "",
        )
        if prior_user:
            prior_snip = prior_user[:400].strip()
            if prior_snip and prior_snip.lower() != base_q.lower():
                parts.append(prior_snip)
    if base_q:
        parts.append(base_q)
    if is_rewrite and rewrite_instruction:
        inst_snip = rewrite_instruction.strip()[:300]
        if inst_snip and inst_snip.lower() not in " ".join(parts).lower():
            parts.append(inst_snip)
    return "\n".join(parts).strip() or base_q or (rewrite_instruction or "")


_HYBRID_EXT_STRIP_RE = re.compile(
    r"\.(?:pdf|docx?|xlsx?|pptx?|csv|md|markdown|txt|rst|json|ya?ml)$", re.IGNORECASE
)
_HYBRID_IDENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{3,}")
_HYBRID_STOPWORDS = frozenset({
    "file", "files", "document", "documents", "doc", "docs", "what", "which",
    "about", "with", "from", "that", "this", "have", "does", "show", "tell",
    "find", "explain", "describe", "please", "content", "summary", "standard",
})


def _extract_hybrid_query_identifiers(query: str) -> Tuple[List[str], Set[str]]:
    """Extract candidate filename/doc-code identifiers and salient feature tokens."""
    idents: List[str] = []
    seen_i: Set[str] = set()
    salient: Set[str] = set()
    for m_tok in _HYBRID_IDENT_RE.findall(query or ""):
        low = m_tok.lower().strip("._-")
        stem = _HYBRID_EXT_STRIP_RE.sub("", low).strip("._-")
        if len(stem) < 4 or stem in _HYBRID_STOPWORDS:
            continue
        is_code = any(ch in stem for ch in ("_", "-", ".")) or any(ch.isdigit() for ch in stem)
        if is_code and stem not in seen_i:
            seen_i.add(stem)
            idents.append(stem)
        for sub in re.split(r"[^a-z0-9]+", stem):
            if len(sub) >= 4 and sub not in _HYBRID_STOPWORDS:
                salient.add(sub)
    return idents, salient


def _load_hybrid_lexical_memories(
    base_proj: Optional[str],
    retrieval_query: str,
    *,
    account: Optional[Dict[str, Any]],
    scope: Dict[str, Any],
    branch: str,
    source_id: Optional[str],
    eff_limit: int,
    max_chunks_per_doc: Optional[int],
    include_shared_docs: bool = True,
    visibility_filter: Optional[str] = None,
    eff_min_score: float = 0.0,
    preloaded_auth: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Retrieve exact filename / doc_key / title / unit_title matches respecting ACL & scope."""
    if not base_proj or not (retrieval_query or "").strip():
        return [], []

    q_low = retrieval_query.strip().lower()
    idents, salient_tokens = _extract_hybrid_query_identifiers(retrieval_query)
    username = str((account or {}).get("username") or "anonymous").strip() or "anonymous"
    role = str((account or {}).get("role") or "collaborator").strip().lower() or "collaborator"
    persona = str((account or {}).get("primary_persona") or "developer").strip().lower() or "developer"
    approved_only = _is_approved_only_account(account)

    denied_set: Set[str] = {
        str(k).strip() for k in (scope.get("denied_doc_keys") or []) if str(k).strip()
    }
    raw_allowed = scope.get("allowed_doc_keys")
    allowed_set: Optional[Set[str]] = (
        {str(k).strip() for k in raw_allowed if str(k).strip()}
        if raw_allowed is not None
        else None
    )

    try:
        triage = doc_scope_engine.discover_relevant_documents(
            base_proj,
            retrieval_query,
            username=username,
            role=role,
            persona=persona,
            branch=branch,
            source_id=source_id,
            approved_only=approved_only,
            top_k=min(max(eff_limit, 10), 30),
            preloaded_auth=preloaded_auth,
        )
    except Exception as exc:
        logger.debug("Hybrid lexical doc discovery skipped for '%s': %s", base_proj, exc)
        return [], []

    candidates = triage.get("candidates") or []
    if not candidates:
        return [], []

    ranked_docs: List[Tuple[float, Dict[str, Any], bool]] = []
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        dk = str(cand.get("doc_key") or "").strip()
        if not dk or dk in denied_set:
            continue
        if allowed_set is not None and dk not in allowed_set:
            continue
        ver = str(cand.get("version") or "").strip()
        if not ver:
            continue
        title = str(cand.get("title") or "").strip()
        title_stem = _HYBRID_EXT_STRIP_RE.sub("", title.lower()).strip()
        dk_low = dk.lower()
        unit_titles = " ".join(str(t) for t in (cand.get("matched_unit_titles") or []))
        blob = f"{dk_low} {title.lower()} {title_stem} {unit_titles.lower()}"
        rel_score = float(cand.get("relevance_score") or 0.0)

        exact_hit = False
        if len(dk_low) >= 5 and dk_low in q_low:
            exact_hit = True
        elif len(title_stem) >= 5 and title_stem in q_low:
            exact_hit = True
        elif any(ident in blob for ident in idents):
            exact_hit = True

        token_hit_ratio = 0.0
        if salient_tokens:
            blob_toks = set(re.split(r"[^a-z0-9]+", blob))
            token_hit_ratio = len(salient_tokens & blob_toks) / len(salient_tokens)

        if exact_hit or rel_score >= 0.6 or token_hit_ratio >= 0.6:
            priority = (2.0 if exact_hit else 0.0) + token_hit_ratio + min(1.0, rel_score)
            ranked_docs.append((priority, cand, exact_hit))

    ranked_docs.sort(key=lambda item: item[0], reverse=True)
    if not ranked_docs:
        return [], []

    per_doc_limit = min(int(max_chunks_per_doc or 4), 6)
    hybrid_mems: List[Dict[str, Any]] = []
    matched_doc_keys: List[str] = []

    eff_vis_low = str(visibility_filter or "").strip().lower()
    for _prio, cand, is_exact in ranked_docs[:5]:
        dk = str(cand.get("doc_key") or "").strip()
        ver = str(cand.get("version") or "").strip()
        c_src = str(cand.get("source_id") or source_id or "__default__").strip() or "__default__"
        c_scope = str(cand.get("scope") or "").strip().lower()
        if not include_shared_docs and (c_src == "__shared__" or c_scope == "project_shared"):
            continue
        if eff_vis_low == "client_visible":
            cand_vis = str(cand.get("visibility") or "").strip().lower()
            cand_appr = str(cand.get("approval_status") or "").strip().lower()
            if cand_vis and cand_vis != "client_visible":
                continue
            if cand_appr and cand_appr not in ("approved", "auto_approved"):
                continue
        c_br = str(cand.get("branch") or branch or "main").strip() or "main"
        doc_score = 0.97 if is_exact else 0.90
        if eff_min_score > 0 and doc_score < eff_min_score:
            continue
        try:
            doc_data = doc_versioning.get_document_content(
                project_id=base_proj,
                doc_key=dk,
                version=ver,
                branch=c_br,
                source_id=None if c_src == "__default__" else c_src,
                format="markdown",
                unit_offset=0,
                unit_limit=25,
                approved_only=approved_only,
            )
        except Exception as exc:
            logger.debug("Hybrid doc content load skipped for %s@%s: %s", dk, ver, exc)
            continue

        title = str(doc_data.get("title") or cand.get("title") or dk)
        filename = str(doc_data.get("filename") or f"{dk}.md")
        units = doc_data.get("units") or []

        matched_any_unit = False
        if isinstance(units, list) and units:
            scored_units: List[Tuple[int, Dict[str, Any]]] = []
            q_terms_low = list(idents) + list(salient_tokens)
            for u in units:
                if not isinstance(u, dict):
                    continue
                u_md = str(u.get("markdown_text") or u.get("content") or "").strip()
                if not u_md:
                    continue
                u_title = str(u.get("unit_title") or u.get("title") or "").strip()
                hay = f"{u_title} {u_md}".lower()
                hits = sum(1 for t in q_terms_low if t and t in hay)
                u_idx = int(u.get("unit_index") or 0)
                scored_units.append((hits * 10 - u_idx, u))
            scored_units.sort(key=lambda item: item[0], reverse=True)
            for _sc, u in scored_units[:per_doc_limit]:
                u_md = str(u.get("markdown_text") or u.get("content") or "").strip()
                u_title = str(u.get("unit_title") or u.get("title") or "").strip()
                u_idx = int(u.get("unit_index") or 0)
                hybrid_mems.append(
                    {
                        "id": f"hybrid::{dk}::{ver}::u{u_idx}",
                        "content": u_md[:4000],
                        "score": doc_score,
                        "primary_sector": "semantic",
                        "source_id": c_src,
                        "branch": c_br,
                        "metadata": {
                            "doc_key": dk,
                            "doc_version": ver,
                            "version": ver,
                            "filename": filename,
                            "title": title,
                            "unit_title": u_title,
                            "unit_index": u_idx,
                            "source_id": c_src,
                            "branch": c_br,
                            "matched_via": "hybrid_lexical",
                        },
                    }
                )
                matched_any_unit = True
        if not matched_any_unit:
            md = str(doc_data.get("markdown_content") or "").strip()
            if md:
                hybrid_mems.append(
                    {
                        "id": f"hybrid::{dk}::{ver}::full",
                        "content": md[:4000],
                        "score": doc_score,
                        "primary_sector": "semantic",
                        "source_id": c_src,
                        "branch": c_br,
                        "metadata": {
                            "doc_key": dk,
                            "doc_version": ver,
                            "version": ver,
                            "filename": filename,
                            "title": title,
                            "unit_title": str(
                                (cand.get("matched_unit_titles") or [""])[0]
                            ),
                            "source_id": c_src,
                            "branch": c_br,
                            "matched_via": "hybrid_lexical",
                        },
                    }
                )
                matched_any_unit = True
        if matched_any_unit:
            matched_doc_keys.append(dk)

    return hybrid_mems, matched_doc_keys


def _merge_hybrid_and_vector_memories(
    hybrid_mems: List[Dict[str, Any]],
    vector_mems: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Merge prioritized hybrid lexical hits ahead of vector hits with deduplication."""
    if not hybrid_mems:
        return list(vector_mems or [])
    merged: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    seen_doc_units: Set[Tuple[str, str]] = set()
    seen_texts: Set[str] = set()
    for src_list in (hybrid_mems, vector_mems or []):
        for item in src_list:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "")
            if mid and mid in seen_ids:
                continue
            meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            dk = str(meta.get("doc_key") or "").strip().lower()
            ut = str(meta.get("unit_title") or meta.get("unit_heading") or "").strip().lower()
            content_norm = re.sub(r"\s+", " ", str(item.get("content") or "")).strip()[:180].lower()
            if dk and ut and (dk, ut) in seen_doc_units:
                continue
            if content_norm and content_norm in seen_texts:
                continue
            if mid:
                seen_ids.add(mid)
            if dk and ut:
                seen_doc_units.add((dk, ut))
            if content_norm:
                seen_texts.add(content_norm)
            merged.append(item)
    return merged


async def _prepare_pm_search_context(
    req: PMSearchRequest,
    request: Optional[Request],
) -> Dict[str, Any]:
    """Enforce RBAC, M9 ACL, and retrieve hybrid lexical + vector memories/graph context."""
    mem_user_id, base_proj, eff_branch = _resolve_project_and_branch(
        req.project_id, req.user_id, req.branch
    )
    account = _authorize_pm(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=req.source_id,
    )
    auth_account = account if account is not None else auth.get_authenticated_account(request)
    eff_persona = (req.persona or (account or {}).get("primary_persona") or "pm").strip().lower()
    eff_visibility = (
        req.visibility_filter
        if req.visibility_filter is not None
        else ("client_visible" if _is_portal_only(account) else None)
    )
    actor_username = (account or {}).get("username") or req.author or "anonymous"

    conversation_history = _sanitize_conversation_history(req.conversation_history)
    rewrite_draft = _trim_optional_text(req.rewrite_draft, MAX_REWRITE_DRAFT_CHARS)
    rewrite_instruction = _trim_optional_text(
        req.rewrite_instruction, MAX_REWRITE_INSTRUCTION_CHARS
    )
    retrieval_query = _build_pm_retrieval_query(
        req.query,
        conversation_history,
        rewrite_draft,
        rewrite_instruction,
    )
    eff_max_limit = get_rag_max_limit()
    eff_default_limit = get_rag_default_limit()
    eff_limit = max(1, min(int(req.limit if req.limit is not None else eff_default_limit), eff_max_limit))
    eff_min_score: float = (
        float(req.min_score) if req.min_score is not None else get_rag_default_min_score()
    )
    eff_ctx_cap = get_rag_max_context_tokens_cap()
    eff_max_context_tokens = (
        max(2048, min(int(req.max_context_tokens), eff_ctx_cap))
        if req.max_context_tokens is not None
        else get_rag_max_context_tokens()
    )
    env_chunk_cap = get_rag_max_chunks_per_doc()
    eff_max_chunks_per_doc = (
        req.max_chunks_per_doc
        if req.max_chunks_per_doc is not None
        else (env_chunk_cap if env_chunk_cap > 0 else None)
    )

    try:
        logger.info(
            f"User '{actor_username}' triggered PM RAG search: "
            f"'{req.query}' on project '{mem_user_id or 'all'}' (limit={eff_limit}, min_score={eff_min_score})"
        )
        eff_requested_doc_keys = _merge_requested_doc_keys(req.doc_keys, req.doc_versions)
        scope, preloaded_auth, preloaded_cands = _resolve_pm_doc_scope_with_auth(
            base_proj,
            account=auth_account,
            branch=eff_branch,
            source_id=req.source_id,
            working_set_id=req.working_set_id,
            doc_keys=eff_requested_doc_keys,
            use_active_working_set=req.use_active_working_set,
        )
        graph_cands = (
            preloaded_cands if not _is_approved_only_account(auth_account) else None
        )

        pinned_cap = get_rag_pinned_max_chars()
        pinned_budget = (
            min(pinned_cap, int(eff_max_context_tokens * 1.4))
            if req.max_context_tokens is not None
            else pinned_cap
        )
        pinned_mems, pinned_docs_meta = _load_pinned_doc_memories(
            base_proj,
            doc_versions=req.doc_versions,
            allowed_doc_keys=scope["allowed_doc_keys"],
            denied_doc_keys=scope["denied_doc_keys"],
            branch=eff_branch,
            source_id=req.source_id,
            approved_only=_is_approved_only_account(auth_account),
            max_total_chars=pinned_budget,
        )

        hybrid_mems, matched_doc_keys = _load_hybrid_lexical_memories(
            base_proj,
            retrieval_query,
            account=auth_account,
            scope=scope,
            branch=eff_branch,
            source_id=req.source_id,
            eff_limit=eff_limit,
            max_chunks_per_doc=eff_max_chunks_per_doc,
            include_shared_docs=req.include_shared_docs,
            visibility_filter=eff_visibility,
            eff_min_score=eff_min_score,
            preloaded_auth=preloaded_auth,
        )

        inc_sources = _resolve_pm_include_sources(
            base_proj,
            source_id=req.source_id,
            include_shared_docs=req.include_shared_docs,
            mem_user_id=mem_user_id,
        )
        search_candidates: Dict[str, Any] = {
            "doc_keys": scope["allowed_doc_keys"],
            "denied_doc_keys": scope["denied_doc_keys"],
            "visibility_filter": eff_visibility,
            "persona": eff_persona,
        }
        if req.min_score is not None or eff_min_score > 0:
            search_candidates["min_score"] = eff_min_score
        if inc_sources is not None:
            search_candidates["include_sources"] = inc_sources
        search_extra_kwargs = _filter_supported_kwargs(mem.search, search_candidates)
        vector_mems = list(
            await mem.search(
                retrieval_query,
                user_id=mem_user_id,
                limit=eff_limit,
                source_id=req.source_id,
                include_shared_docs=req.include_shared_docs,
                relation_depth=req.relation_depth,
                relation_types=req.relation_types,
                **search_extra_kwargs,
            )
            or []
        )
        merged_mems = _merge_hybrid_and_vector_memories(hybrid_mems, vector_mems)
        mems = _prepend_pinned_memories(pinned_mems, merged_mems)
        if req.include_source_code:
            eff_graph_limit = _resolve_graph_limit(req.graph_limit)
            graph_extra_kwargs = _filter_supported_kwargs(
                lookup_project_graph_matches,
                (
                    {"include_sources": inc_sources}
                    if inc_sources is not None
                    else {}
                ),
            )
            graph_nodes = lookup_project_graph_matches(
                retrieval_query,
                mem_user_id,
                limit=eff_graph_limit,
                source_id=req.source_id,
                include_shared_docs=req.include_shared_docs,
                relation_depth=req.relation_depth,
                relation_types=req.relation_types,
                **graph_extra_kwargs,
            )
            graph_nodes = _filter_graph_nodes_by_doc_scope(
                list(graph_nodes or []),
                scope,
                project_id=base_proj,
                branch=eff_branch,
                source_id=req.source_id,
                preloaded_candidate_docs=graph_cands,
            )
        else:
            graph_nodes = []
        cross_source_relations = resolve_cross_source_relations_summary(
            mem_user_id,
            source_id=req.source_id,
            relation_depth=req.relation_depth,
            relation_types=req.relation_types,
            include_shared_docs=req.include_shared_docs,
        )
        source_documents = _build_source_document_citations(
            base_proj=base_proj,
            branch=eff_branch,
            req_source_id=req.source_id,
            include_shared_docs=req.include_shared_docs,
            account=auth_account,
            scope=scope,
            mems=mems,
            pinned_docs_meta=pinned_docs_meta,
            preloaded_auth=preloaded_auth,
        )
        preview_stats: Dict[str, Any] = {}
        _compact_rag_memory_lines(
            mems,
            include_tags=True,
            max_context_tokens=eff_max_context_tokens,
            max_chunks_per_doc=eff_max_chunks_per_doc,
            query=retrieval_query,
            stats_out=preview_stats,
        )
        eff_budget_tokens = int(preview_stats.get("budget_tokens") or eff_max_context_tokens)
        retrieval_meta: Dict[str, Any] = {
            "limit": eff_limit,
            "min_score": eff_min_score if eff_min_score > 0 else req.min_score,
            "max_context_tokens": eff_budget_tokens,
            "budget_tokens": eff_budget_tokens,
            "max_chunks_per_doc": eff_max_chunks_per_doc,
            "matched_docs": matched_doc_keys,
            "hybrid_hits": len(hybrid_mems),
            "vector_hits": len(vector_mems),
            "total_memories": len(mems),
            "packed_memories": int(preview_stats.get("included_count") or 0),
            "dropped_memories": int(preview_stats.get("dropped_count") or 0),
            "estimated_context_tokens": int(preview_stats.get("estimated_tokens") or 0),
        }
        return {
            "base_proj": base_proj,
            "eff_branch": eff_branch,
            "eff_persona": eff_persona,
            "eff_visibility": eff_visibility,
            "actor_username": actor_username,
            "auth_account": auth_account,
            "scope": scope,
            "pinned_docs_meta": pinned_docs_meta,
            "source_documents": source_documents,
            "mems": mems,
            "graph_nodes": graph_nodes,
            "cross_source_relations": cross_source_relations,
            "silent_rag": _is_silent_rag_enabled(),
            "conversation_history": conversation_history,
            "rewrite_draft": rewrite_draft,
            "rewrite_instruction": rewrite_instruction,
            "retrieval_query": retrieval_query,
            "retrieval_meta": retrieval_meta,
        }
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except doc_governance.ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_secret(e))


def _resolve_pm_save_doc_target(
    req: PMDocRequest,
    eff_key: str,
    tpl_row: Optional[Dict[str, Any]],
) -> Tuple[str, str]:
    """Validate/build `(doc_key, title)` when persisting a generated PM document."""
    if req.doc_key and req.doc_key.strip():
        eff_doc_key = validate_doc_key(req.doc_key.strip())
    else:
        slug_base = re.sub(
            r"[^a-z0-9_-]+", "-", (req.title or eff_key).strip().lower()
        ).strip("-_")
        if not slug_base or not slug_base[0].isalnum():
            slug_base = eff_key
        eff_doc_key = validate_doc_key(f"{slug_base[:64]}-{uuid.uuid4().hex[:6]}")

    eff_title = (
        (req.title or "").strip()
        or (str(tpl_row.get("title") or "").strip() if tpl_row else "")
        or _EXTENDED_DOC_TITLES.get(eff_key, eff_key.replace("_", " ").title())
    )
    return eff_doc_key, eff_title


async def _prepare_pm_doc_context(
    req: PMDocRequest,
    request: Optional[Request],
) -> Dict[str, Any]:
    """Enforce RBAC, M9 ACL, and retrieve template/memories/graph context before doc generation."""
    mem_user_id, base_proj, eff_branch = _resolve_project_and_branch(
        req.project_id, req.user_id, req.branch
    )
    if req.save_as_doc:
        account = _authorize_pm(
            request,
            min_role="collaborator",
            capability="doc:write",
            project_id=base_proj or "default",
            source_id=req.source_id,
        )
        _check_read_only()
    else:
        account = _authorize_pm(
            request,
            min_role="reader",
            project_id=base_proj,
            source_id=req.source_id,
        )
    auth_account = account if account is not None else auth.get_authenticated_account(request)

    eff_key = (req.template_key or req.doc_type or "status_report").strip().lower() or "status_report"
    eff_persona = (req.persona or (account or {}).get("primary_persona") or "pm").strip().lower()
    eff_visibility = (
        req.visibility_filter
        if req.visibility_filter is not None
        else ("client_visible" if _is_portal_only(account) else None)
    )
    actor_username = (account or {}).get("username") or req.author or "system"
    actor_role = (account or {}).get("role") or "system"
    auth_method = (account or {}).get("auth_method") or ("internal" if account is None else "bearer")

    try:
        logger.info(
            f"User '{actor_username}' triggered PM document generation "
            f"(Type: {eff_key}) for prompt: '{req.prompt}' on project '{mem_user_id or 'all'}'"
        )
        eff_requested_doc_keys = _merge_requested_doc_keys(req.doc_keys, req.doc_versions)
        scope, preloaded_auth, preloaded_cands = _resolve_pm_doc_scope_with_auth(
            base_proj,
            account=auth_account,
            branch=eff_branch,
            source_id=req.source_id,
            working_set_id=req.working_set_id,
            doc_keys=eff_requested_doc_keys,
            use_active_working_set=req.use_active_working_set,
        )
        graph_cands = (
            preloaded_cands if not _is_approved_only_account(auth_account) else None
        )

        pinned_mems, pinned_docs_meta = _load_pinned_doc_memories(
            base_proj,
            doc_versions=req.doc_versions,
            allowed_doc_keys=scope["allowed_doc_keys"],
            denied_doc_keys=scope["denied_doc_keys"],
            branch=eff_branch,
            source_id=req.source_id,
            approved_only=_is_approved_only_account(auth_account),
        )

        req_tpl_id = (req.template_id or "").strip() or None
        req_tpl_key = (req.template_key or "").strip().lower() or None
        tpl_row: Optional[Dict[str, Any]] = None
        from ...graphify_engine import template_hub

        if req_tpl_id:
            try:
                template_hub.get_hub_template(
                    req_tpl_id,
                    project_id=base_proj or "__global__",
                )
            except template_hub.TemplateNotFoundError:
                raise HTTPException(
                    status_code=404,
                    detail={
                        "error": "template_not_found",
                        "message": "Requested template was not found in this project.",
                    },
                )
            tpl_row = template_hub.resolve_effective_template(
                base_proj,
                template_id=req_tpl_id,
                template_key=req_tpl_key,
                target_persona=eff_persona,
                doc_role=req.doc_role,
            )
            if tpl_row is None:
                raise HTTPException(
                    status_code=404,
                    detail={
                        "error": "template_not_found",
                        "message": "Requested template was not found in this project.",
                    },
                )
        else:
            try:
                if req_tpl_key:
                    tpl_row = template_hub.resolve_effective_template(
                        base_proj,
                        template_id=None,
                        template_key=req_tpl_key,
                        target_persona=eff_persona,
                        doc_role=req.doc_role,
                    )
                else:
                    inferred_role = (
                        (req.doc_role or "").strip().lower()
                        or _DOC_ROLE_BY_TEMPLATE.get(eff_key)
                    )
                    cand_default = template_hub.resolve_effective_template(
                        base_proj,
                        template_id=None,
                        template_key=None,
                        target_persona=eff_persona,
                        doc_role=inferred_role,
                    )
                    if (
                        cand_default
                        and base_proj
                        and str(cand_default.get("project_id") or "") == base_proj
                    ):
                        tpl_row = cand_default
                    else:
                        tpl_row = template_hub.resolve_effective_template(
                            base_proj,
                            template_id=None,
                            template_key=eff_key,
                            target_persona=eff_persona,
                            doc_role=req.doc_role,
                        )
            except Exception:
                tpl_row = None
        if tpl_row is None and not req_tpl_id:
            tpl_row = _load_document_template(eff_key, project_id=base_proj)
        template_schema = _parse_template_schema_dict((tpl_row or {}).get("schema_json"))
        template_applied = _format_template_applied(tpl_row)
        effective_doc_role = (
            (req.doc_role or "").strip().lower()
            or str((tpl_row or {}).get("doc_role") or "").strip().lower()
            or _DOC_ROLE_BY_TEMPLATE.get(eff_key, "spec")
        )
        save_target: Optional[Tuple[str, str]] = (
            _resolve_pm_save_doc_target(req, eff_key, tpl_row)
            if req.save_as_doc
            else None
        )

        inc_sources = _resolve_pm_include_sources(
            base_proj,
            source_id=req.source_id,
            include_shared_docs=req.include_shared_docs,
            mem_user_id=mem_user_id,
        )
        search_extra_kwargs = _filter_supported_kwargs(
            mem.search,
            {
                "doc_keys": scope["allowed_doc_keys"],
                "denied_doc_keys": scope["denied_doc_keys"],
                "visibility_filter": eff_visibility,
                "persona": eff_persona,
                **(
                    {"include_sources": inc_sources}
                    if inc_sources is not None
                    else {}
                ),
            },
        )
        mems = await mem.search(
            req.prompt,
            user_id=mem_user_id,
            limit=20,
            source_id=req.source_id,
            include_shared_docs=req.include_shared_docs,
            relation_depth=req.relation_depth,
            relation_types=req.relation_types,
            **search_extra_kwargs,
        )
        mems = _prepend_pinned_memories(pinned_mems, list(mems or []))
        if req.include_source_code:
            eff_graph_limit = _resolve_graph_limit(req.graph_limit, default=20)
            graph_extra_kwargs = _filter_supported_kwargs(
                lookup_project_graph_matches,
                (
                    {"include_sources": inc_sources}
                    if inc_sources is not None
                    else {}
                ),
            )
            graph_nodes = lookup_project_graph_matches(
                req.prompt,
                mem_user_id,
                limit=eff_graph_limit,
                source_id=req.source_id,
                include_shared_docs=req.include_shared_docs,
                relation_depth=req.relation_depth,
                relation_types=req.relation_types,
                **graph_extra_kwargs,
            )
            graph_nodes = _filter_graph_nodes_by_doc_scope(
                list(graph_nodes or []),
                scope,
                project_id=base_proj,
                branch=eff_branch,
                source_id=req.source_id,
                preloaded_candidate_docs=graph_cands,
            )
        else:
            graph_nodes = []
        cross_source_relations = resolve_cross_source_relations_summary(
            mem_user_id,
            source_id=req.source_id,
            relation_depth=req.relation_depth,
            relation_types=req.relation_types,
            include_shared_docs=req.include_shared_docs,
        )
        source_documents = _build_source_document_citations(
            base_proj=base_proj,
            branch=eff_branch,
            req_source_id=req.source_id,
            include_shared_docs=req.include_shared_docs,
            account=auth_account,
            scope=scope,
            mems=mems,
            pinned_docs_meta=pinned_docs_meta,
            preloaded_auth=preloaded_auth,
        )
        return {
            "base_proj": base_proj,
            "eff_branch": eff_branch,
            "eff_key": eff_key,
            "eff_persona": eff_persona,
            "eff_visibility": eff_visibility,
            "actor_username": actor_username,
            "actor_role": actor_role,
            "auth_method": auth_method,
            "auth_account": auth_account,
            "scope": scope,
            "pinned_docs_meta": pinned_docs_meta,
            "source_documents": source_documents,
            "tpl_row": tpl_row,
            "template_schema": template_schema,
            "template_applied": template_applied,
            "effective_doc_role": effective_doc_role,
            "save_target": save_target,
            "mems": mems,
            "graph_nodes": graph_nodes,
            "cross_source_relations": cross_source_relations,
            "silent_rag": _is_silent_rag_enabled(),
        }
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except doc_governance.ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_secret(e))


async def _save_generated_pm_doc(
    req: PMDocRequest,
    ctx: Dict[str, Any],
    generated_document: str,
    *,
    initial_status: Optional[str] = None,
    change_summary_override: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Persist generated PM document into Document Hub when `save_as_doc` is enabled."""
    if not req.save_as_doc:
        return None
    save_proj = ctx["base_proj"] or "default"
    eff_doc_key, eff_title = ctx["save_target"] or _resolve_pm_save_doc_target(
        req, ctx["eff_key"], ctx["tpl_row"]
    )
    return await doc_versioning.ingest_document_versioned(
        filename=f"{eff_doc_key}.md",
        markdown_content=generated_document,
        project_id=save_proj,
        branch=ctx["eff_branch"],
        author=ctx["actor_username"],
        doc_key=eff_doc_key,
        source_id=req.source_id,
        scope=req.scope,
        doc_role=ctx["effective_doc_role"],
        initial_status=initial_status,
        created_by_username=ctx["actor_username"],
        change_summary=change_summary_override or req.change_summary or f"Generated via PM Copilot ({ctx['eff_key']})",
        title=eff_title,
        folder_path=req.folder_path,
        language=req.language,
        auth_method=ctx["auth_method"],
        actor_role=ctx["actor_role"],
        actor_persona=ctx["eff_persona"],
    )


@router.post("/search")
async def pm_search(req: PMSearchRequest, request: Request = None):
    ctx = await _prepare_pm_search_context(req, request)
    base_proj = ctx["base_proj"]
    eff_persona = ctx["eff_persona"]
    eff_visibility = ctx["eff_visibility"]
    actor_username = ctx["actor_username"]
    scope = _redact_active_scope(ctx["scope"], ctx.get("auth_account"))
    pinned_docs_meta = ctx["pinned_docs_meta"]
    source_documents = ctx["source_documents"]
    mems = ctx["mems"]
    graph_nodes = ctx["graph_nodes"]
    cross_source_relations = ctx["cross_source_relations"]
    silent_rag = ctx["silent_rag"]
    conversation_history = ctx["conversation_history"]
    rewrite_draft = ctx["rewrite_draft"]
    rewrite_instruction = ctx["rewrite_instruction"]
    retrieval_meta = dict(ctx.get("retrieval_meta") or {})
    effective_query = (req.query or "").strip() or (rewrite_instruction or "")

    try:
        if not mems and not graph_nodes and not rewrite_draft and not conversation_history:
            applied_rules = await _retrieve_applied_learned_rules(
                project_id=base_proj,
                query=effective_query,
                source_id=req.source_id,
                doc_key=None,
                persona=eff_persona,
                visibility_filter=eff_visibility,
                source_surface="pm_search",
                actor_username=actor_username,
            )
            return {
                "results": "No relevant memories or graph symbols found to answer the question.",
                "source_memories": [],
                "source_documents": source_documents,
                "graph_matches": [],
                "pinned_documents": pinned_docs_meta,
                "cross_source_relations": cross_source_relations,
                "applied_learned_rules": applied_rules,
                "active_scope": scope,
                "retrieval_meta": retrieval_meta,
                "provider_used": "none",
                "model_used": "none",
                "provider_label": "No Matches",
                "fallback_reason": None,
                "silent_rag": silent_rag,
            }

        rag_kwargs = _filter_supported_kwargs(
            run_rag_chat,
            {
                "source_id": req.source_id,
                "include_shared_docs": req.include_shared_docs,
                "relation_depth": req.relation_depth,
                "relation_types": req.relation_types,
                "cross_source_relations": cross_source_relations,
                "project_id": base_proj,
                "persona": eff_persona,
                "visibility_filter": eff_visibility,
                "conversation_history": conversation_history,
                "rewrite_draft": rewrite_draft,
                "rewrite_instruction": rewrite_instruction,
                "max_context_tokens": retrieval_meta.get("max_context_tokens"),
                "max_chunks_per_doc": retrieval_meta.get("max_chunks_per_doc"),
            },
        )
        rag_res = await run_rag_chat(
            req.query,
            mems,
            graph_nodes,
            **rag_kwargs,
        )
        p_stats = rag_res.get("packing_stats")
        if isinstance(p_stats, dict) and p_stats:
            retrieval_meta["packed_memories"] = int(p_stats.get("included_count", retrieval_meta.get("packed_memories", 0)))
            retrieval_meta["dropped_memories"] = int(p_stats.get("dropped_count", retrieval_meta.get("dropped_memories", 0)))
            retrieval_meta["estimated_context_tokens"] = int(
                p_stats.get("estimated_tokens", retrieval_meta.get("estimated_context_tokens", 0))
            )
            if p_stats.get("budget_tokens"):
                bt = int(p_stats["budget_tokens"])
                retrieval_meta["budget_tokens"] = bt
                retrieval_meta["max_context_tokens"] = bt
        applied_rules = rag_res.get("applied_learned_rules")
        if applied_rules is None:
            applied_rules = await _retrieve_applied_learned_rules(
                project_id=base_proj,
                query=effective_query,
                source_id=req.source_id,
                doc_key=None,
                persona=eff_persona,
                visibility_filter=eff_visibility,
                source_surface="pm_search",
                actor_username=actor_username,
            )
        return {
            "results": rag_res["answer"],
            "source_memories": [] if silent_rag else mems,
            "source_documents": source_documents,
            "graph_matches": graph_nodes,
            "pinned_documents": pinned_docs_meta,
            "cross_source_relations": cross_source_relations,
            "applied_learned_rules": applied_rules,
            "active_scope": scope,
            "retrieval_meta": retrieval_meta,
            "provider_used": rag_res["provider_used"],
            "model_used": rag_res["model_used"],
            "provider_label": rag_res["provider_label"],
            "fallback_reason": rag_res["fallback_reason"],
            "silent_rag": silent_rag,
        }
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except doc_governance.ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_secret(e))


@router.post("/search/stream")
async def pm_search_stream(req: PMSearchRequest, request: Request = None):
    """Stream PM RAG Q&A response over SSE (`meta` -> `delta` -> `done` / `error`) with disconnect cancellation."""
    ctx = await _prepare_pm_search_context(req, request)
    base_proj = ctx["base_proj"]
    eff_persona = ctx["eff_persona"]
    eff_visibility = ctx["eff_visibility"]
    actor_username = ctx["actor_username"]
    scope = _redact_active_scope(ctx["scope"], ctx.get("auth_account"))
    pinned_docs_meta = ctx["pinned_docs_meta"]
    source_documents = ctx["source_documents"]
    mems = ctx["mems"]
    graph_nodes = ctx["graph_nodes"]
    cross_source_relations = ctx["cross_source_relations"]
    silent_rag = ctx["silent_rag"]
    conversation_history = ctx["conversation_history"]
    rewrite_draft = ctx["rewrite_draft"]
    rewrite_instruction = ctx["rewrite_instruction"]
    retrieval_meta = dict(ctx.get("retrieval_meta") or {})
    effective_query = (req.query or "").strip() or (rewrite_instruction or "")

    async def _event_generator() -> AsyncIterator[str]:
        t0 = time.perf_counter()
        try:
            yield _format_sse_event(
                "meta",
                {
                    "silent_rag": silent_rag,
                    "graph_matches": graph_nodes,
                    "pinned_documents": pinned_docs_meta,
                    "cross_source_relations": cross_source_relations,
                    "active_scope": scope,
                    "retrieval_meta": retrieval_meta,
                    "source_memories": [] if silent_rag else mems,
                    "source_documents": source_documents,
                },
            )
            if request is not None and await request.is_disconnected():
                return

            if not mems and not graph_nodes and not rewrite_draft and not conversation_history:
                applied_rules = await _retrieve_applied_learned_rules(
                    project_id=base_proj,
                    query=effective_query,
                    source_id=req.source_id,
                    doc_key=None,
                    persona=eff_persona,
                    visibility_filter=eff_visibility,
                    source_surface="pm_search",
                    actor_username=actor_username,
                )
                yield _format_sse_event(
                    "done",
                    {
                        "results": "No relevant memories or graph symbols found to answer the question.",
                        "provider_used": "none",
                        "model_used": "none",
                        "provider_label": "No Matches",
                        "fallback_reason": None,
                        "applied_learned_rules": applied_rules,
                        "source_documents": source_documents,
                        "retrieval_meta": retrieval_meta,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        "silent_rag": silent_rag,
                    },
                )
                return

            stream_kwargs = _filter_supported_kwargs(
                run_rag_chat_stream,
                {
                    "source_id": req.source_id,
                    "include_shared_docs": req.include_shared_docs,
                    "relation_depth": req.relation_depth,
                    "relation_types": req.relation_types,
                    "cross_source_relations": cross_source_relations,
                    "project_id": base_proj,
                    "persona": eff_persona,
                    "visibility_filter": eff_visibility,
                    "conversation_history": conversation_history,
                    "rewrite_draft": rewrite_draft,
                    "rewrite_instruction": rewrite_instruction,
                    "max_context_tokens": retrieval_meta.get("max_context_tokens"),
                    "max_chunks_per_doc": retrieval_meta.get("max_chunks_per_doc"),
                },
            )
            stream = run_rag_chat_stream(
                req.query,
                mems,
                graph_nodes,
                **stream_kwargs,
            )
            try:
                async for ev in stream:
                    if request is not None and await request.is_disconnected():
                        break
                    ev_type = str(ev.get("event") or "")
                    if ev_type == "delta":
                        text_chunk = str(ev.get("text") or "")
                        if text_chunk:
                            yield _format_sse_event("delta", {"text": text_chunk})
                    elif ev_type == "done":
                        p_stats = ev.get("packing_stats")
                        if isinstance(p_stats, dict) and p_stats:
                            retrieval_meta["packed_memories"] = int(
                                p_stats.get("included_count", retrieval_meta.get("packed_memories", 0))
                            )
                            retrieval_meta["dropped_memories"] = int(
                                p_stats.get("dropped_count", retrieval_meta.get("dropped_memories", 0))
                            )
                            retrieval_meta["estimated_context_tokens"] = int(
                                p_stats.get("estimated_tokens", retrieval_meta.get("estimated_context_tokens", 0))
                            )
                            if p_stats.get("budget_tokens"):
                                bt = int(p_stats["budget_tokens"])
                                retrieval_meta["budget_tokens"] = bt
                                retrieval_meta["max_context_tokens"] = bt
                        applied_rules = ev.get("applied_learned_rules")
                        if applied_rules is None:
                            applied_rules = await _retrieve_applied_learned_rules(
                                project_id=base_proj,
                                query=effective_query,
                                source_id=req.source_id,
                                doc_key=None,
                                persona=eff_persona,
                                visibility_filter=eff_visibility,
                                source_surface="pm_search",
                                actor_username=actor_username,
                            )
                        yield _format_sse_event(
                            "done",
                            {
                                "results": str(ev.get("answer") or ""),
                                "provider_used": ev.get("provider_used"),
                                "model_used": ev.get("model_used"),
                                "provider_label": ev.get("provider_label"),
                                "fallback_reason": ev.get("fallback_reason"),
                                "applied_learned_rules": applied_rules,
                                "source_documents": source_documents,
                                "retrieval_meta": retrieval_meta,
                                "continuations_used": int(ev.get("continuations_used") or 0),
                                "truncated": bool(ev.get("truncated", False)),
                                "done_reason": str(ev.get("done_reason") or ""),
                                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                                "silent_rag": silent_rag,
                            },
                        )
            finally:
                aclose_fn = getattr(stream, "aclose", None)
                if callable(aclose_fn):
                    await aclose_fn()
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except Exception as exc:
            err_msg = sanitize_secret(exc)
            yield _format_sse_event("error", {"detail": err_msg, "error": err_msg})

    return StreamingResponse(_event_generator(), media_type="text/event-stream", headers=_SSE_HEADERS)


def _can_access_spec_job(job: Dict[str, Any], account: Optional[Dict[str, Any]]) -> bool:
    """Enforce owner/admin isolation for background `specj_*` jobs."""
    if not account:
        return not auth._is_rest_auth_required()
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return True
    caller = str(account.get("username") or "").strip()
    created_by = str(job.get("created_by") or "").strip()
    return bool(caller and created_by and caller == created_by)


def _collect_spec_job_acl_metadata(
    *,
    pinned_docs_meta: Optional[Sequence[Dict[str, Any]]],
    source_documents: Optional[Sequence[Dict[str, Any]]],
    req_doc_keys: Optional[Sequence[str]],
    default_source_id: Optional[str],
    default_branch: str,
) -> Tuple[List[str], Dict[str, Tuple[Optional[str], str]]]:
    """Collect unique ACL doc keys and per-doc `(source_id, branch)` hints for a `specj_*` job."""
    eff_default_src = (
        str(default_source_id).strip() or None if default_source_id is not None else None
    )
    eff_default_br = (default_branch or "main").strip() or "main"
    acl_doc_keys: List[str] = []
    seen: Set[str] = set()
    acl_doc_sources: Dict[str, Tuple[Optional[str], str]] = {}

    def _add(
        raw_dk: Any,
        raw_sid: Any = None,
        raw_br: Any = None,
        *,
        override_meta: bool = False,
    ) -> None:
        dk = str(raw_dk or "").strip()
        if not dk:
            return
        sid = (str(raw_sid).strip() or None) if raw_sid is not None else eff_default_src
        if sid is None:
            sid = eff_default_src
        br = (str(raw_br).strip() or eff_default_br) if raw_br is not None else eff_default_br
        if dk not in seen:
            seen.add(dk)
            acl_doc_keys.append(dk)
            acl_doc_sources[dk] = (sid, br)
        elif override_meta:
            acl_doc_sources[dk] = (sid, br)

    for p_meta in (pinned_docs_meta or []):
        if isinstance(p_meta, dict):
            _add(
                p_meta.get("doc_key"),
                p_meta.get("source_id"),
                p_meta.get("branch"),
                override_meta=True,
            )
    for s_doc in (source_documents or []):
        if isinstance(s_doc, dict):
            _add(
                s_doc.get("doc_key"),
                s_doc.get("source_id"),
                s_doc.get("branch"),
            )
    for raw_dk in (req_doc_keys or []):
        _add(raw_dk, eff_default_src, eff_default_br)

    return acl_doc_keys, acl_doc_sources


def _is_spec_job_acl_allowed(
    project_id: str,
    acl_doc_keys: Optional[Sequence[str]],
    account: Optional[Dict[str, Any]],
    *,
    branch: str = "main",
    source_id: Optional[str] = None,
    acl_doc_sources: Optional[Dict[str, Tuple[Optional[str], str]]] = None,
) -> bool:
    """Re-verify M9 document ACL outside `_SPEC_JOBS_LOCK` for non-admin callers."""
    if account is not None and str(account.get("role") or "").strip().lower() == "admin":
        return True
    if not acl_doc_keys:
        return True
    from . import sources

    approved_only = _is_approved_only_account(account)
    src_map = acl_doc_sources or {}
    default_br = (branch or "main").strip() or "main"
    for raw_dk in acl_doc_keys:
        dk = str(raw_dk or "").strip()
        if not dk:
            continue
        doc_sid, doc_br = src_map.get(dk, (source_id, default_br))
        try:
            sources._enforce_doc_access(
                project_id,
                dk,
                account=account,
                branch=(doc_br or default_br),
                source_id=doc_sid,
                approved_only=approved_only,
            )
        except HTTPException as exc:
            if exc.status_code == 403:
                return False
            raise
    return True


def _resolve_spec_job_project_id(project_id: Optional[str]) -> str:
    _, base_proj, _ = _resolve_project_and_branch(project_id, None, "main")
    if not base_proj:
        raise HTTPException(status_code=400, detail="project_id is required")
    return base_proj


async def _finalize_pm_doc_payload(
    req: PMDocRequest,
    ctx: Dict[str, Any],
    doc_res: Dict[str, Any],
    *,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    base_proj = ctx["base_proj"]
    eff_key = ctx["eff_key"]
    eff_persona = ctx["eff_persona"]
    eff_visibility = ctx["eff_visibility"]
    actor_username = ctx["actor_username"]
    scope = _redact_active_scope(ctx["scope"], ctx.get("auth_account"))
    pinned_docs_meta = ctx["pinned_docs_meta"]
    source_documents = ctx["source_documents"]
    tpl_row = ctx["tpl_row"]
    template_schema = ctx.get("template_schema")
    template_applied = ctx.get("template_applied")
    effective_doc_role = ctx["effective_doc_role"]
    mems = ctx["mems"]
    graph_nodes = ctx["graph_nodes"]
    cross_source_relations = ctx["cross_source_relations"]
    silent_rag = ctx["silent_rag"]

    applied_rules = doc_res.get("applied_learned_rules")
    if applied_rules is None:
        applied_rules = await _retrieve_applied_learned_rules(
            project_id=base_proj,
            query=req.prompt,
            source_id=req.source_id,
            doc_key=req.doc_key,
            persona=eff_persona,
            visibility_filter=eff_visibility,
            source_surface="copilot",
            actor_username=actor_username,
        )

    has_rendered_template = _has_local_rag_template(tpl_row, template_schema)
    generated_document = doc_res["document"]
    if (
        doc_res.get("provider_used") == "local_rag"
        and eff_key not in _CORE_LOCAL_RAG_DOC_TYPES
        and not has_rendered_template
    ):
        generated_document = _render_extended_local_pm_doc(
            req.prompt,
            eff_key,
            tpl_row,
            list(mems or []),
            list(graph_nodes or []),
            list(cross_source_relations or []),
            list(applied_rules or []),
        )

    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError("Document generation cancelled")

    saved_doc = await _save_generated_pm_doc(req, ctx, generated_document)

    return {
        "document": generated_document,
        "doc_type": eff_key,
        "template_key": eff_key,
        "doc_role": effective_doc_role,
        "template_loaded": tpl_row is not None,
        "template_applied": template_applied,
        "source_memories": [] if silent_rag else mems,
        "source_documents": source_documents,
        "graph_matches": graph_nodes,
        "pinned_documents": pinned_docs_meta,
        "cross_source_relations": cross_source_relations,
        "applied_learned_rules": applied_rules,
        "active_scope": scope,
        "saved_doc": saved_doc,
        "provider_used": doc_res["provider_used"],
        "model_used": doc_res["model_used"],
        "provider_label": doc_res["provider_label"],
        "fallback_reason": doc_res["fallback_reason"],
        "continuations_used": int(doc_res.get("continuations_used") or 0),
        "truncated": bool(doc_res.get("truncated", False)),
        "done_reason": str(doc_res.get("done_reason") or ""),
        "silent_rag": silent_rag,
    }


@router.post("/generate-doc")
async def pm_generate_doc(
    req: PMDocRequest,
    request: Request = None,
    background: bool = Query(default=False),
):
    eff_background = bool(req.background or background)
    if eff_background:
        _, pre_proj, _ = _resolve_project_and_branch(req.project_id, req.user_id, req.branch)
        _authorize_pm(
            request,
            min_role="collaborator" if req.save_as_doc else "reader",
            capability="copilot:ask",
            project_id=(pre_proj or "default") if req.save_as_doc else pre_proj,
            source_id=req.source_id,
        )

    ctx = await _prepare_pm_doc_context(req, request)
    base_proj = ctx["base_proj"]
    eff_key = ctx["eff_key"]
    eff_persona = ctx["eff_persona"]
    eff_visibility = ctx["eff_visibility"]
    tpl_row = ctx["tpl_row"]
    template_schema = ctx.get("template_schema")
    mems = ctx["mems"]
    graph_nodes = ctx["graph_nodes"]
    cross_source_relations = ctx["cross_source_relations"]

    if eff_background:
        job_proj = base_proj or "default"
        acl_doc_keys, acl_doc_sources = _collect_spec_job_acl_metadata(
            pinned_docs_meta=ctx.get("pinned_docs_meta"),
            source_documents=ctx.get("source_documents"),
            req_doc_keys=req.doc_keys,
            default_source_id=req.source_id,
            default_branch=ctx["eff_branch"],
        )
        job = _create_spec_job(
            project_id=job_proj,
            branch=ctx["eff_branch"],
            source_id=req.source_id,
            doc_type=eff_key,
            template_key=eff_key,
            save_as_doc=req.save_as_doc,
            created_by=ctx["actor_username"],
            acl_doc_keys=acl_doc_keys,
            acl_doc_sources=acl_doc_sources,
        )
        job_id = job["job_id"]
        cancel_event: threading.Event = job["cancel_event"]

        async def _run_spec_job() -> None:
            try:
                if cancel_event.is_set():
                    _update_spec_job(
                        job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user.",
                    )
                    return
                _update_spec_job(
                    job_id,
                    status="running",
                    progress=15,
                    phase="generating",
                    message=f"Generating {eff_key} document...",
                )
                doc_kwargs = _filter_supported_kwargs(
                    run_pm_doc_generation,
                    {
                        "source_id": req.source_id,
                        "include_shared_docs": req.include_shared_docs,
                        "relation_depth": req.relation_depth,
                        "relation_types": req.relation_types,
                        "cross_source_relations": cross_source_relations,
                        "project_id": base_proj,
                        "persona": eff_persona,
                        "visibility_filter": eff_visibility,
                        "template_markdown": (tpl_row or {}).get("markdown_template"),
                        "template_schema": template_schema,
                        "continue_from_text": req.continue_from_text,
                        "cancel_event": cancel_event,
                    },
                )
                doc_res = await run_pm_doc_generation(
                    req.prompt,
                    eff_key,
                    mems,
                    graph_nodes,
                    **doc_kwargs,
                )
                if cancel_event.is_set():
                    _update_spec_job(
                        job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user.",
                    )
                    return
                if req.save_as_doc:
                    _update_spec_job(
                        job_id,
                        progress=85,
                        phase="saving",
                        message="Saving generated document...",
                    )
                result_payload = await _finalize_pm_doc_payload(
                    req,
                    ctx,
                    doc_res,
                    cancel_event=cancel_event,
                )
                if cancel_event.is_set():
                    _update_spec_job(
                        job_id,
                        status="cancelled",
                        phase="cancelled",
                        message="Cancelled by user.",
                    )
                    return
                _update_spec_job(
                    job_id,
                    status="completed",
                    progress=100,
                    phase="done",
                    message="Document generation completed.",
                    result=result_payload,
                )
            except asyncio.CancelledError:
                _update_spec_job(
                    job_id,
                    status="cancelled",
                    phase="cancelled",
                    message="Cancelled by user.",
                )
                cur_task = asyncio.current_task()
                if cur_task is not None and cur_task.cancelling():
                    raise
            except (
                doc_governance.GovernancePermissionError,
                doc_governance.NotFoundError,
                doc_governance.ValidationError,
                doc_versioning.ConflictError,
                ValueError,
            ) as exc:
                _update_spec_job(
                    job_id,
                    status="failed",
                    phase="failed",
                    message="Document generation failed.",
                    error=sanitize_secret(exc)[:300],
                )
            except HTTPException as exc:
                _update_spec_job(
                    job_id,
                    status="failed",
                    phase="failed",
                    message="Document generation failed.",
                    error=sanitize_secret(str(exc.detail))[:300],
                )
            except Exception as exc:
                logger.exception("Background PM generate-doc job '%s' failed", job_id)
                _update_spec_job(
                    job_id,
                    status="failed",
                    phase="failed",
                    message="Document generation failed.",
                    error=sanitize_secret(exc)[:400],
                )

        task = asyncio.create_task(_run_spec_job())
        _SPEC_JOB_TASKS.add(task)
        task.add_done_callback(_SPEC_JOB_TASKS.discard)

        return JSONResponse(
            status_code=202,
            content={
                "job_id": job_id,
                "project_id": job_proj,
                "doc_type": eff_key,
                "template_key": eff_key,
                "status": "queued",
                "progress": 0,
                "phase": "queued",
                "message": "Document generation queued in background.",
            },
        )

    try:
        doc_kwargs = _filter_supported_kwargs(
            run_pm_doc_generation,
            {
                "source_id": req.source_id,
                "include_shared_docs": req.include_shared_docs,
                "relation_depth": req.relation_depth,
                "relation_types": req.relation_types,
                "cross_source_relations": cross_source_relations,
                "project_id": base_proj,
                "persona": eff_persona,
                "visibility_filter": eff_visibility,
                "template_markdown": (tpl_row or {}).get("markdown_template"),
                "template_schema": template_schema,
                "continue_from_text": req.continue_from_text,
            },
        )
        doc_res = await run_pm_doc_generation(
            req.prompt,
            eff_key,
            mems,
            graph_nodes,
            **doc_kwargs,
        )
        return await _finalize_pm_doc_payload(req, ctx, doc_res)
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except doc_governance.ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except doc_versioning.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_secret(e))


@router.get("/generate-doc/jobs")
async def list_pm_generate_doc_jobs(
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """List active and recent background document generation jobs scoped to `project_id`."""
    base_proj = _resolve_spec_job_project_id(project_id)
    account = _authorize_pm(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=base_proj,
    )
    with _SPEC_JOBS_LOCK:
        candidates = [
            (
                _serialize_spec_job(job, include_result=False),
                list(job.get("acl_doc_keys") or []),
                dict(job.get("acl_doc_sources") or {}),
                job.get("source_id"),
                str(job.get("branch") or "main"),
            )
            for job in _SPEC_JOBS.values()
            if job.get("project_id") == base_proj and _can_access_spec_job(job, account)
        ]
    jobs = [
        payload
        for payload, acl_doc_keys, acl_doc_sources, job_source_id, job_branch in candidates
        if _is_spec_job_acl_allowed(
            base_proj,
            acl_doc_keys,
            account,
            branch=job_branch,
            source_id=job_source_id,
            acl_doc_sources=acl_doc_sources,
        )
    ]
    jobs.sort(key=lambda j: (int(j.get("created_at") or 0), j.get("job_id") or ""), reverse=True)
    return {"project_id": base_proj, "total": len(jobs), "jobs": jobs}


@router.get("/generate-doc/jobs/{job_id}")
async def get_pm_generate_doc_job_detail(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Fetch status, progress, and completed document payload for a background generation job."""
    base_proj = _resolve_spec_job_project_id(project_id)
    account = _authorize_pm(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=base_proj,
    )
    with _SPEC_JOBS_LOCK:
        job = _SPEC_JOBS.get(job_id)
        if (
            job is None
            or job.get("project_id") != base_proj
            or not _can_access_spec_job(job, account)
        ):
            raise HTTPException(
                status_code=404,
                detail=f"Document generation job '{job_id}' not found in project '{base_proj}'.",
            )
        acl_doc_keys = list(job.get("acl_doc_keys") or [])
        acl_doc_sources = dict(job.get("acl_doc_sources") or {})
        job_source_id = job.get("source_id")
        job_branch = str(job.get("branch") or "main")
        payload = _serialize_spec_job(job, include_result=True)
    if not _is_spec_job_acl_allowed(
        base_proj,
        acl_doc_keys,
        account,
        branch=job_branch,
        source_id=job_source_id,
        acl_doc_sources=acl_doc_sources,
    ):
        raise HTTPException(
            status_code=404,
            detail=f"Document generation job '{job_id}' not found in project '{base_proj}'.",
        )
    return payload


@router.post("/generate-doc/jobs/{job_id}/cancel")
async def cancel_pm_generate_doc_job(
    job_id: str,
    request: Request,
    project_id: str = Query(..., min_length=1),
):
    """Request cancellation of a queued or running background document generation job."""
    base_proj = _resolve_spec_job_project_id(project_id)
    account = _authorize_pm(
        request,
        min_role="reader",
        capability="copilot:ask",
        project_id=base_proj,
    )
    with _SPEC_JOBS_LOCK:
        job = _SPEC_JOBS.get(job_id)
        if (
            job is None
            or job.get("project_id") != base_proj
            or not _can_access_spec_job(job, account)
        ):
            raise HTTPException(
                status_code=404,
                detail=f"Document generation job '{job_id}' not found in project '{base_proj}'.",
            )
        save_as_doc = bool(job.get("save_as_doc"))
        job_source_id = job.get("source_id")
        job_branch = str(job.get("branch") or "main")
        acl_doc_keys = list(job.get("acl_doc_keys") or [])
        acl_doc_sources = dict(job.get("acl_doc_sources") or {})
    if not _is_spec_job_acl_allowed(
        base_proj,
        acl_doc_keys,
        account,
        branch=job_branch,
        source_id=job_source_id,
        acl_doc_sources=acl_doc_sources,
    ):
        raise HTTPException(
            status_code=404,
            detail=f"Document generation job '{job_id}' not found in project '{base_proj}'.",
        )
    if save_as_doc:
        _authorize_pm(
            request,
            min_role="collaborator",
            capability="doc:write",
            project_id=base_proj,
            source_id=job_source_id,
        )
        _check_read_only()
    with _SPEC_JOBS_LOCK:
        job = _SPEC_JOBS.get(job_id)
        if (
            job is None
            or job.get("project_id") != base_proj
            or not _can_access_spec_job(job, account)
        ):
            raise HTTPException(
                status_code=404,
                detail=f"Document generation job '{job_id}' not found in project '{base_proj}'.",
            )
        cur_status = str(job.get("status") or "")
        if cur_status in _SPEC_TERMINAL_JOB_STATUSES:
            return {"job_id": job_id, "status": cur_status}
        cancel_ev: Optional[threading.Event] = job.get("cancel_event")
        if cancel_ev is not None:
            cancel_ev.set()
        job["status"] = "cancelling"
        job["phase"] = "cancelling"
        job["message"] = "Cancellation requested."
        job["updated_at"] = int(time.time() * 1000)
        _SPEC_JOBS.move_to_end(job_id)
        return {"job_id": job_id, "status": "cancelling"}


@router.post("/generate-doc/stream")
async def pm_generate_doc_stream(req: PMDocRequest, request: Request = None):
    """Stream PM Copilot document generation over SSE (`meta` -> `delta` -> `done` / `error`) with disconnect cancellation."""
    ctx = await _prepare_pm_doc_context(req, request)
    base_proj = ctx["base_proj"]
    eff_key = ctx["eff_key"]
    eff_persona = ctx["eff_persona"]
    eff_visibility = ctx["eff_visibility"]
    actor_username = ctx["actor_username"]
    scope = _redact_active_scope(ctx["scope"], ctx.get("auth_account"))
    pinned_docs_meta = ctx["pinned_docs_meta"]
    source_documents = ctx["source_documents"]
    tpl_row = ctx["tpl_row"]
    template_schema = ctx.get("template_schema")
    template_applied = ctx.get("template_applied")
    effective_doc_role = ctx["effective_doc_role"]
    mems = ctx["mems"]
    graph_nodes = ctx["graph_nodes"]
    cross_source_relations = ctx["cross_source_relations"]
    silent_rag = ctx["silent_rag"]

    async def _event_generator() -> AsyncIterator[str]:
        t0 = time.perf_counter()
        streamed_chunks: List[str] = []
        saved_final = False
        draft_checkpoint_saved = False

        async def _save_partial_draft_checkpoint(reason: str) -> Optional[Dict[str, Any]]:
            nonlocal draft_checkpoint_saved
            if not req.save_as_doc or saved_final or draft_checkpoint_saved:
                return None
            new_partial = "".join(streamed_chunks)
            if not new_partial.strip():
                return None
            combined_partial = (
                _stitch_draft_continuation(req.continue_from_text, new_partial)
                if str(req.continue_from_text or "").strip()
                else new_partial
            )
            if not combined_partial.strip():
                return None
            draft_checkpoint_saved = True
            try:
                return await _save_generated_pm_doc(
                    req,
                    ctx,
                    combined_partial,
                    initial_status="draft",
                    change_summary_override=f"Partial draft checkpoint ({reason})",
                )
            except Exception as save_exc:
                logger.warning("Failed to save partial PM doc draft checkpoint: %s", sanitize_secret(save_exc))
                return None

        try:
            yield _format_sse_event(
                "meta",
                {
                    "silent_rag": silent_rag,
                    "doc_type": eff_key,
                    "template_key": eff_key,
                    "doc_role": effective_doc_role,
                    "template_loaded": tpl_row is not None,
                    "template_applied": template_applied,
                    "graph_matches": graph_nodes,
                    "pinned_documents": pinned_docs_meta,
                    "cross_source_relations": cross_source_relations,
                    "active_scope": scope,
                    "source_memories": [] if silent_rag else mems,
                    "source_documents": source_documents,
                },
            )
            if request is not None and await request.is_disconnected():
                return

            stream_kwargs = _filter_supported_kwargs(
                run_pm_doc_generation_stream,
                {
                    "source_id": req.source_id,
                    "include_shared_docs": req.include_shared_docs,
                    "relation_depth": req.relation_depth,
                    "relation_types": req.relation_types,
                    "cross_source_relations": cross_source_relations,
                    "project_id": base_proj,
                    "persona": eff_persona,
                    "visibility_filter": eff_visibility,
                    "doc_key": req.doc_key,
                    "template_markdown": (tpl_row or {}).get("markdown_template"),
                    "template_schema": template_schema,
                    "continue_from_text": req.continue_from_text,
                },
            )
            stream = run_pm_doc_generation_stream(
                req.prompt,
                eff_key,
                mems,
                graph_nodes,
                **stream_kwargs,
            )
            try:
                async for ev in stream:
                    if request is not None and await request.is_disconnected():
                        await _save_partial_draft_checkpoint("client_disconnected")
                        break
                    ev_type = str(ev.get("event") or "")
                    if ev_type == "delta":
                        text_chunk = str(ev.get("text") or "")
                        if text_chunk:
                            streamed_chunks.append(text_chunk)
                            yield _format_sse_event("delta", {"text": text_chunk})
                    elif ev_type == "done":
                        applied_rules = ev.get("applied_learned_rules")
                        if applied_rules is None:
                            applied_rules = await _retrieve_applied_learned_rules(
                                project_id=base_proj,
                                query=req.prompt,
                                source_id=req.source_id,
                                doc_key=req.doc_key,
                                persona=eff_persona,
                                visibility_filter=eff_visibility,
                                source_surface="copilot",
                                actor_username=actor_username,
                            )
                        generated_document = str(ev.get("document") or "")
                        if (
                            ev.get("provider_used") == "local_rag"
                            and eff_key not in _CORE_LOCAL_RAG_DOC_TYPES
                            and not _has_local_rag_template(tpl_row, template_schema)
                            and not "".join(streamed_chunks).strip()
                        ):
                            generated_document = _render_extended_local_pm_doc(
                                req.prompt,
                                eff_key,
                                tpl_row,
                                list(mems or []),
                                list(graph_nodes or []),
                                list(cross_source_relations or []),
                                list(applied_rules or []),
                            )
                            if generated_document:
                                streamed_chunks.append(generated_document)
                                yield _format_sse_event("delta", {"text": generated_document})
                        saved_doc = await _save_generated_pm_doc(req, ctx, generated_document)
                        saved_final = True
                        yield _format_sse_event(
                            "done",
                            {
                                "document": generated_document,
                                "results": generated_document,
                                "doc_type": eff_key,
                                "template_key": eff_key,
                                "doc_role": effective_doc_role,
                                "template_loaded": tpl_row is not None,
                                "template_applied": template_applied,
                                "saved_doc": saved_doc,
                                "provider_used": ev.get("provider_used"),
                                "model_used": ev.get("model_used"),
                                "provider_label": ev.get("provider_label"),
                                "fallback_reason": ev.get("fallback_reason"),
                                "applied_learned_rules": applied_rules,
                                "source_documents": source_documents,
                                "continuations_used": int(ev.get("continuations_used") or 0),
                                "truncated": bool(ev.get("truncated", False)),
                                "done_reason": str(ev.get("done_reason") or ""),
                                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                                "silent_rag": silent_rag,
                            },
                        )
            finally:
                aclose_fn = getattr(stream, "aclose", None)
                if callable(aclose_fn):
                    await aclose_fn()
        except (asyncio.CancelledError, GeneratorExit):
            await _save_partial_draft_checkpoint("stream_aborted")
            raise
        except Exception as exc:
            err_msg = sanitize_secret(exc)
            checkpoint_doc = await _save_partial_draft_checkpoint("stream_error")
            yield _format_sse_event(
                "error",
                {
                    "detail": err_msg,
                    "error": err_msg,
                    "saved_draft_checkpoint": checkpoint_doc,
                },
            )

    return StreamingResponse(_event_generator(), media_type="text/event-stream", headers=_SSE_HEADERS)


@router.post("/copilot/unified-search")
async def pm_copilot_unified_search(
    req: CopilotUnifiedSearchRequest,
    request: Request = None,
):
    """Fast zero-LLM unified lookup across authorized documents (+ version history) and source graph symbols."""
    mem_user_id, base_proj, eff_branch = _resolve_project_and_branch(
        req.project_id, req.user_id, req.branch
    )
    account = _authorize_pm(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=req.source_id,
    )
    auth_account = account if account is not None else auth.get_authenticated_account(request)
    is_approved_only = _is_approved_only_account(auth_account)
    username = str((auth_account or {}).get("username") or "anonymous").strip() or "anonymous"
    role = str((auth_account or {}).get("role") or "collaborator").strip().lower() or "collaborator"
    persona = str((auth_account or {}).get("primary_persona") or "developer").strip().lower() or "developer"
    clean_query = str(req.query or "").strip()
    safe_top_k = max(1, min(int(req.top_k or 12), 100))

    try:
        scope, preloaded_auth, preloaded_cands = _resolve_pm_doc_scope_with_auth(
            base_proj,
            account=auth_account,
            branch=eff_branch,
            source_id=req.source_id,
            working_set_id=req.working_set_id,
            doc_keys=None,
            use_active_working_set=req.use_active_working_set,
        )
        graph_cands = (
            preloaded_cands if not is_approved_only else None
        )
        unified_preloaded_auth = preloaded_auth

        enriched_docs: List[Dict[str, Any]] = []
        total_authorized_docs = 0

        if base_proj:
            discovery = doc_scope_engine.discover_relevant_documents(
                base_proj,
                query=clean_query,
                username=username,
                role=role,
                persona=persona,
                branch=eff_branch,
                source_id=req.source_id,
                doc_role=req.doc_role,
                folder_prefix=req.folder_prefix,
                approved_only=is_approved_only,
                top_k=safe_top_k,
                preloaded_auth=unified_preloaded_auth,
            )
            total_authorized_docs = int(discovery.get("authorized_docs_count") or 0)
            candidates = list(discovery.get("candidates") or [])[:safe_top_k]

            for doc in candidates:
                dk = str(doc.get("doc_key") or "").strip()
                doc_branch = str(doc.get("branch") or eff_branch)
                doc_source = doc.get("source_id") or req.source_id
                available_versions: List[str] = []
                if dk:
                    try:
                        ver_rows = doc_versioning.list_document_versions(
                            project_id=base_proj,
                            doc_key=dk,
                            branch=doc_branch,
                            source_id=doc_source,
                            include_archived=False,
                            approved_only=is_approved_only,
                        )
                        if not ver_rows and doc_source is not None:
                            ver_rows = doc_versioning.list_document_versions(
                                project_id=base_proj,
                                doc_key=dk,
                                branch=doc_branch,
                                source_id=None,
                                include_archived=False,
                                approved_only=is_approved_only,
                            )
                        for vr in ver_rows:
                            v = str(vr.get("version") or "").strip()
                            if v and v not in available_versions:
                                available_versions.append(v)
                            if len(available_versions) >= 10:
                                break
                    except Exception:
                        available_versions = []
                if not available_versions and doc.get("version"):
                    available_versions = [str(doc["version"])]

                enriched_docs.append({**doc, "available_versions": available_versions})

        source_symbols: List[Dict[str, Any]] = []
        if req.include_source_code and clean_query and mem_user_id:
            inc_sources = _resolve_pm_include_sources(
                base_proj,
                source_id=req.source_id,
                include_shared_docs=True,
                mem_user_id=mem_user_id,
            )
            graph_extra_kwargs = _filter_supported_kwargs(
                lookup_project_graph_matches,
                (
                    {"include_sources": inc_sources}
                    if inc_sources is not None
                    else {}
                ),
            )
            raw_nodes = lookup_project_graph_matches(
                clean_query,
                mem_user_id,
                limit=15,
                source_id=req.source_id,
                include_shared_docs=True,
                relation_depth=1,
                **graph_extra_kwargs,
            )
            source_symbols = _filter_graph_nodes_by_doc_scope(
                list(raw_nodes or []),
                scope,
                project_id=base_proj,
                branch=eff_branch,
                source_id=req.source_id,
                preloaded_candidate_docs=graph_cands,
            )[:15]

        return {
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": req.source_id,
            "query": clean_query,
            "documents": enriched_docs,
            "source_symbols": source_symbols,
            "active_scope": scope,
            "total_authorized_docs": total_authorized_docs,
        }
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except doc_governance.ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_secret(e))


@router.get("/release-readiness")
async def get_release_readiness_endpoint(
    project_id: str = Query(...),
    release_tag: Optional[str] = Query(default=None),
    branch: str = Query(default="main"),
    previous_release_tag: Optional[str] = Query(default=None),
    request: Request = None,
):
    _authorize_pm(request, min_role="reader", project_id=project_id)
    try:
        return pm_release.compute_release_readiness(
            project_id,
            release_tag=release_tag,
            branch=branch,
            previous_release_tag=previous_release_tag,
        )
    except Exception as exc:
        _raise_pm_release_http_error(exc)


@router.post("/release-readiness/waive")
async def waive_release_blocker_endpoint(
    req: ReleaseWaiveRequest,
    request: Request = None,
):
    account = _authorize_pm(
        request,
        min_role="collaborator",
        capability="release:gate",
        project_id=req.project_id,
        block_default_seed_token=True,
    )
    _check_read_only()
    if account:
        eff_requester = account["username"]
        eff_role = (
            "admin"
            if str(account.get("role") or "").strip().lower() == "admin"
            else str(account.get("primary_persona") or "pm").strip().lower()
        )
        eff_persona = str(account.get("primary_persona") or "pm").strip().lower()
        eff_auth_method = str(account.get("auth_method") or "bearer")
        has_default_token = bool(account.get("has_default_token", False))
    else:
        eff_requester = (req.requested_by or "pm").strip() or "pm"
        eff_role = (req.approver_role or "pm").strip().lower() or "pm"
        eff_persona = "pm"
        eff_auth_method = "internal"
        has_default_token = False

    second_user = (req.second_approver_username or req.co_approved_by or "").strip() or None
    second_role = (req.second_approver_role or "").strip().lower() or _resolve_second_approver_role(
        second_user
    )

    try:
        waiver = pm_release.create_release_waiver(
            req.project_id,
            req.release_tag,
            req.blocker_type,
            req.blocker_ref,
            req.severity,
            req.reason,
            requested_by=eff_requester,
            approver_role=eff_role,
            second_approver_username=second_user,
            second_approver_role=second_role,
            expires_at=req.expires_at,
            mitigation_plan=req.mitigation_plan,
            has_default_token=has_default_token,
            actor_persona=eff_persona,
            auth_method=eff_auth_method,
        )
        return {"status": "success", "waiver": waiver, **waiver}
    except Exception as exc:
        _raise_pm_release_http_error(exc)


@router.get("/release-readiness/waivers")
async def list_release_waivers_endpoint(
    project_id: str = Query(...),
    release_tag: Optional[str] = Query(default=None),
    include_expired: bool = Query(default=True),
    request: Request = None,
):
    _authorize_pm(request, min_role="reader", project_id=project_id)
    try:
        waivers = pm_release.list_release_waivers(
            project_id,
            release_tag=release_tag,
            include_expired=include_expired,
        )
        return {
            "project_id": project_id,
            "release_tag": release_tag,
            "waivers": waivers,
            "total": len(waivers),
        }
    except Exception as exc:
        _raise_pm_release_http_error(exc)


@router.post("/release-readiness/waivers/{waiver_id}/revoke")
async def revoke_release_waiver_endpoint(
    waiver_id: str,
    req: ReleaseWaiverRevokeRequest,
    request: Request = None,
):
    account = _authorize_pm(
        request,
        min_role="collaborator",
        capability="release:waive",
        project_id=req.project_id,
        block_default_seed_token=True,
    )
    _check_read_only()
    actor_username = (account or {}).get("username") or "system"
    actor_role = (
        "admin"
        if str((account or {}).get("role") or "").strip().lower() == "admin"
        else str((account or {}).get("primary_persona") or "pm").strip().lower()
    )
    has_default_token = bool((account or {}).get("has_default_token", False))
    try:
        revoked = pm_release.revoke_release_waiver(
            req.project_id,
            waiver_id,
            actor_username=actor_username,
            reason=req.reason,
            actor_role=actor_role,
            has_default_token=has_default_token,
        )
        return {"status": "success", "waiver": revoked, **revoked}
    except Exception as exc:
        _raise_pm_release_http_error(exc)


@router.post("/release-notes/generate")
async def generate_release_notes_endpoint(
    req: ReleaseNotesGenerateRequest,
    request: Request = None,
):
    if req.save_as_doc:
        account = _authorize_pm(
            request,
            min_role="collaborator",
            capability="doc:write",
            project_id=req.project_id,
        )
        _check_read_only()
    else:
        account = _authorize_pm(
            request,
            min_role="reader",
            project_id=req.project_id,
        )
    actor_username = (account or {}).get("username") or "system"
    auth_method = (account or {}).get("auth_method") or ("internal" if account is None else "bearer")
    try:
        res = await pm_release.generate_release_notes(
            req.project_id,
            req.from_ref,
            req.to_ref,
            branch=req.branch,
            release_tag=req.release_tag,
            save_as_doc=req.save_as_doc,
            doc_key=req.doc_key,
            template_id=req.template_id,
            template_key=req.template_key,
            actor_username=actor_username,
            auth_method=auth_method,
        )
        return {"status": "success", **res}
    except template_hub.TemplateNotFoundError:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "template_not_found",
                "message": "Requested template was not found in this project.",
            },
        )
    except doc_versioning.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        _raise_pm_release_http_error(exc)


@router.get("/risk-radar")
async def get_risk_radar_endpoint(
    project_id: str = Query(...),
    branch: str = Query(default="main"),
    release_tag: Optional[str] = Query(default=None),
    request: Request = None,
):
    _authorize_pm(request, min_role="reader", project_id=project_id)
    try:
        return pm_release.get_risk_and_drift_radar(
            project_id,
            branch=branch,
            release_tag=release_tag,
        )
    except Exception as exc:
        _raise_pm_release_http_error(exc)
