import asyncio
import inspect
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ...ai.gemini import GeminiAdapter  # Kept for backward compatibility
from ...ai.runtime_settings import (
    DEFAULT_RAG_GRAPH_LIMIT,
    MAX_RAG_GRAPH_LIMIT,
    MAX_REWRITE_DRAFT_CHARS,
    MAX_REWRITE_INSTRUCTION_CHARS,
    _parse_bool,
    _stitch_draft_continuation,
    get_public_ai_settings_async,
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
from ...graphify_engine import doc_governance, doc_scope_engine, doc_versioning, pm_release
from ...graphify_engine.v31_contracts import get_learned_rules_provider
from ...main import Memory
from ...memory.hsg import resolve_cross_source_relations_summary
from ..security_guards import validate_doc_key
from . import auth

router = APIRouter(tags=["pm"])
mem = Memory()
logger = logging.getLogger("server")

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
    limit: Optional[int] = 10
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
) -> List[Dict[str, Any]]:
    """Build verifiable, ACL-filtered `source_documents` citations with provenance & gated actions.

    Always returned even when `PB_SILENT_RAG=true` (while `source_memories` stays `[]`),
    and strictly filtered through M9 Document ACL (`doc_scope_engine.is_doc_authorized`)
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

    citations: List[Dict[str, Any]] = []
    for dk, entry in candidates.items():
        if dk in denied_set:
            continue
        if allowed_set is not None and dk not in allowed_set:
            continue

        cand_src = entry["source_id"] or req_source_id
        cand_br = entry["branch"] or eff_branch

        # Strict M9 Document ACL + approved_only check (fail closed on error)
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

        # Look up authoritative document versions (respecting approved_only & source isolation)
        src_attempts: List[Optional[str]] = [cand_src]
        if include_shared_docs and "__shared__" not in src_attempts:
            src_attempts.append("__shared__")
        if req_source_id is None and None not in src_attempts:
            src_attempts.append(None)

        branch_attempts: List[str] = [cand_br]
        try:
            lineage = doc_versioning._get_doc_branch_lineage(
                base_proj, cand_br, cand_src or "__default__"
            )
            for anc_br in lineage:
                if anc_br and anc_br not in branch_attempts:
                    branch_attempts.append(anc_br)
        except Exception:
            pass

        ver_rows: List[Dict[str, Any]] = []
        resolved_br = cand_br
        for br_try in branch_attempts:
            for src_try in src_attempts:
                try:
                    found = doc_versioning.list_document_versions(
                        project_id=base_proj,
                        doc_key=dk,
                        branch=br_try,
                        source_id=src_try,
                        include_archived=False,
                        approved_only=approved_only,
                    )
                except Exception as exc:
                    logger.debug(
                        "Skipping citation lookup for '%s' (%s/%s): %s",
                        dk,
                        br_try,
                        src_try,
                        exc,
                    )
                    continue
                if found:
                    ver_rows = found
                    resolved_br = br_try
                    break
            if ver_rows:
                break

        if not ver_rows:
            continue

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
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Load pinned document versions as RAG memory items while strictly enforcing M9 ACL."""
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

    for raw_dk, raw_ver in doc_versions.items():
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

        pinned_mems.append(
            {
                "id": f"pinned::{dk}::{ver}",
                "content": f"[Pinned Document: {title} ({dk} @ {ver})]\n{md}"[:12000],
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
            cand_docs = doc_scope_engine._load_candidate_documents(
                project_id,
                branch=branch,
                source_id=source_id,
                approved_only=False,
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
            r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}",
            lambda m: prompt if m.group(1) in ("feature_name", "system_name", "initiative_name", "title", "topic", "project_name", "story_title", "feature_title", "service_name") else f"[{m.group(1).replace('_', ' ')}]",
            raw_tpl,
        )
        # Drop duplicate top H1 if template already begins with '# '
        tpl_lines = rendered_tpl.splitlines()
        if tpl_lines and tpl_lines[0].startswith("# "):
            tpl_lines = tpl_lines[1:]
        lines.extend(tpl_lines)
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
    return "\n".join(lines).strip() + "\n"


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


async def _prepare_pm_search_context(
    req: PMSearchRequest,
    request: Optional[Request],
) -> Dict[str, Any]:
    """Enforce RBAC, M9 ACL, and retrieve memories/graph context before PM search or SSE stream."""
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

    try:
        logger.info(
            f"User '{actor_username}' triggered PM RAG search: "
            f"'{req.query}' on project '{mem_user_id or 'all'}'"
        )
        eff_requested_doc_keys = _merge_requested_doc_keys(req.doc_keys, req.doc_versions)
        scope = _resolve_pm_doc_scope(
            base_proj,
            account=auth_account,
            branch=eff_branch,
            source_id=req.source_id,
            working_set_id=req.working_set_id,
            doc_keys=eff_requested_doc_keys,
            use_active_working_set=req.use_active_working_set,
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
            retrieval_query,
            user_id=mem_user_id,
            limit=req.limit or 10,
            source_id=req.source_id,
            include_shared_docs=req.include_shared_docs,
            relation_depth=req.relation_depth,
            relation_types=req.relation_types,
            **search_extra_kwargs,
        )
        mems = _prepend_pinned_memories(pinned_mems, list(mems or []))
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
        )
        return {
            "base_proj": base_proj,
            "eff_branch": eff_branch,
            "eff_persona": eff_persona,
            "eff_visibility": eff_visibility,
            "actor_username": actor_username,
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
        scope = _resolve_pm_doc_scope(
            base_proj,
            account=auth_account,
            branch=eff_branch,
            source_id=req.source_id,
            working_set_id=req.working_set_id,
            doc_keys=eff_requested_doc_keys,
            use_active_working_set=req.use_active_working_set,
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

        tpl_row = _load_document_template(eff_key, project_id=base_proj)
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
            "scope": scope,
            "pinned_docs_meta": pinned_docs_meta,
            "source_documents": source_documents,
            "tpl_row": tpl_row,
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
    scope = ctx["scope"]
    pinned_docs_meta = ctx["pinned_docs_meta"]
    source_documents = ctx["source_documents"]
    mems = ctx["mems"]
    graph_nodes = ctx["graph_nodes"]
    cross_source_relations = ctx["cross_source_relations"]
    silent_rag = ctx["silent_rag"]
    conversation_history = ctx["conversation_history"]
    rewrite_draft = ctx["rewrite_draft"]
    rewrite_instruction = ctx["rewrite_instruction"]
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
            },
        )
        rag_res = await run_rag_chat(
            req.query,
            mems,
            graph_nodes,
            **rag_kwargs,
        )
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
    scope = ctx["scope"]
    pinned_docs_meta = ctx["pinned_docs_meta"]
    source_documents = ctx["source_documents"]
    mems = ctx["mems"]
    graph_nodes = ctx["graph_nodes"]
    cross_source_relations = ctx["cross_source_relations"]
    silent_rag = ctx["silent_rag"]
    conversation_history = ctx["conversation_history"]
    rewrite_draft = ctx["rewrite_draft"]
    rewrite_instruction = ctx["rewrite_instruction"]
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


@router.post("/generate-doc")
async def pm_generate_doc(req: PMDocRequest, request: Request = None):
    ctx = await _prepare_pm_doc_context(req, request)
    base_proj = ctx["base_proj"]
    eff_key = ctx["eff_key"]
    eff_persona = ctx["eff_persona"]
    eff_visibility = ctx["eff_visibility"]
    actor_username = ctx["actor_username"]
    scope = ctx["scope"]
    pinned_docs_meta = ctx["pinned_docs_meta"]
    source_documents = ctx["source_documents"]
    tpl_row = ctx["tpl_row"]
    effective_doc_role = ctx["effective_doc_role"]
    mems = ctx["mems"]
    graph_nodes = ctx["graph_nodes"]
    cross_source_relations = ctx["cross_source_relations"]
    silent_rag = ctx["silent_rag"]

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

        generated_document = doc_res["document"]
        if (
            doc_res.get("provider_used") == "local_rag"
            and eff_key not in _CORE_LOCAL_RAG_DOC_TYPES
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

        saved_doc = await _save_generated_pm_doc(req, ctx, generated_document)

        return {
            "document": generated_document,
            "doc_type": eff_key,
            "template_key": eff_key,
            "doc_role": effective_doc_role,
            "template_loaded": tpl_row is not None,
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


@router.post("/generate-doc/stream")
async def pm_generate_doc_stream(req: PMDocRequest, request: Request = None):
    """Stream PM Copilot document generation over SSE (`meta` -> `delta` -> `done` / `error`) with disconnect cancellation."""
    ctx = await _prepare_pm_doc_context(req, request)
    base_proj = ctx["base_proj"]
    eff_key = ctx["eff_key"]
    eff_persona = ctx["eff_persona"]
    eff_visibility = ctx["eff_visibility"]
    actor_username = ctx["actor_username"]
    scope = ctx["scope"]
    pinned_docs_meta = ctx["pinned_docs_meta"]
    source_documents = ctx["source_documents"]
    tpl_row = ctx["tpl_row"]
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
    is_client = _is_portal_only(auth_account)
    username = str((auth_account or {}).get("username") or "anonymous").strip() or "anonymous"
    role = str((auth_account or {}).get("role") or "collaborator").strip().lower() or "collaborator"
    persona = str((auth_account or {}).get("primary_persona") or "developer").strip().lower() or "developer"
    clean_query = str(req.query or "").strip()
    safe_top_k = max(1, min(int(req.top_k or 12), 100))

    try:
        scope = _resolve_pm_doc_scope(
            base_proj,
            account=auth_account,
            branch=eff_branch,
            source_id=req.source_id,
            working_set_id=req.working_set_id,
            doc_keys=None,
            use_active_working_set=req.use_active_working_set,
        )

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
                approved_only=is_client,
                top_k=safe_top_k,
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
                            approved_only=is_client,
                        )
                        if not ver_rows and doc_source is not None:
                            ver_rows = doc_versioning.list_document_versions(
                                project_id=base_proj,
                                doc_key=dk,
                                branch=doc_branch,
                                source_id=None,
                                include_archived=False,
                                approved_only=is_client,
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
            actor_username=actor_username,
            auth_method=auth_method,
        )
        return {"status": "success", **res}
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
