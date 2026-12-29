# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""
sources routes - ingest data and manage versioned documents (DMS v2) via HTTP.

Document Management v2 endpoints:
  POST   /sources/upload
  POST   /sources/push-processed
  POST   /sources/upload-batch
  GET    /sources/documents
  GET    /sources/documents/search-history
  GET    /sources/documents/{doc_key}/versions
  GET    /sources/documents/{doc_key}/versions/{version}/content
  GET    /sources/documents/{doc_key}/versions/{version}/download
  GET    /sources/documents/{doc_key}/diff
  POST   /sources/documents/{doc_key}/rollback
  PATCH  /sources/documents/{doc_key}
  DELETE /sources/documents/{doc_key}
  POST   /sources/documents/{doc_key}/restore

External connector & webhook endpoints:
  GET    /sources
  POST   /sources/{source}/ingest
  POST   /sources/webhook/github
  POST   /sources/webhook/notion
"""

from __future__ import annotations

import asyncio
import base64
import errno
import hashlib
import inspect
import json
import logging
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from ...core.config import pb_getenv
from ...core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_manager,
)
from ...gateway.config import is_odc_local_only
from ..security_guards import (
    ALLOWED_UPLOAD_EXTENSIONS,
    validate_doc_key,
    validate_doc_version,
    validate_upload_bytes,
    validate_zip_archive,
)
from .auth import (
    _is_rest_auth_required,
    _log_audit,
    _record_capability_denial,
    _require_capability,
    _resolve_token,
    extract_bearer_token,
    is_admin_account,
)

logger = logging.getLogger("server.routes.sources")

router = APIRouter(prefix="/sources", tags=["sources"])

# Allows strict canonical versions plus legacy branch-suffixed tags (e.g. "v3-feat")
# on backward-compatible v3.0 routes (/upload, /push-processed, /diff).
_LEGACY_BRANCH_VERSION_RE = re.compile(r"v[0-9]+(?:\.[0-9]+)*-[a-z0-9][a-z0-9_-]{0,31}")


_EXTERNAL_CONNECTORS: frozenset[str] = frozenset(
    {
        "github",
        "notion",
        "google_drive",
        "google_sheets",
        "google_slides",
        "onedrive",
        "web_crawler",
    }
)


def _check_odc_external_connector_blocked(
    connector_name: str,
    request: Optional[Request] = None,
) -> None:
    """Fail closed with HTTP 403 + audit event when PB_ODC_LOCAL_ONLY blocks external connectors."""
    if not is_odc_local_only():
        return
    actor_username: Optional[str] = None
    if request is not None:
        try:
            tok = extract_bearer_token(request)
            if tok:
                acct = _resolve_token(tok, touch_timestamps=False)
                if acct:
                    actor_username = acct.get("username")
        except Exception:
            pass
    _log_audit(
        "external_connector_blocked",
        "denied",
        actor_username=actor_username,
        request=request,
        details={"connector": connector_name, "policy": "PB_ODC_LOCAL_ONLY"},
    )
    raise HTTPException(
        status_code=403,
        detail="External connector disabled by PB_ODC_LOCAL_ONLY policy.",
    )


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


def _is_approved_only_account(account: Optional[Dict[str, Any]]) -> bool:
    """Return True for view-only/external personas (`client`, `trainee`) restricted to approved active docs."""
    if not account:
        return False
    if (account.get("role") or "").strip().lower() == "admin":
        return False
    persona = (account.get("primary_persona") or "").strip().lower()
    return _is_client_account(account) or persona in ("client", "trainee")


def _deny_auditor_raw_doc_access(
    account: Optional[Dict[str, Any]],
    *,
    required_capability: str = "doc:read",
    action: str = "read raw source document content",
) -> None:
    """Block auditor accounts from reading/downloading raw documents without explicit capability."""
    if account is None:
        return
    eff_role = str(account.get("role") or "").strip().lower()
    eff_persona = str(account.get("primary_persona") or "").strip().lower()
    eff_caps = set(account.get("capabilities") or ())
    if (
        eff_persona == "auditor"
        and eff_role != "admin"
        and required_capability not in eff_caps
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                f"Permission denied: Auditor accounts cannot {action} "
                f"without '{required_capability}'."
            ),
        )


def _extract_scope_principal(account: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if account:
        return {
            "username": str(account.get("username") or "anonymous").strip() or "anonymous",
            "role": str(account.get("role") or "collaborator").strip().lower() or "collaborator",
            "persona": str(account.get("primary_persona") or "developer").strip().lower()
            or "developer",
        }
    return {
        "username": "anonymous",
        "role": "collaborator",
        "persona": "developer",
    }


def _has_active_doc_acl(project_id: str) -> bool:
    from ...graphify_engine.doc_governance import get_governance_policy
    from ...graphify_engine.doc_scope_engine import list_document_access_rules

    policy = get_governance_policy(project_id)
    if bool(policy.get("enforce_doc_acl")):
        return True
    eff_root = _effective_root_branch()
    if is_multi_db_enabled() and not tenant_manager.has_branch(project_id, eff_root):
        return False
    return len(list_document_access_rules(project_id, include_expired=False)) > 0


def _enforce_doc_access(
    project_id: str,
    doc_key: str,
    *,
    account: Optional[Dict[str, Any]],
    branch: str = "main",
    source_id: Optional[str] = None,
    approved_only: bool = False,
) -> None:
    if account is None and not _has_active_doc_acl(project_id):
        return
    from ...graphify_engine.doc_scope_engine import is_doc_authorized

    principal = _extract_scope_principal(account)
    if not is_doc_authorized(
        project_id,
        doc_key,
        username=principal["username"],
        role=principal["role"],
        persona=principal["persona"],
        branch=branch,
        source_id=source_id,
        approved_only=approved_only,
    ):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: You do not have access to this document.",
        )


def _enforce_initial_status_governance(
    request: Optional[Request],
    account: Optional[Dict[str, Any]],
    project_id: str,
    initial_status: Optional[str],
) -> None:
    """Validate initial_status and block non-approvers from bypassing draft governance."""
    if initial_status is None:
        return
    req_init_status = str(initial_status).strip().lower()
    if not req_init_status:
        return
    if req_init_status not in ("draft", "active"):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_initial_status",
                "message": (
                    f"Invalid initial_status {initial_status!r}. "
                    "Expected 'draft' or 'active'."
                ),
            },
        )
    if req_init_status == "draft" or account is None or is_admin_account(account):
        return
    eff_role = str(
        account.get("effective_project_role") or account.get("role") or "reader"
    ).strip().lower()
    raw_caps = account.get("effective_project_capabilities")
    if raw_caps is None:
        raw_caps = account.get("capabilities") or ()
    eff_caps = set(raw_caps)
    if eff_role != "admin" and "doc:approve" not in eff_caps:
        from ...graphify_engine.doc_governance import get_governance_policy

        gov_policy = get_governance_policy(project_id)
        if gov_policy.get("require_doc_approval"):
            detail = {
                "error": "doc_approve_required",
                "message": (
                    "Permission denied: Missing required capability 'doc:approve' "
                    "to submit initial_status='active' on a governed project."
                ),
            }
            _record_capability_denial(
                account,
                request,
                project_id=project_id,
                source_id=None,
                reason="doc_approve_required",
                detail=detail["message"],
            )
            raise HTTPException(status_code=403, detail=detail)


def _extract_actor(
    account: Optional[Dict[str, Any]],
    fallback_author: Optional[str] = None,
) -> Dict[str, Any]:
    """Derive authoritative governance identity from verified auth account (never trust client-spoofed author)."""
    if account:
        verified_user = str(account.get("username") or "system").strip() or "system"
        return {
            "created_by_username": verified_user,
            "author": str(fallback_author or verified_user).strip() or verified_user,
            "actor_role": str(account.get("role") or "collaborator").strip().lower(),
            "actor_persona": str(account.get("primary_persona") or "developer").strip().lower(),
            "auth_method": str(account.get("auth_method") or "internal").strip().lower(),
        }
    anon_author = str(fallback_author or "system").strip() or "system"
    return {
        "created_by_username": anon_author,
        "author": anon_author,
        "actor_role": "system",
        "actor_persona": "developer",
        "auth_method": "internal",
    }


def _validate_doc_version_compat(version: str) -> str:
    """Validate version using canonical regex, allowing safe legacy branch tags (e.g. `v3-feat`)."""
    try:
        return validate_doc_version(version)
    except HTTPException:
        if isinstance(version, str) and _LEGACY_BRANCH_VERSION_RE.fullmatch(version):
            return version
        raise


def _parse_source_route_spec(
    project_id: str,
    branch: Optional[str] = "main",
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> Tuple[str, str, Optional[str], str]:
    """Parse composite `proj@source:branch` preserving `source_id` and resolving `project_shared`."""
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

    if ":" in raw_proj and raw_br and raw_br != "main":
        eff_branch = raw_br
    else:
        eff_branch = parsed_br

    clean_scope = (scope or "source").strip() or "source"
    if clean_scope == "project_shared" or parsed_src == "__shared__" or arg_src == "__shared__":
        eff_source: Optional[str] = "__shared__"
        eff_scope = "project_shared"
    elif parsed_src and parsed_src != "__default__":
        eff_source = parsed_src
        eff_scope = clean_scope
    else:
        eff_source = "__default__" if arg_src == "__default__" else None
        eff_scope = clean_scope

    return base_proj, eff_branch, eff_source, eff_scope


def _get_store():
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


def _filter_supported_kwargs(fn: Any, candidate_kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Pass only keyword arguments accepted by `fn`."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidate_kwargs)
    return {k: v for k, v in candidate_kwargs.items() if k in params}


def _effective_graph_project_id(
    project_id: str, source_id: Optional[str], scope: str
) -> str:
    if source_id and source_id != "__default__":
        return f"{project_id}@{source_id}"
    if scope == "project_shared":
        return f"{project_id}@__shared__"
    return project_id


def _parse_supersedes_list(raw: Any) -> Optional[List[str]]:
    if raw is None:
        return None
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except Exception:
                pass
        return [item.strip() for item in s.split(",") if item.strip()]
    return None


def _max_pdf_pages() -> int:
    from ..security_guards import get_max_pdf_pages

    return get_max_pdf_pages()


def _parse_bool_flag(raw: Any, default: bool = True) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("true", "1", "yes", "on"):
        return True
    if s in ("false", "0", "no", "off"):
        return False
    return default


def _should_sync_doc_graphify(sync_graphify: Optional[Any] = None) -> bool:
    """Resolve whether uploaded/pushed documents should sync doc nodes into CodeGraph."""
    if sync_graphify is not None:
        return _parse_bool_flag(sync_graphify, True)
    return _parse_bool_flag(os.getenv("PB_DOC_SYNC_GRAPHIFY"), True)


def _sync_document_graph_if_enabled(
    *,
    is_draft: bool,
    sync_graphify: Optional[Any],
    project_id: str,
    branch: str,
    source_id: Optional[str],
    scope: str,
    filename: str,
    markdown_content: str,
    doc_meta: Dict[str, Any],
    actor_username: str,
    base_branch: Optional[str],
    graph_delta_dict: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, bool, int, int, Dict[str, Any]]:
    """Sync document graph nodes/edges only when active and graphify sync is enabled.

    Returns (doc_sync_enabled, graphify_synced, nodes_upserted, edges_upserted, sync_res).
    """
    doc_sync_enabled = _should_sync_doc_graphify(sync_graphify)
    if is_draft or not doc_sync_enabled:
        return doc_sync_enabled, False, 0, 0, {}

    effective_project_for_graph = _effective_graph_project_id(
        project_id, source_id, scope
    )
    try:
        from ...graphify_engine.extractor import GraphifyExtractor
        from ...graphify_engine.models import GraphDelta

        if graph_delta_dict and isinstance(graph_delta_dict, dict):
            delta = GraphDelta(
                project_id=project_id,
                branch=branch,
                nodes=graph_delta_dict.get("nodes", []),
                edges=graph_delta_dict.get("edges", []),
                hyperedges=graph_delta_dict.get("hyperedges", []),
                node_tombstones=graph_delta_dict.get("node_tombstones", []),
                edge_tombstones=graph_delta_dict.get("edge_tombstones", []),
                hyperedge_tombstones=graph_delta_dict.get("hyperedge_tombstones", []),
                synced_files=graph_delta_dict.get("synced_files", []),
            )
        else:
            extractor = GraphifyExtractor()
            delta = extractor.extract_document_graph(
                file_path=filename,
                markdown_content=markdown_content,
                project_id=project_id,
                branch=branch,
                metadata=doc_meta,
            )

        store = _get_store()
        try:
            sync_res = dict(
                store.sync_branch_delta(
                    project_id=effective_project_for_graph,
                    branch_name=branch,
                    delta=delta,
                    partial=True,
                    synced_files=[filename],
                    author=actor_username,
                    base_branch=base_branch,
                )
                or {}
            )
            if not sync_res.get("schema_name") and not sync_res.get("schema_used"):
                sync_res["schema_name"] = (
                    "root" if store.is_root_branch(branch) else f"branch_{branch}"
                )
        finally:
            store.close()
        nodes_upserted = sync_res.get("nodes_upserted", len(delta.nodes))
        edges_upserted = sync_res.get("edges_upserted", len(delta.edges))
        return doc_sync_enabled, True, nodes_upserted, edges_upserted, sync_res
    except Exception as ge:
        logger.warning(
            f"Graphify extraction for uploaded file {filename} skipped or failed: {ge}"
        )
        return doc_sync_enabled, False, 0, 0, {}


# =====================================================================
# Request Models
# =====================================================================


class PushDocumentRequest(BaseModel):
    project_id: str = "default"
    branch: str = "main"
    document: Dict[str, Any]
    graph_delta: Optional[Dict[str, Any]] = None
    doc_key: Optional[str] = None
    doc_version: Optional[str] = None
    base_version: Optional[str] = None
    base_branch: Optional[str] = None
    source_id: Optional[str] = None
    scope: str = "source"
    doc_role: str = "general"
    expected_parent_version: Optional[str] = None
    initial_status: Optional[str] = None
    change_summary: str = ""
    title: Optional[str] = None
    folder_path: str = "/"
    owner: Optional[str] = None
    language: str = "en"
    translation_source_ref: Optional[str] = None
    supersedes_doc_keys: Optional[List[str]] = None
    sync_graphify: Optional[bool] = None

    model_config = ConfigDict(extra="allow")


class RollbackDocumentRequest(BaseModel):
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    scope: Optional[str] = None
    target_version: str
    new_version: Optional[str] = None
    expected_parent_version: Optional[str] = None
    expected_active_version: Optional[str] = None
    reason: str = ""
    activate: bool = True


class PatchDocumentRequest(BaseModel):
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    version: Optional[str] = None
    expected_state: Optional[str] = None
    title: Optional[str] = None
    owner: Optional[str] = None
    owner_username: Optional[str] = None
    folder_path: Optional[str] = None
    doc_role: Optional[str] = None
    scope: Optional[str] = None
    tags: Optional[List[str]] = None
    language: Optional[str] = None
    translation_source_ref: Optional[str] = None
    supersedes_doc_keys: Optional[List[str]] = None
    change_summary: Optional[str] = None


class RestoreDocumentRequest(BaseModel):
    project_id: Optional[str] = None
    branch: Optional[str] = None
    source_id: Optional[str] = None
    version: Optional[str] = None
    reason: str = ""


class ingest_req(BaseModel):
    creds: Dict[str, Any] = {}
    filters: Dict[str, Any] = {}
    user_id: Optional[str] = None


# =====================================================================
# Document Ingestion & Batch Upload Endpoints
# =====================================================================


@router.post("/push-processed")
async def push_processed(req: PushDocumentRequest, request: Request = None):
    _check_read_only()
    try:
        from ...graphify_engine.doc_versioning import (
            ConflictError,
            QuotaExceededError,
            ingest_document_versioned,
        )

        doc = req.document or {}
        raw_source_id = (
            doc.get("source_id") if doc.get("source_id") is not None else req.source_id
        )
        raw_scope = str(doc.get("scope") or req.scope or "source").strip() or "source"

        project_id, branch, eff_source_id, eff_scope = _parse_source_route_spec(
            req.project_id or "default",
            branch=req.branch or "main",
            source_id=raw_source_id if isinstance(raw_source_id, str) else None,
            scope=raw_scope,
        )

        account = _require_capability(
            request,
            min_role="collaborator",
            capability="doc:write",
            project_id=project_id,
            source_id=eff_source_id,
        )
        actor = _extract_actor(account, fallback_author=doc.get("author"))

        filename = doc.get("filename", "unknown_doc")
        sha256 = doc.get("sha256", "")
        file_type = doc.get("file_type", "document")
        markdown_content = doc.get("markdown_content", "")
        chunks = doc.get("chunks")
        precomputed_units = doc.get("units")
        doc_key = doc.get("doc_key") or req.doc_key
        doc_version = doc.get("doc_version") or req.doc_version
        base_version = doc.get("base_version") or req.base_version
        base_branch = doc.get("base_branch") or req.base_branch
        eff_doc_role = (
            str(doc.get("doc_role") or req.doc_role or "general").strip() or "general"
        )
        expected_parent_version = (
            doc.get("expected_parent_version")
            if doc.get("expected_parent_version") is not None
            else req.expected_parent_version
        )
        initial_status = (
            doc.get("initial_status")
            if doc.get("initial_status") is not None
            else req.initial_status
        )
        _enforce_initial_status_governance(request, account, project_id, initial_status)
        change_summary = (
            doc.get("change_summary")
            if doc.get("change_summary") is not None
            else req.change_summary
        )
        title = doc.get("title") or req.title
        folder_path = str(doc.get("folder_path") or req.folder_path or "/").strip() or "/"
        owner = doc.get("owner") or req.owner
        language = str(doc.get("language") or req.language or "en").strip() or "en"
        translation_source_ref = (
            doc.get("translation_source_ref")
            if doc.get("translation_source_ref") is not None
            else req.translation_source_ref
        )
        supersedes_doc_keys = _parse_supersedes_list(
            doc.get("supersedes_doc_keys")
            if doc.get("supersedes_doc_keys") is not None
            else req.supersedes_doc_keys
        )

        if doc_key is not None and str(doc_key).strip():
            validate_doc_key(str(doc_key).strip())
        if doc_version is not None and str(doc_version).strip():
            _validate_doc_version_compat(str(doc_version).strip())

        raw_bytes_payload = doc.get("raw_bytes")
        raw_bytes_b64 = doc.get("raw_bytes_b64")
        file_bytes: Optional[bytes] = None
        if isinstance(raw_bytes_payload, (bytes, bytearray)):
            file_bytes = bytes(raw_bytes_payload)
        elif isinstance(raw_bytes_payload, str) and raw_bytes_payload:
            file_bytes = raw_bytes_payload.encode("utf-8")
        elif isinstance(raw_bytes_b64, str) and raw_bytes_b64.strip():
            try:
                file_bytes = base64.b64decode(raw_bytes_b64.strip(), validate=True)
            except Exception:
                raise HTTPException(status_code=400, detail="Invalid base64 raw_bytes_b64 payload")
        if file_bytes is not None:
            validate_upload_bytes(filename, file_bytes, max_pdf_pages=_max_pdf_pages())

        doc_tags = doc.get("tags")
        if isinstance(doc_tags, str):
            doc_tags = [t.strip() for t in doc_tags.split(",") if t.strip()]
        elif not isinstance(doc_tags, list):
            doc_tags = ["document", file_type] if file_type else ["document"]

        extra_ingest = _filter_supported_kwargs(
            ingest_document_versioned,
            {
                "file_bytes": file_bytes,
                "source_id": eff_source_id,
                "scope": eff_scope,
                "doc_role": eff_doc_role,
                "initial_status": initial_status,
                "expected_parent_version": expected_parent_version,
                "created_by_username": actor["created_by_username"],
                "change_summary": str(change_summary or ""),
                "title": title,
                "folder_path": folder_path,
                "owner": owner,
                "language": language,
                "translation_source_ref": translation_source_ref,
                "supersedes_doc_keys": supersedes_doc_keys,
                "auth_method": actor["auth_method"],
                "actor_role": actor["actor_role"],
                "actor_persona": actor["actor_persona"],
            },
        )
        try:
            ver_res = await ingest_document_versioned(
                filename=filename,
                markdown_content=markdown_content,
                chunks=chunks,
                precomputed_units=precomputed_units,
                project_id=project_id,
                branch=branch,
                author=actor["author"],
                tags=doc_tags,
                doc_key=doc_key,
                doc_version=doc_version,
                base_version=base_version,
                base_branch=base_branch,
                **extra_ingest,
            )
        except ConflictError as ce:
            raise HTTPException(status_code=409, detail=str(ce))
        except QuotaExceededError as qe:
            raise HTTPException(status_code=413, detail=str(qe))
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        memories_created = ver_res["memories_created"]
        effective_markdown = ver_res.get("markdown_content") or markdown_content
        is_draft = str(ver_res.get("status") or "").lower() == "draft"
        raw_sync_graphify = (
            doc.get("sync_graphify")
            if doc.get("sync_graphify") is not None
            else req.sync_graphify
        )
        doc_meta = {
            "author": actor["created_by_username"],
            "sha256": sha256 or ver_res.get("file_sha256", ""),
            "file_type": file_type,
            "doc_key": ver_res["doc_key"],
            "doc_version": ver_res["doc_version"],
            "scope": eff_scope,
            "doc_role": eff_doc_role,
        }
        if eff_source_id:
            doc_meta["source_id"] = eff_source_id

        (
            doc_sync_enabled,
            graphify_synced,
            nodes_upserted,
            edges_upserted,
            sync_res,
        ) = _sync_document_graph_if_enabled(
            is_draft=is_draft,
            sync_graphify=raw_sync_graphify,
            project_id=project_id,
            branch=branch,
            source_id=eff_source_id,
            scope=eff_scope,
            filename=filename,
            markdown_content=effective_markdown,
            doc_meta=doc_meta,
            actor_username=actor["created_by_username"],
            base_branch=ver_res.get("base_branch") or base_branch,
            graph_delta_dict=req.graph_delta if isinstance(req.graph_delta, dict) else None,
        )
        schema_used = (
            sync_res.get("schema_name")
            or sync_res.get("schema_used")
            or ver_res.get("doc_schema")
        )

        return {
            "status": "success",
            "doc_status": ver_res.get("status"),
            "approval_status": ver_res.get("approval_status"),
            "project_id": project_id,
            "branch": branch,
            "source_id": eff_source_id,
            "scope": eff_scope,
            "doc_role": eff_doc_role,
            "created_by_username": ver_res.get("created_by_username"),
            "schema_used": schema_used,
            "db_name": sync_res.get("db_name") or ver_res.get("db_name"),
            "doc_schema": ver_res.get("doc_schema"),
            "graphify_synced": graphify_synced,
            "doc_rag_only": not doc_sync_enabled,
            "nodes_upserted": nodes_upserted,
            "edges_upserted": edges_upserted,
            "memories_created": memories_created,
            "doc_key": ver_res["doc_key"],
            "doc_version": ver_res["doc_version"],
            "parent_version": ver_res["parent_version"],
            "base_branch": ver_res["base_branch"],
            "total_units": ver_res["total_units"],
            "reused_units": ver_res["reused_units"],
            "new_units": ver_res["new_units"],
            "deleted_units": ver_res["deleted_units"],
            "audit_id": ver_res.get("audit_id"),
        }
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to push processed document.")


def _resolve_upload_folder_and_role(
    base_proj: str,
    raw_folder_path: Optional[str],
    raw_doc_role: str,
) -> Tuple[str, str, str, bool, Optional[Dict[str, Any]], bool, bool]:
    """Apply strict fixed taxonomy enforcement when the project is registered with it.

    Returns ``(eff_folder_path, eff_doc_role, doc_group, role_aligned, binding, strict_fixed, should_sync_disk)``.
    Unregistered legacy projects (no ``master_projects`` row) bypass strict taxonomy
    validation and disk sync so legacy upload tests stay backward-compatible.
    """
    from ...graphify_engine.doc_taxonomy import (
        resolve_doc_group,
        resolve_group_from_folder_path,
        sync_folder_and_role,
    )

    binding = tenant_manager.get_project_workspace_binding(base_proj)
    # Note: ensure_project_database() auto-inserts master_projects rows with DEFAULT 1
    # for strict_fixed_doc_folders even when workspace_rel_path is NULL (e.g. during
    # legacy multi-upload tests in test_dms_routes.py). Enforce strict fixed taxonomy
    # once the project is workspace-bound (or explicitly opted into strict mode).
    strict_fixed = (
        binding is not None
        and bool(binding.get("workspace_bound"))
        and int(binding.get("strict_fixed_doc_folders", 1)) == 1
    )
    should_sync_disk = binding is not None and int(binding.get("sync_uploads_to_disk", 1)) == 1

    if strict_fixed:
        try:
            canon_folder, aligned_role, doc_group, role_aligned = sync_folder_and_role(
                raw_folder_path,
                raw_doc_role,
                strict_fixed=True,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_fixed_folder", "message": str(exc)},
            )
        return canon_folder, aligned_role, doc_group, role_aligned, binding, True, should_sync_disk

    eff_folder = (raw_folder_path or "/").strip() or "/"
    doc_group = resolve_group_from_folder_path(eff_folder) or resolve_doc_group(raw_doc_role)
    return eff_folder, raw_doc_role, doc_group, False, binding, False, should_sync_disk


def _map_upload_disk_path_error(exc: Exception) -> HTTPException:
    code = getattr(exc, "code", "invalid_path")
    if code == "symlink_escape_blocked":
        return HTTPException(
            status_code=403,
            detail={"error": "symlink_escape_blocked", "message": str(exc)},
        )
    if code == "path_outside_root":
        return HTTPException(
            status_code=403,
            detail={"error": "path_outside_root", "message": str(exc)},
        )
    return HTTPException(
        status_code=400,
        detail={"error": "invalid_filename", "message": str(exc)},
    )


def _preflight_upload_disk_target(
    base_proj: str,
    folder_path: str,
    filename: str,
    should_sync_disk: bool,
) -> None:
    """Reject unsafe filenames or pre-existing symlink targets BEFORE ingesting into DB."""
    if not should_sync_disk:
        return
    from ...graphify_engine.doc_taxonomy import is_valid_fixed_folder_path
    from ...graphify_engine.workspace_guard import (
        ProjectWorkspaceNotBoundError,
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
        _validate_fixed_folder_segments,
        get_allowed_workspace_roots,
        resolve_project_safe_dir,
        sanitize_upload_filename,
    )

    if not is_valid_fixed_folder_path(folder_path):
        return
    if not get_allowed_workspace_roots():
        return
    try:
        jailed_root, _resolved_dir, _canon = resolve_project_safe_dir(
            base_proj,
            "project",
            "",
            is_admin=False,
            scope_kind="docs",
        )
    except (WorkspaceRootUnconfiguredError, ProjectWorkspaceNotBoundError):
        return
    except WorkspacePathError as exc:
        if exc.code == "not_directory":
            return
        raise _map_upload_disk_path_error(exc)

    try:
        safe_name = sanitize_upload_filename(filename)
        folder_segs = _validate_fixed_folder_segments(folder_path)
    except WorkspacePathError as exc:
        raise _map_upload_disk_path_error(exc)

    cur = jailed_root.path
    for seg in folder_segs:
        cur = cur / seg
        try:
            if cur.is_symlink():
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "symlink_escape_blocked",
                        "message": f"Symlink folder segment blocked: '{seg}'",
                    },
                )
        except HTTPException:
            raise
        except OSError:
            return
        if not cur.exists():
            return
    dest = cur / safe_name
    try:
        if dest.is_symlink():
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "symlink_escape_blocked",
                    "message": f"Destination symlink overwrite blocked: '{safe_name}'",
                },
            )
    except HTTPException:
        raise
    except OSError:
        return


async def _sync_uploaded_file_to_disk(
    base_proj: str,
    folder_path: str,
    filename: str,
    file_bytes: bytes,
    binding: Optional[Dict[str, Any]],
    should_sync_disk: bool,
) -> Tuple[bool, Optional[str], Optional[str]]:
    """Atomically write uploaded bytes inside bound docs jail (INV-UPL-03..04)."""
    if binding is None:
        return False, None, None
    if not should_sync_disk:
        return False, None, "disabled"

    from ...graphify_engine.doc_taxonomy import is_valid_fixed_folder_path
    from ...graphify_engine.workspace_guard import (
        ProjectWorkspaceNotBoundError,
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
        atomic_write_safe_file,
    )

    if not is_valid_fixed_folder_path(folder_path):
        return False, None, "non_taxonomy_folder"

    try:
        write_res = await asyncio.to_thread(
            atomic_write_safe_file,
            base_proj,
            folder_path,
            filename,
            file_bytes,
        )
        return True, str(write_res.get("disk_rel_path") or ""), "synced"
    except WorkspaceRootUnconfiguredError:
        return False, None, "workspace_root_unconfigured"
    except ProjectWorkspaceNotBoundError:
        return False, None, "project_workspace_not_bound"
    except WorkspacePathError as exc:
        raise _map_upload_disk_path_error(exc)


@router.post("/upload")
async def upload_document(
    file: UploadFile = File(...),
    project_id: str = Form("default"),
    branch: str = Form("main"),
    tags: Optional[str] = Form(""),
    author: Optional[str] = Form(None),
    doc_key: Optional[str] = Form(None),
    doc_version: Optional[str] = Form(None),
    base_version: Optional[str] = Form(None),
    base_branch: Optional[str] = Form(None),
    source_id: Optional[str] = Form(None),
    scope: str = Form("source"),
    doc_role: str = Form("general"),
    expected_parent_version: Optional[str] = Form(None),
    initial_status: Optional[str] = Form(None),
    change_summary: Optional[str] = Form(""),
    title: Optional[str] = Form(None),
    folder_path: str = Form("/"),
    owner: Optional[str] = Form(None),
    language: str = Form("en"),
    translation_source_ref: Optional[str] = Form(None),
    supersedes_doc_keys: Optional[str] = Form(None),
    ocr_engine: Optional[str] = Form(None),
    ocr_device: Optional[str] = Form(None),
    local_ai_model: Optional[str] = Form(None),
    local_ai_url: Optional[str] = Form(None),
    sync_graphify: Optional[bool] = Form(default=None),
    request: Request = None,
):
    _check_read_only()

    base_proj, eff_branch, eff_source_id, eff_scope = _parse_source_route_spec(
        project_id,
        branch=branch,
        source_id=source_id,
        scope=scope,
    )
    eff_doc_role = (doc_role or "general").strip() or "general"

    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    _enforce_initial_status_governance(request, account, base_proj, initial_status)
    actor = _extract_actor(account, fallback_author=author)

    (
        eff_folder_path,
        eff_doc_role,
        eff_doc_group,
        doc_role_aligned,
        proj_binding,
        _strict_fixed,
        should_sync_disk,
    ) = _resolve_upload_folder_and_role(base_proj, folder_path, eff_doc_role)

    if doc_key is not None and str(doc_key).strip():
        validate_doc_key(str(doc_key).strip())
    if doc_version is not None and str(doc_version).strip():
        _validate_doc_version_compat(str(doc_version).strip())

    safe_name = Path(file.filename or "uploaded_file").name
    max_mb = float(os.getenv("PB_MAX_UPLOAD_MB", "50"))
    max_bytes = int(max_mb * 1024 * 1024)

    content_len = request.headers.get("content-length") if request else None
    if content_len:
        try:
            if int(content_len) > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"Payload Too Large: Maximum allowed upload is {max_mb}MB",
                )
        except ValueError:
            pass

    try:
        chunk = await file.read(max_bytes + 1)
        if len(chunk) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Payload Too Large: Maximum allowed upload is {max_mb}MB",
            )
        file_bytes = chunk
        filename = safe_name

        validate_upload_bytes(filename, file_bytes, max_pdf_pages=_max_pdf_pages())
        _preflight_upload_disk_target(base_proj, eff_folder_path, filename, should_sync_disk)

        tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
        if "document" not in tag_list:
            tag_list.append("document")

        from ...graphify_engine.doc_versioning import (
            ConflictError,
            QuotaExceededError,
            ingest_document_versioned,
        )
        from ...utils.doc_parser import ocr_options_context

        eff_ocr_engine = (
            ocr_engine
            if ocr_engine is not None
            else (request.query_params.get("ocr_engine") if request else None)
        )
        eff_ocr_device = (
            ocr_device
            if ocr_device is not None
            else (request.query_params.get("ocr_device") if request else None)
        )
        eff_local_ai_model = (
            local_ai_model
            if local_ai_model is not None
            else (request.query_params.get("local_ai_model") if request else None)
        )
        eff_local_ai_url = (
            local_ai_url
            if local_ai_url is not None
            else (request.query_params.get("local_ai_url") if request else None)
        )
        ocr_options: Dict[str, Any] = {}
        if eff_ocr_engine is not None:
            ocr_options["engine"] = eff_ocr_engine
        if eff_ocr_device is not None:
            ocr_options["device"] = eff_ocr_device
        if eff_local_ai_model is not None:
            ocr_options["local_ai_model"] = eff_local_ai_model
        if eff_local_ai_url is not None:
            ocr_options["local_ai_url"] = eff_local_ai_url

        parsed_supersedes = _parse_supersedes_list(supersedes_doc_keys)

        try:
            extra_ingest = _filter_supported_kwargs(
                ingest_document_versioned,
                {
                    "source_id": eff_source_id,
                    "scope": eff_scope,
                    "doc_role": eff_doc_role,
                    "initial_status": initial_status,
                    "expected_parent_version": expected_parent_version,
                    "created_by_username": actor["created_by_username"],
                    "change_summary": str(change_summary or ""),
                    "title": title,
                    "folder_path": eff_folder_path,
                    "owner": owner,
                    "language": (language or "en").strip() or "en",
                    "translation_source_ref": translation_source_ref,
                    "supersedes_doc_keys": parsed_supersedes,
                    "auth_method": actor["auth_method"],
                    "actor_role": actor["actor_role"],
                    "actor_persona": actor["actor_persona"],
                },
            )
            with ocr_options_context(ocr_options or None):
                ver_res = await ingest_document_versioned(
                    filename=filename,
                    file_bytes=file_bytes,
                    project_id=base_proj,
                    branch=eff_branch,
                    author=actor["author"],
                    tags=tag_list,
                    doc_key=doc_key,
                    doc_version=doc_version,
                    base_version=base_version,
                    base_branch=base_branch,
                    **extra_ingest,
                )
        except ConflictError as ce:
            raise HTTPException(status_code=409, detail=str(ce))
        except QuotaExceededError as qe:
            raise HTTPException(status_code=413, detail=str(qe))
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        markdown_content = ver_res.get("markdown_content", "")
        if not markdown_content.strip():
            raise HTTPException(
                status_code=400,
                detail="Document content is empty or could not be parsed.",
            )

        is_draft = str(ver_res.get("status") or "").lower() == "draft"
        meta: Dict[str, Any] = {
            "source": "upload",
            "filename": filename,
            "size": len(file_bytes),
            "project_id": base_proj,
            "branch": eff_branch,
            "doc_key": ver_res["doc_key"],
            "doc_version": ver_res["doc_version"],
            "scope": eff_scope,
            "doc_role": eff_doc_role,
            "author": actor["created_by_username"],
        }
        if eff_source_id:
            meta["source_id"] = eff_source_id

        # 2. Extract and sync document graph ONLY when document is active AND graphify sync is enabled
        (
            doc_sync_enabled,
            graphify_synced,
            nodes_upserted,
            edges_upserted,
            sync_res,
        ) = _sync_document_graph_if_enabled(
            is_draft=is_draft,
            sync_graphify=sync_graphify,
            project_id=base_proj,
            branch=eff_branch,
            source_id=eff_source_id,
            scope=eff_scope,
            filename=filename,
            markdown_content=markdown_content,
            doc_meta=meta,
            actor_username=actor["created_by_username"],
            base_branch=ver_res.get("base_branch") or base_branch,
        )

        disk_synced, disk_rel_path, disk_sync_reason = await _sync_uploaded_file_to_disk(
            base_proj,
            eff_folder_path,
            filename,
            file_bytes,
            proj_binding,
            should_sync_disk,
        )

        memory_ids = ver_res.get("memory_ids") or []
        doc_schema = ver_res.get("doc_schema")
        schema_used = (
            sync_res.get("schema_name")
            or sync_res.get("schema_used")
            or doc_schema
        )
        return {
            "status": "success",
            "doc_status": ver_res.get("status"),
            "approval_status": ver_res.get("approval_status"),
            "filename": filename,
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": eff_source_id,
            "scope": eff_scope,
            "doc_role": eff_doc_role,
            "doc_group": eff_doc_group,
            "folder_path": eff_folder_path,
            "doc_role_aligned": doc_role_aligned,
            "disk_synced": disk_synced,
            "disk_rel_path": disk_rel_path,
            "disk_sync_reason": disk_sync_reason,
            "created_by_username": ver_res.get("created_by_username"),
            "raw_blob_path": ver_res.get("raw_blob_path"),
            "schema_used": schema_used,
            "db_name": sync_res.get("db_name") or ver_res.get("db_name"),
            "doc_schema": doc_schema,
            "memory_id": memory_ids[0] if memory_ids else None,
            "tags": tag_list,
            "graphify_synced": graphify_synced,
            "doc_rag_only": not doc_sync_enabled,
            "nodes_upserted": nodes_upserted,
            "edges_upserted": edges_upserted,
            "doc_key": ver_res["doc_key"],
            "doc_version": ver_res["doc_version"],
            "parent_version": ver_res["parent_version"],
            "total_units": ver_res["total_units"],
            "reused_units": ver_res["reused_units"],
            "new_units": ver_res["new_units"],
            "deleted_units": ver_res["deleted_units"],
            "audit_id": ver_res.get("audit_id"),
        }
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to upload and parse document.")


@router.post("/upload-batch")
async def upload_batch(
    files: List[UploadFile] = File(...),
    project_id: str = Form("default"),
    branch: str = Form("main"),
    source_id: Optional[str] = Form(None),
    scope: str = Form("source"),
    doc_role: str = Form("general"),
    folder_path: str = Form("/"),
    initial_status: Optional[str] = Form(None),
    relative_paths: Optional[str] = Form(None),
    preserve_subfolders: bool = Form(True),
    request: Request = None,
):
    _check_read_only()
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required.")

    base_proj, eff_branch, eff_source_id, eff_scope = _parse_source_route_spec(
        project_id,
        branch=branch,
        source_id=source_id,
        scope=scope,
    )
    eff_doc_role = (doc_role or "general").strip() or "general"

    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    _enforce_initial_status_governance(request, account, base_proj, initial_status)
    actor = _extract_actor(account)

    (
        eff_folder_path,
        eff_doc_role,
        eff_doc_group,
        doc_role_aligned,
        proj_binding,
        strict_fixed,
        should_sync_disk,
    ) = _resolve_upload_folder_and_role(base_proj, folder_path, eff_doc_role)

    max_mb = float(os.getenv("PB_MAX_UPLOAD_MB", "50"))
    max_bytes = int(max_mb * 1024 * 1024)

    parsed_rel_paths: Optional[List[Optional[str]]] = None
    if relative_paths and relative_paths.strip():
        try:
            raw_list = json.loads(relative_paths)
            if isinstance(raw_list, list):
                parsed_rel_paths = [
                    str(x) if x is not None else None for x in raw_list
                ]
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid relative_paths JSON payload")

    try:
        from ...graphify_engine.doc_versioning import (
            ConflictError,
            QuotaExceededError,
            upload_batch_documents,
        )

        file_tuples: List[Tuple[str, bytes]] = []
        payload_lookup: Dict[str, Tuple[str, str, bytes]] = {}
        for idx, uf in enumerate(files):
            safe_name = Path(uf.filename or "uploaded_file").name
            data = await uf.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"Payload Too Large: '{safe_name}' exceeds {max_mb}MB limit",
                )
            rel_hint = ""
            if parsed_rel_paths is not None and idx < len(parsed_rel_paths) and parsed_rel_paths[idx]:
                rel_hint = str(parsed_rel_paths[idx]).replace("\\", "/").strip().lstrip("/")
            if safe_name.lower().endswith(".zip"):
                # Explicitly enforce ZIP bomb / Zip Slip / symlink guard -> HTTP 400
                entry_names = validate_zip_archive(data)
                if should_sync_disk:
                    import io as _io
                    import zipfile as _zipfile

                    with _zipfile.ZipFile(_io.BytesIO(data)) as _zf:
                        for _ename in entry_names:
                            _info = _zf.getinfo(_ename)
                            if _info.is_dir():
                                continue
                            _bname = Path(_ename).name
                            if _bname.startswith(".") or _bname.startswith("__MACOSX"):
                                continue
                            _sub = Path(_ename).parent.as_posix()
                            _target_fp = eff_folder_path
                            if preserve_subfolders and _sub and _sub != ".":
                                _target_fp = (
                                    f"/{_sub}" if eff_folder_path == "/" else f"{eff_folder_path}/{_sub}"
                                )
                            if strict_fixed:
                                from ...graphify_engine.doc_taxonomy import validate_fixed_folder_path

                                try:
                                    _target_fp = validate_fixed_folder_path(_target_fp, strict=True)
                                except ValueError as _ve:
                                    raise HTTPException(
                                        status_code=400,
                                        detail={"error": "invalid_fixed_folder", "message": str(_ve)},
                                    )
                            _preflight_upload_disk_target(base_proj, _target_fp, _bname, should_sync_disk)
                            payload_lookup[_ename] = (_bname, _target_fp, _zf.read(_info))
            else:
                _clean_name = Path(rel_hint or safe_name).name
                _sub = Path(rel_hint).parent.as_posix() if (rel_hint and "/" in rel_hint) else ""
                _target_fp = eff_folder_path
                if preserve_subfolders and _sub and _sub != ".":
                    _target_fp = (
                        f"/{_sub}" if eff_folder_path == "/" else f"{eff_folder_path}/{_sub}"
                    )
                if strict_fixed:
                    from ...graphify_engine.doc_taxonomy import validate_fixed_folder_path

                    try:
                        _target_fp = validate_fixed_folder_path(_target_fp, strict=True)
                    except ValueError as _ve:
                        raise HTTPException(
                            status_code=400,
                            detail={"error": "invalid_fixed_folder", "message": str(_ve)},
                        )
                _preflight_upload_disk_target(base_proj, _target_fp, _clean_name, should_sync_disk)
                payload_lookup[rel_hint or _clean_name] = (_clean_name, _target_fp, data)
            file_tuples.append((safe_name, data))

        try:
            res = await upload_batch_documents(
                files=file_tuples,
                project_id=base_proj,
                branch=eff_branch,
                source_id=eff_source_id,
                scope=eff_scope,
                doc_role=eff_doc_role,
                folder_path=eff_folder_path,
                initial_status=initial_status,
                actor_username=actor["created_by_username"],
                auth_method=actor["auth_method"],
                relative_paths=parsed_rel_paths,
                preserve_subfolders=preserve_subfolders,
            )
        except ConflictError as ce:
            raise HTTPException(status_code=409, detail=str(ce))
        except QuotaExceededError as qe:
            raise HTTPException(status_code=413, detail=str(qe))
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        disk_synced_count = 0
        disk_sync_skipped_count = 0
        batch_disk_reason: Optional[str] = None
        if proj_binding is not None:
            if not should_sync_disk:
                batch_disk_reason = "disabled"
        uploaded_out: List[Dict[str, Any]] = []
        for raw_item in res.get("uploaded") or []:
            item = dict(raw_item)
            lookup_key = str(item.get("filename") or "").replace("\\", "/").strip().lstrip("/")
            matched = payload_lookup.get(lookup_key)
            if matched is None:
                matched = payload_lookup.get(Path(lookup_key).name)
            item_folder = str(item.get("folder_path") or (matched[1] if matched else eff_folder_path))
            if matched is not None and proj_binding is not None:
                d_synced, d_rel, d_reason = await _sync_uploaded_file_to_disk(
                    base_proj,
                    item_folder,
                    matched[0],
                    matched[2],
                    proj_binding,
                    should_sync_disk,
                )
            else:
                d_synced, d_rel, d_reason = False, None, (
                    "disabled" if (proj_binding is not None and not should_sync_disk) else None
                )
            item["disk_synced"] = d_synced
            item["disk_rel_path"] = d_rel
            item["disk_sync_reason"] = d_reason
            if d_synced:
                disk_synced_count += 1
            else:
                disk_sync_skipped_count += 1
                if batch_disk_reason is None and d_reason is not None:
                    batch_disk_reason = d_reason
            uploaded_out.append(item)

        if disk_synced_count > 0 and batch_disk_reason is None:
            batch_disk_reason = "synced"

        payload = {
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": eff_source_id,
            "scope": eff_scope,
            "folder_path": eff_folder_path,
            "doc_role": eff_doc_role,
            "doc_group": eff_doc_group,
            "doc_role_aligned": doc_role_aligned,
            "disk_synced_count": disk_synced_count,
            "disk_sync_skipped_count": disk_sync_skipped_count,
            "disk_sync_reason": batch_disk_reason,
            **res,
            "uploaded": uploaded_out,
        }
        batch_errors = res.get("errors") or []
        batch_skipped = res.get("skipped_unchanged") or []
        if len(uploaded_out) == 0 and len(batch_skipped) == 0 and len(batch_errors) > 0:
            first_err = batch_errors[0]
            first_msg = (
                str(first_err.get("error") or "")
                if isinstance(first_err, dict)
                else str(first_err or "")
            ) or "All files in batch failed validation."
            payload["status"] = "failed"
            payload["detail"] = first_msg
            return JSONResponse(status_code=400, content=payload)
        return payload
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to process batch upload.")


# =====================================================================
# Taxonomy, Workspace Guard Helpers & Dual Folder Routes (Track A)
# =====================================================================

_WIN_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_OPAQUE_ROOT_PREFIX_RE = re.compile(r"^(primary|extra_\d+):(.*)$")
_MAX_BROWSE_DOC_COUNT_SCAN = 500
_MAX_SCAN_DOCS_CAP = 10000


def _get_max_scan_docs_cap() -> int:
    raw = pb_getenv("PB_MAX_SCAN_DOCS_CAP")
    try:
        val = (
            int(str(raw).strip())
            if raw is not None and str(raw).strip() != ""
            else _MAX_SCAN_DOCS_CAP
        )
    except (TypeError, ValueError):
        val = _MAX_SCAN_DOCS_CAP
    return max(100, min(100000, val))


def _get_default_preview_max_files() -> int:
    cap = _get_max_scan_docs_cap()
    raw = pb_getenv("PB_DEFAULT_PREVIEW_MAX_FILES")
    try:
        val = int(str(raw).strip()) if raw is not None and str(raw).strip() != "" else cap
    except (TypeError, ValueError):
        val = cap
    return max(1, min(cap, val))

_FOLDER_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".svn",
        ".hg",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        "bin",
        "obj",
        ".projectbrain",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".next",
        ".nuxt",
        "target",
        "coverage",
    }
)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _parse_csv_param(raw: Optional[str]) -> Optional[List[str]]:
    if raw is None or not str(raw).strip():
        return None
    items = [part.strip() for part in str(raw).split(",") if part.strip()]
    return items or None


def _require_any_capability(
    request: Optional[Request],
    capabilities: Sequence[str],
    *,
    min_role: str = "reader",
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Require auth/role/project scope plus at least one of ``capabilities``."""
    account = _require_capability(
        request,
        min_role=min_role,
        capability=None,
        project_id=project_id,
        source_id=source_id,
    )
    if account is None:
        return None
    eff_role = str(
        account.get("effective_project_role") or account.get("role") or "reader"
    ).strip().lower()
    raw_caps = account.get("effective_project_capabilities")
    if raw_caps is None:
        raw_caps = account.get("capabilities") or ()
    eff_caps = set(raw_caps)
    membership_role = str(account.get("project_membership_role") or "").strip().lower()
    if any(
        (cap in eff_caps) or (eff_role == "admin" and cap != "portal:only")
        for cap in capabilities
    ):
        return account
    joined = " or ".join(capabilities)
    reason = (
        f"{membership_role}_restricted"
        if membership_role in ("kb_reader", "doc_reader")
        else "missing_capability"
    )
    detail = f"Permission denied: Missing required capability ({joined})."
    _record_capability_denial(
        account,
        request,
        project_id=project_id,
        source_id=source_id,
        reason=reason,
        detail=detail,
    )
    raise HTTPException(status_code=403, detail=detail)


def _require_all_capabilities(
    request: Optional[Request],
    capabilities: Sequence[str],
    *,
    min_role: str = "collaborator",
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Require auth/role/project scope plus every capability in ``capabilities``."""
    account = _require_capability(
        request,
        min_role=min_role,
        capability=None,
        project_id=project_id,
        source_id=source_id,
    )
    if account is None:
        return None
    eff_role = str(
        account.get("effective_project_role") or account.get("role") or "reader"
    ).strip().lower()
    raw_caps = account.get("effective_project_capabilities")
    if raw_caps is None:
        raw_caps = account.get("capabilities") or ()
    eff_caps = set(raw_caps)
    membership_role = str(account.get("project_membership_role") or "").strip().lower()
    missing = [
        cap
        for cap in capabilities
        if not ((cap in eff_caps) or (eff_role == "admin" and cap != "portal:only"))
    ]
    if not missing:
        return account
    joined = ", ".join(missing)
    reason = (
        f"{membership_role}_restricted"
        if membership_role in ("kb_reader", "doc_reader")
        else "missing_capability"
    )
    detail = f"Permission denied: Missing required capability ({joined})."
    _record_capability_denial(
        account,
        request,
        project_id=project_id,
        source_id=source_id,
        reason=reason,
        detail=detail,
    )
    raise HTTPException(status_code=403, detail=detail)


def _parse_import_limits() -> Tuple[int, int, int, float]:
    """Return ``(max_file_bytes, max_import_files, max_total_bytes, max_total_mb)``."""
    from ...graphify_engine.doc_build_runner import (
        _get_max_import_total_mb_cap,
        get_max_scan_docs_cap,
    )

    try:
        max_mb = float(pb_getenv("PB_MAX_UPLOAD_MB", "50"))
    except (TypeError, ValueError):
        max_mb = 50.0
    max_mb = min(500.0, max_mb)
    max_file_bytes = max(1, int(max_mb * 1024 * 1024))

    try:
        max_import_files = int(pb_getenv("PB_MAX_IMPORT_FILES", "200"))
    except (TypeError, ValueError):
        max_import_files = 200
    max_import_files = max(1, min(max(10000, get_max_scan_docs_cap()), max_import_files))

    max_total_mb_cap = _get_max_import_total_mb_cap()
    try:
        max_total_mb = float(pb_getenv("PB_MAX_IMPORT_TOTAL_MB", "100"))
    except (TypeError, ValueError):
        max_total_mb = 100.0
    if max_total_mb <= 0:
        max_total_mb = 100.0
    max_total_mb = min(max_total_mb_cap, max_total_mb)
    max_total_bytes = max(1, int(max_total_mb * 1024 * 1024))
    return max_file_bytes, max_import_files, max_total_bytes, max_total_mb


def _normalize_candidate_rel(raw_rel: str) -> str:
    """Collapse redundant ``.`` and empty path segments without hiding ``..`` or roots."""
    rel_clean = raw_rel.replace("\\", "/").strip()
    if (
        not rel_clean
        or rel_clean.startswith("/")
        or _WIN_DRIVE_PREFIX_RE.match(rel_clean)
    ):
        return rel_clean
    parts = [p for p in rel_clean.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return rel_clean
    return "/".join(parts)


def _map_workspace_or_folder_error(exc: Exception, *, is_admin: bool = True) -> HTTPException:
    from ...graphify_engine.doc_folders import (
        FolderConflictError,
        FolderNotFoundError,
        FolderValidationError,
    )
    from ...graphify_engine.workspace_guard import (
        ProjectWorkspaceNotBoundError,
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
    )

    # INV-JAIL-01: 503 workspace_root_unconfigured ALWAYS precedes 403 binding/escape checks.
    if isinstance(exc, WorkspaceRootUnconfiguredError):
        return HTTPException(
            status_code=503,
            detail={
                "error": "workspace_root_unconfigured",
                "message": str(exc) or "PB_PROJECT_WORKSPACE_ROOT is not configured on this server.",
            },
        )
    if isinstance(exc, ProjectWorkspaceNotBoundError):
        return HTTPException(
            status_code=403,
            detail={
                "error": "project_workspace_not_bound",
                "message": str(exc) or "Project workspace is not bound.",
            },
        )
    if isinstance(exc, WorkspacePathError):
        status = (
            403
            if exc.code in ("symlink_escape_blocked", "path_outside_root", "project_workspace_not_bound")
            or (exc.code == "unknown_root" and not is_admin)
            else 400
        )
        return HTTPException(
            status_code=status,
            detail={"error": exc.code, "message": str(exc)},
        )
    if isinstance(exc, FolderValidationError):
        return HTTPException(
            status_code=400,
            detail={"error": exc.code, "message": str(exc)},
        )
    if isinstance(exc, FolderNotFoundError):
        return HTTPException(
            status_code=404,
            detail={"error": exc.code, "message": str(exc)},
        )
    if isinstance(exc, FolderConflictError):
        return HTTPException(
            status_code=409,
            detail={"error": exc.code, "message": str(exc)},
        )
    return HTTPException(
        status_code=400,
        detail={"error": "invalid_request", "message": str(exc)},
    )


def _is_blocked_dir_name(name: str) -> bool:
    from ...graphify_engine.workspace_guard import (
        ALL_IGNORED_DIRS,
        _BLOCKED_DIRECT_SEGMENTS,
        _HIDDEN_SENSITIVE_DIRS,
        is_sensitive_filename,
    )

    lower = name.lower()
    if name.startswith(".") or lower.startswith(".env"):
        return True
    if name in _FOLDER_SKIP_DIRS or lower in _FOLDER_SKIP_DIRS:
        return True
    if name in ALL_IGNORED_DIRS or lower in {d.lower() for d in ALL_IGNORED_DIRS}:
        return True
    if lower in _HIDDEN_SENSITIVE_DIRS or lower in _BLOCKED_DIRECT_SEGMENTS:
        return True
    if is_sensitive_filename(name):
        return True
    return False


def _validate_doc_rel_segments(rel_path: str) -> None:
    """Reject hidden, ignored, or sensitive directory segments below workspace root."""
    from ...graphify_engine.workspace_guard import WorkspacePathError

    if not rel_path or rel_path == ".":
        return
    for seg in rel_path.replace("\\", "/").split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            raise WorkspacePathError(
                "Parent directory traversal ('..') is not allowed",
                code="invalid_path",
            )
        if _is_blocked_dir_name(seg):
            raise WorkspacePathError(
                f"Access to restricted directory '{seg}' is not allowed",
                code="invalid_path",
            )


def _format_legacy_opaque_folder(root: Any, resolved_dir: Path) -> Tuple[str, str]:
    """Return ``(opaque_folder_token, rel_posix)`` without leaking raw OS paths."""
    rel = resolved_dir.relative_to(root.path).as_posix()
    rel_clean = "" if rel == "." else rel
    token = rel_clean or "."
    if not getattr(root, "is_primary", False):
        token = f"{root.root_id}:{token}"
    return token, rel_clean


def _resolve_safe_existing_folder_with_root(
    raw_folder_path: str,
    *,
    project_id: Optional[str] = None,
    is_admin: bool = True,
) -> Tuple[Any, Path]:
    """Fail-closed directory resolver enforcing ``workspace_guard`` root allowlist & project jail."""
    from ...graphify_engine.workspace_guard import (
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
        _is_forbidden_system_path,
        get_allowed_workspace_roots,
        get_project_scoped_roots,
        resolve_project_safe_dir,
        resolve_safe_dir,
    )

    # INV-JAIL-01: check global roots (503) before any path or project binding check (403).
    roots = get_allowed_workspace_roots()
    if not roots:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "workspace_root_unconfigured",
                "message": "PB_PROJECT_WORKSPACE_ROOT is not configured on this server.",
            },
        )

    jailed_roots: List[Any] = roots
    if not is_admin:
        try:
            jailed_roots = get_project_scoped_roots(
                project_id or "",
                is_admin=False,
                scope_kind="docs",
            )
        except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
            raise _map_workspace_or_folder_error(exc, is_admin=False)

    p_str = str(raw_folder_path or "")
    if not p_str.strip() or _has_control_chars(p_str):
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": "folder_path is required and must be valid."},
        )
    p_clean = p_str.strip()
    norm_slashes = p_clean.replace("\\", "/")
    if ".." in norm_slashes.split("/") or ".." in Path(p_clean).parts:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": "Path traversal ('..') is not allowed in folder_path."},
        )

    if not is_admin and norm_slashes.startswith("project:"):
        tok_rel = norm_slashes[len("project:") :]
        try:
            root, resolved, _canon = resolve_project_safe_dir(
                project_id or "",
                "project",
                "" if tok_rel in ("", ".") else tok_rel,
                is_admin=False,
                scope_kind="docs",
            )
            canon_rel = resolved.relative_to(root.path).as_posix()
            _validate_doc_rel_segments("" if canon_rel == "." else canon_rel)
            return root, resolved
        except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
            raise _map_workspace_or_folder_error(exc, is_admin=False)

    # Support opaque round-trip token ("primary:sub" / "extra_1:sub") returned by hardened /folder-scan.
    opaque_match = _OPAQUE_ROOT_PREFIX_RE.fullmatch(norm_slashes)
    if opaque_match:
        tok_root_id, tok_rel = opaque_match.group(1), opaque_match.group(2)
        try:
            if not is_admin:
                root, resolved, _canon = resolve_project_safe_dir(
                    project_id or "",
                    tok_root_id,
                    "" if tok_rel in ("", ".") else tok_rel,
                    is_admin=False,
                    scope_kind="docs",
                )
            else:
                root, resolved = resolve_safe_dir(tok_root_id, "" if tok_rel in ("", ".") else tok_rel)
            canon_rel = resolved.relative_to(root.path).as_posix()
            _validate_doc_rel_segments("" if canon_rel == "." else canon_rel)
            return root, resolved
        except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
            raise _map_workspace_or_folder_error(exc, is_admin=is_admin)

    if _WIN_DRIVE_PREFIX_RE.match(norm_slashes) and os.name != "nt":
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": "Drive-qualified paths are not allowed."},
        )

    raw_path = Path(p_clean)
    try:
        if raw_path.is_absolute():
            cand = raw_path.expanduser()
            # Walk up segment-by-segment until hitting an allowed (or jailed) root, checking
            # symlinks strictly below the root (never falsely failing on OS prefixes
            # like /var -> /private/var, while blocking outside_link -> root).
            rel_parts: List[str] = []
            cur = cand
            found_root = None
            while True:
                if cur.is_symlink():
                    raise WorkspacePathError(
                        f"Symlink path segment blocked: '{cur.name}'",
                        code="symlink_escape_blocked",
                    )
                try:
                    cur_res = cur.resolve(strict=False)
                except (OSError, RuntimeError) as exc:
                    raise WorkspacePathError(
                        "Unable to resolve requested folder_path",
                        code="invalid_path",
                    ) from exc
                for candidate_root in jailed_roots:
                    if cur_res == candidate_root.path:
                        found_root = candidate_root
                        break
                if found_root is not None:
                    break
                if cur == cur.parent:
                    break
                rel_parts.append(cur.name)
                cur = cur.parent

            if found_root is None:
                raise WorkspacePathError(
                    "Requested folder path is outside configured workspace roots.",
                    code="path_outside_root",
                )
            rel_str = "/".join(reversed(rel_parts))
            if not is_admin:
                root, resolved, _canon = resolve_project_safe_dir(
                    project_id or "",
                    "project",
                    rel_str,
                    is_admin=False,
                    scope_kind="docs",
                )
            else:
                root, resolved = resolve_safe_dir(found_root.root_id, rel_str)
        else:
            rel_str = "" if norm_slashes in ("", ".") else norm_slashes
            if not is_admin:
                root, resolved, _canon = resolve_project_safe_dir(
                    project_id or "",
                    "project",
                    rel_str,
                    is_admin=False,
                    scope_kind="docs",
                )
            else:
                root, resolved = resolve_safe_dir(roots[0].root_id, rel_str)

        canon_rel = resolved.relative_to(root.path).as_posix()
        _validate_doc_rel_segments("" if canon_rel == "." else canon_rel)
        if _is_forbidden_system_path(resolved) or not resolved.is_relative_to(root.path):
            raise WorkspacePathError(
                "Resolved path escapes configured workspace root.",
                code="path_outside_root",
            )
        return root, resolved
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_or_folder_error(exc, is_admin=is_admin)


def _resolve_safe_existing_folder(raw_folder_path: str) -> Path:
    """Backward-compatible wrapper returning only the validated ``Path``."""
    _, resolved = _resolve_safe_existing_folder_with_root(raw_folder_path)
    return resolved


def _resolve_selected_folder_file(
    root_dir: Path,
    rel_path: str,
    *,
    workspace_root_path: Optional[Path] = None,
) -> Path:
    """Resolve a ticked relative path strictly inside ``root_dir``, blocking traversal, symlinks, and secrets."""
    from ...graphify_engine.workspace_guard import (
        WorkspacePathError,
        _is_forbidden_system_path,
        is_sensitive_filename,
    )

    if not isinstance(rel_path, str) or not rel_path.strip() or _has_control_chars(rel_path):
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": f"Invalid relative file path: '{rel_path}'"},
        )
    rel_clean = rel_path.replace("\\", "/").strip()
    if (
        rel_clean.startswith("/")
        or _WIN_DRIVE_PREFIX_RE.match(rel_clean)
    ):
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": f"Absolute relative file path is not allowed: '{rel_path}'"},
        )

    parts = [p for p in rel_clean.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": f"Path traversal blocked for '{rel_path}'"},
        )

    # Reject blocked dotdirs / ignored dirs / sensitive filenames in every segment.
    for seg in parts[:-1]:
        if _is_blocked_dir_name(seg):
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_path", "message": f"Restricted directory segment blocked: '{seg}'"},
            )
    leaf = parts[-1]
    if leaf.startswith(".") or is_sensitive_filename(leaf):
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": f"Sensitive or hidden file blocked: '{leaf}'"},
        )

    curr = root_dir
    for part in parts:
        curr = curr / part
        try:
            if curr.is_symlink():
                raise WorkspacePathError(
                    f"Symlinks are not permitted: '{rel_path}'",
                    code="symlink_escape_blocked",
                )
        except WorkspacePathError as exc:
            raise _map_workspace_or_folder_error(exc)
        except OSError as exc:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_path", "message": f"Unable to inspect path: '{rel_path}'"},
            ) from exc

    try:
        resolved = curr.resolve(strict=True)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail={"error": "file_not_found", "message": f"Selected file does not exist: '{rel_path}'"},
        )
    except (OSError, RuntimeError):
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": f"Unable to resolve file path: '{rel_path}'"},
        )

    if (
        not resolved.is_relative_to(root_dir)
        or (workspace_root_path is not None and not resolved.is_relative_to(workspace_root_path))
        or _is_forbidden_system_path(resolved)
    ):
        raise HTTPException(
            status_code=403,
            detail={"error": "path_outside_root", "message": f"Path escapes selected folder: '{rel_path}'"},
        )
    if not resolved.is_file():
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": f"Selected path is not a regular file: '{rel_path}'"},
        )
    if resolved.name.startswith(".") or is_sensitive_filename(resolved.name):
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_path", "message": f"Sensitive or hidden file blocked: '{resolved.name}'"},
        )
    return resolved


def _read_file_bytes_nofollow(
    file_path: Path,
    max_bytes: int,
    *,
    total_budget_remaining: Optional[int] = None,
    total_budget_label: str = "100 MB",
) -> bytes:
    """Read file bytes with ``O_NOFOLLOW | O_NONBLOCK`` and bounded length to prevent TOCTOU races."""
    from ...graphify_engine.workspace_guard import WorkspacePathError

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(str(file_path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise WorkspacePathError(
                f"Symlink file blocked: '{file_path.name}'",
                code="symlink_escape_blocked",
            ) from exc
        if exc.errno == errno.ENOENT:
            raise HTTPException(
                status_code=404,
                detail={"error": "file_not_found", "message": f"Selected file does not exist: '{file_path.name}'"},
            ) from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise WorkspacePathError(
                f"Target path is not a regular file: '{file_path.name}'",
                code="invalid_path",
            )
        if st.st_size > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Payload Too Large: '{file_path.name}' exceeds allowed limit",
            )
        if total_budget_remaining is not None and st.st_size > total_budget_remaining:
            raise HTTPException(
                status_code=413,
                detail={
                    "error": "import_total_bytes_exceeded",
                    "message": f"Total import size exceeds allowed budget ({total_budget_label}).",
                },
            )
        eff_cap = max_bytes if total_budget_remaining is None else min(max_bytes, total_budget_remaining)
        chunks: List[bytes] = []
        remaining = eff_cap + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Payload Too Large: '{file_path.name}' exceeds allowed limit",
            )
        if total_budget_remaining is not None and len(data) > total_budget_remaining:
            raise HTTPException(
                status_code=413,
                detail={
                    "error": "import_total_bytes_exceeded",
                    "message": f"Total import size exceeds allowed budget ({total_budget_label}).",
                },
            )
        return data
    finally:
        os.close(fd)


def _sha256_file_nofollow(file_path: Path, max_bytes: int) -> Optional[str]:
    """Stream SHA-256 of a regular non-symlink file, returning ``None`` if oversized/unreadable."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(str(file_path), flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None
    finally:
        os.close(fd)


def _count_immediate_supported_docs(dir_path: Path, root_path: Path) -> int:
    """Fast single-level count of safe supported documents in ``dir_path``."""
    from ...graphify_engine.workspace_guard import is_sensitive_filename

    count = 0
    inspected = 0
    try:
        with os.scandir(dir_path) as it:
            for entry in it:
                if inspected >= _MAX_BROWSE_DOC_COUNT_SCAN:
                    break
                inspected += 1
                try:
                    if entry.is_symlink():
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    name = entry.name
                    if name.startswith(".") or is_sensitive_filename(name):
                        continue
                    if Path(name).suffix.lower() not in ALLOWED_UPLOAD_EXTENSIONS:
                        continue
                    resolved = Path(entry.path).resolve(strict=True)
                    if not resolved.is_relative_to(root_path):
                        continue
                    count += 1
                except OSError:
                    continue
    except OSError:
        return 0
    return count


def _load_project_folder_mapping(project_id: Optional[str]) -> Dict[str, str]:
    """Best-effort lookup of saved custom ``folder_mapping`` for ``project_id``."""
    proj = str(project_id or "").strip()
    if not proj:
        return {}
    try:
        from ...graphify_engine.workspace_guard import get_project_workspace_binding

        binding = get_project_workspace_binding(proj)
        if not isinstance(binding, dict):
            return {}
        raw_fm = binding.get("folder_mapping")
        if isinstance(raw_fm, dict):
            return {
                str(k): str(v)
                for k, v in raw_fm.items()
                if isinstance(k, str) and isinstance(v, str)
            }
    except Exception:
        pass
    return {}


def _browse_workspace_docs(
    *,
    root_id: str,
    rel_path: str,
    project_id: str,
    branch: str,
    include_files: bool,
    max_entries: int,
    is_admin: bool = False,
) -> Dict[str, Any]:
    from ...graphify_engine.workspace_guard import (
        _is_forbidden_system_path,
        browse_project_directory,
        is_sensitive_filename,
        resolve_project_safe_dir,
    )

    root, target_dir, _canon_root_rel = resolve_project_safe_dir(
        project_id,
        root_id,
        rel_path,
        is_admin=is_admin,
        scope_kind="docs",
    )
    canon_rel = target_dir.relative_to(root.path).as_posix()
    _validate_doc_rel_segments("" if canon_rel == "." else canon_rel)

    res = browse_project_directory(
        project_id=project_id,
        root_id=root_id,
        rel_path=rel_path,
        branch=branch,
        max_entries=max_entries,
        is_admin=is_admin,
        scope_kind="docs",
    )

    enriched_dirs: List[Dict[str, Any]] = []
    for entry in res.get("entries") or []:
        child_rel = str(entry.get("rel_path") or "")
        doc_count = 0
        if child_rel:
            try:
                _, child_path, _ = resolve_project_safe_dir(
                    project_id,
                    root.root_id,
                    child_rel,
                    is_admin=is_admin,
                    scope_kind="docs",
                )
                if not _is_forbidden_system_path(child_path):
                    doc_count = _count_immediate_supported_docs(child_path, root.path)
            except Exception:
                doc_count = 0
        enriched_dirs.append({**entry, "supported_doc_count": doc_count})

    files_out: List[Dict[str, Any]] = []
    if include_files:
        from ...graphify_engine.doc_taxonomy import auto_classify_document

        folder_mapping = _load_project_folder_mapping(project_id)
        candidates: List[Tuple[str, Path, int]] = []
        try:
            with os.scandir(target_dir) as it:
                for entry in it:
                    try:
                        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                            continue
                        name = entry.name
                        if name.startswith(".") or is_sensitive_filename(name):
                            continue
                        resolved_f = Path(entry.path).resolve(strict=True)
                        if (
                            not resolved_f.is_relative_to(root.path)
                            or _is_forbidden_system_path(resolved_f)
                        ):
                            continue
                        st = resolved_f.stat()
                        candidates.append((name, resolved_f, st.st_size))
                    except OSError:
                        continue
        except OSError:
            candidates = []

        candidates.sort(key=lambda item: item[0].lower())
        for name, resolved_f, size_bytes in candidates[:max_entries]:
            rel_f = resolved_f.relative_to(root.path).as_posix()
            ext = resolved_f.suffix.lower()
            cls = auto_classify_document(
                rel_f,
                name,
                custom_folder_mappings=folder_mapping,
            )
            files_out.append(
                {
                    "name": name,
                    "filename": name,
                    "rel_path": rel_f,
                    "ext": ext or "(none)",
                    "size_bytes": size_bytes,
                    "supported": ext in ALLOWED_UPLOAD_EXTENSIONS,
                    "suggested_doc_group": cls["suggested_doc_group"],
                    "suggested_doc_role": cls["suggested_doc_role"],
                }
            )

    return {
        "root_id": res["root_id"],
        "root_label": res["root_label"],
        "rel_path": res["rel_path"],
        "parent_rel_path": res["parent_rel_path"],
        "breadcrumbs": res["breadcrumbs"],
        "directories": enriched_dirs,
        "entries": enriched_dirs,
        "files": files_out,
        "truncated": bool(res.get("truncated")),
        "git_info": res.get("git_info") or {},
    }


def _load_existing_active_hashes(
    project_id: str,
    branch: str,
    source_id: Optional[str],
) -> Dict[str, str]:
    """Load ``{doc_key: file_sha256}`` for active docs on the target tenant/branch."""
    from ...core.db import db, ensure_doc_versioning_tables
    from ...core.tenant_manager import tenant_context

    eff_src = (
        source_id
        if source_id in ("__default__", "__shared__")
        else (source_id or "__default__")
    )
    ctx_src = None if eff_src == "__default__" else eff_src
    if (
        eff_src not in ("__default__", "__shared__")
        and is_multi_db_enabled()
        and not tenant_manager.has_branch(project_id, branch, source_id=ctx_src)
    ):
        return {}
    ensure_doc_versioning_tables()
    with tenant_context(project_id, branch, source_id=ctx_src):
        rows = db.fetchall(
            "SELECT doc_key, version, status, file_sha256, created_at, id FROM document_versions "
            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
            "AND branch=? AND status IN ('active', 'draft') "
            "ORDER BY created_at DESC, id DESC",
            (project_id, eff_src, branch),
        )
    best: Dict[str, Tuple[Tuple[Tuple[int, ...], int, str], str]] = {}
    for r in rows or []:
        dk = str(r.get("doc_key") or "")
        if not dk:
            continue
        ver_nums = [int(n) for n in re.findall(r"\d+", str(r.get("version") or ""))]
        rank = (
            tuple(ver_nums) if ver_nums else (0,),
            int(r.get("created_at") or 0),
            str(r.get("id") or ""),
        )
        prev = best.get(dk)
        if prev is None or rank > prev[0]:
            best[dk] = (rank, str(r.get("file_sha256") or ""))
    return {dk: sha for dk, (_rank, sha) in best.items()}


def _load_existing_doc_keys(
    project_id: str,
    branch: str,
    source_id: Optional[str],
) -> set[str]:
    """Load all existing ``doc_key`` values (any status) on the target tenant/branch."""
    from ...core.db import db, ensure_doc_versioning_tables
    from ...core.tenant_manager import tenant_context

    eff_src = (
        source_id
        if source_id in ("__default__", "__shared__")
        else (source_id or "__default__")
    )
    ctx_src = None if eff_src == "__default__" else eff_src
    if (
        eff_src not in ("__default__", "__shared__")
        and is_multi_db_enabled()
        and not tenant_manager.has_branch(project_id, branch, source_id=ctx_src)
    ):
        return set()
    ensure_doc_versioning_tables()
    with tenant_context(project_id, branch, source_id=ctx_src):
        rows = db.fetchall(
            "SELECT DISTINCT doc_key FROM document_versions "
            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=?",
            (project_id, eff_src, branch),
        )
    return {str(r["doc_key"]) for r in (rows or []) if r.get("doc_key")}


def _scan_workspace_docs(
    *,
    root_id: str,
    rel_path: str,
    project_id: str,
    branch: str,
    source_id: Optional[str],
    recursive: bool,
    max_files: int,
    include_unsupported: bool,
    ext_filter: Optional[Sequence[str]],
    keyword: str,
    doc_group_filter: Optional[str],
    is_admin: bool = False,
) -> Dict[str, Any]:
    """Fail-closed recursive doc scan with auto-classification and SHA-256 sync status."""
    from ...graphify_engine.doc_taxonomy import auto_classify_document
    from ...graphify_engine.doc_versioning import derive_doc_key
    from ...graphify_engine.workspace_guard import (
        MAX_SAFE_FILE_BYTES,
        _is_forbidden_system_path,
        is_sensitive_filename,
        resolve_project_safe_dir,
    )

    root, dir_path, _canon_root_rel = resolve_project_safe_dir(
        project_id,
        root_id,
        rel_path,
        is_admin=is_admin,
        scope_kind="docs",
    )
    canon_rel = dir_path.relative_to(root.path).as_posix()
    canon_rel_clean = "" if canon_rel == "." else canon_rel
    _validate_doc_rel_segments(canon_rel_clean)

    max_mb = float(pb_getenv("PB_MAX_UPLOAD_MB", "50"))
    max_bytes = int(max_mb * 1024 * 1024)
    scan_cap = _get_max_scan_docs_cap()
    eff_max_files = (
        int(max_files)
        if max_files is not None and int(max_files) > 0
        else _get_default_preview_max_files()
    )
    cap = max(1, min(scan_cap, eff_max_files))

    norm_ext_filter = {
        (e.strip().lower() if e.strip().startswith(".") else f".{e.strip().lower()}")
        for e in (ext_filter or [])
        if str(e or "").strip()
    }
    kw_lower = str(keyword or "").strip().lower()
    grp_filter = str(doc_group_filter or "").strip()

    existing_hashes = _load_existing_active_hashes(project_id, branch, source_id)
    folder_mapping = _load_project_folder_mapping(project_id)
    seen_scan_keys: set[str] = set()

    files_out: List[Dict[str, Any]] = []
    ext_counts: Dict[str, int] = {}
    group_counts: Dict[str, int] = {}
    total_scanned = 0
    supported_count = 0
    skipped_sensitive = 0
    skipped_symlinks = 0
    truncated = False

    def _walk(curr_dir: Path) -> None:
        nonlocal total_scanned, supported_count, skipped_sensitive, skipped_symlinks, truncated
        if len(files_out) >= cap:
            truncated = True
            return
        try:
            with os.scandir(curr_dir) as it:
                entries = sorted(
                    list(it),
                    key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
                )
        except OSError:
            return

        for entry in entries:
            if len(files_out) >= cap:
                truncated = True
                return
            name = entry.name
            epath = Path(entry.path)
            try:
                if entry.is_symlink():
                    skipped_symlinks += 1
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if not recursive:
                        continue
                    if _is_blocked_dir_name(name):
                        continue
                    sub_resolved = epath.resolve(strict=True)
                    if (
                        sub_resolved.is_relative_to(dir_path)
                        and sub_resolved.is_relative_to(root.path)
                        and not _is_forbidden_system_path(sub_resolved)
                    ):
                        _walk(sub_resolved)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if name.startswith(".") or is_sensitive_filename(name):
                    skipped_sensitive += 1
                    continue
                resolved_file = epath.resolve(strict=True)
                if (
                    not resolved_file.is_relative_to(dir_path)
                    or not resolved_file.is_relative_to(root.path)
                    or _is_forbidden_system_path(resolved_file)
                ):
                    skipped_symlinks += 1
                    continue
                st = resolved_file.stat()
            except OSError:
                continue

            total_scanned += 1
            rel_posix = resolved_file.relative_to(dir_path).as_posix()
            sub_folder = (
                resolved_file.parent.relative_to(dir_path).as_posix()
                if resolved_file.parent != dir_path
                else ""
            )
            ext = resolved_file.suffix.lower()
            is_supported = ext in ALLOWED_UPLOAD_EXTENSIONS
            exceeds_limit = st.st_size > max_bytes
            is_empty = st.st_size == 0

            if is_supported:
                supported_count += 1
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
            elif not include_unsupported:
                continue

            cls = auto_classify_document(
                rel_posix,
                name,
                custom_folder_mappings=folder_mapping,
            )
            grp_id = str(cls["suggested_doc_group"])
            if is_supported:
                group_counts[grp_id] = group_counts.get(grp_id, 0) + 1

            # Match optional filters AFTER aggregating summary pill counts.
            if norm_ext_filter and ext not in norm_ext_filter:
                continue
            if grp_filter and grp_id != grp_filter:
                continue
            if kw_lower:
                hay = f"{rel_posix} {name} {grp_id} {cls['suggested_doc_role']}".lower()
                if kw_lower not in hay:
                    continue

            d_key = derive_doc_key(name)
            if is_supported and not exceeds_limit and not is_empty:
                if d_key in seen_scan_keys and "/" in rel_posix:
                    rel_no_ext = str(Path(rel_posix).with_suffix("")).replace("/", "_")
                    disambig = derive_doc_key(name, explicit_doc_key=rel_no_ext)[:128].strip("_-")
                    if disambig:
                        d_key = disambig
                seen_scan_keys.add(d_key)

            sync_status = "new"
            if is_supported and not exceeds_limit and not is_empty:
                if d_key in existing_hashes:
                    if st.st_size <= MAX_SAFE_FILE_BYTES:
                        file_sha = _sha256_file_nofollow(resolved_file, MAX_SAFE_FILE_BYTES)
                        if file_sha is not None and file_sha == existing_hashes[d_key]:
                            sync_status = "unchanged"
                        else:
                            sync_status = "modified"
                    else:
                        # Skip hashing files > MAX_SAFE_FILE_BYTES per spec §5.2.
                        sync_status = "modified"
                else:
                    sync_status = "new"

            files_out.append(
                {
                    "relative_path": rel_posix,
                    "filename": name,
                    "sub_folder": sub_folder,
                    "ext": ext or "(none)",
                    "size_bytes": st.st_size,
                    "supported": is_supported,
                    "exceeds_limit": exceeds_limit,
                    "is_empty": is_empty,
                    "selected_default": bool(
                        is_supported and not exceeds_limit and not is_empty and sync_status != "unchanged"
                    ),
                    "doc_group": grp_id,
                    "suggested_doc_group": grp_id,
                    "suggested_doc_role": cls["suggested_doc_role"],
                    "suggested_folder_path": cls["suggested_folder_path"],
                    "confidence": cls["confidence"],
                    "matched_rule": cls["matched_rule"],
                    "sync_status": sync_status,
                }
            )

    _walk(dir_path)
    files_out.sort(key=lambda it: (not it["supported"], it["relative_path"].lower()))

    return {
        "status": "ok",
        "root_id": root.root_id,
        "root_label": root.label,
        "rel_path": canon_rel_clean,
        "project_id": project_id,
        "branch": branch,
        "source_id": source_id,
        "total_scanned": total_scanned,
        "supported_count": supported_count,
        "skipped_sensitive": skipped_sensitive,
        "skipped_symlinks": skipped_symlinks,
        "truncated": truncated,
        "allowed_extensions": sorted(ALLOWED_UPLOAD_EXTENSIONS),
        "max_upload_mb": max_mb,
        "extension_counts": dict(sorted(ext_counts.items())),
        "group_counts": dict(sorted(group_counts.items())),
        "files": files_out,
    }


def _apply_doc_scope_filter(
    docs: List[Dict[str, Any]],
    *,
    base_proj: str,
    eff_scope_branch: str,
    cap_source: Optional[str],
    account: Optional[Dict[str, Any]],
    approved_only: bool,
    eff_ws_id: Optional[str] = None,
    parsed_doc_keys: Optional[List[str]] = None,
    preloaded_candidates: Optional[Sequence[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]], int, int]:
    """Apply Document ACL + working set scope filtering consistently across listing routes."""
    from ...graphify_engine.doc_scope_engine import resolve_effective_doc_scope

    should_scope = (
        account is not None
        or eff_ws_id is not None
        or bool(parsed_doc_keys)
        or _has_active_doc_acl(base_proj)
    )
    if not should_scope:
        distinct_keys = {
            str(d.get("doc_key") or "").strip()
            for d in docs
            if str(d.get("doc_key") or "").strip()
        }
        return docs, None, len(distinct_keys), len(distinct_keys)

    principal = _extract_scope_principal(account)
    active_scope = resolve_effective_doc_scope(
        base_proj,
        username=principal["username"],
        role=principal["role"],
        persona=principal["persona"],
        branch=eff_scope_branch,
        source_id=cap_source,
        working_set_id=eff_ws_id,
        doc_keys=parsed_doc_keys,
        use_active_working_set=False,
        approved_only=approved_only,
        preloaded_candidates=preloaded_candidates,
    )
    allowed_keys = active_scope.get("allowed_doc_keys")
    denied_set = {
        str(k).strip()
        for k in (active_scope.get("denied_doc_keys") or [])
        if str(k).strip()
    }
    allowed_set = (
        {str(k).strip() for k in allowed_keys if str(k).strip()}
        if allowed_keys is not None
        else None
    )
    if allowed_set is not None or denied_set:
        docs = [
            d
            for d in docs
            if str(d.get("doc_key") or "").strip() not in denied_set
            and (
                allowed_set is None
                or str(d.get("doc_key") or "").strip() in allowed_set
            )
        ]
    total_project_docs = int(active_scope.get("total_project_docs") or 0)
    authorized_docs_count = int(active_scope.get("authorized_docs_count") or 0)
    return docs, active_scope, total_project_docs, authorized_docs_count


def _with_physical_link_alias(entry: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(entry)
    out["has_physical_link"] = bool(out.get("has_physical"))
    return out


class WorkspaceScanDocsRequest(BaseModel):
    root_id: str = "primary"
    rel_path: str = ""
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    recursive: bool = True
    max_files: Optional[int] = Field(default=None, ge=1)
    include_unsupported: bool = False
    ext_filter: Optional[List[str]] = None
    keyword: str = ""
    doc_group_filter: Optional[str] = None


class WorkspaceImportItem(BaseModel):
    relative_path: Optional[str] = None
    rel_path: Optional[str] = None
    doc_role: Optional[str] = None
    folder_path: Optional[str] = None
    doc_key: Optional[str] = None
    title: Optional[str] = None


class WorkspaceImportDocsRequest(BaseModel):
    root_id: str = "primary"
    rel_path: str = ""
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    scope: str = "source"
    folder_mode: str = "taxonomy"
    target_folder_path: str = "/"
    default_doc_role: str = "general"
    initial_status: Optional[str] = None
    selected_files: Optional[List[Union[WorkspaceImportItem, str]]] = None
    items: Optional[List[Union[WorkspaceImportItem, str]]] = None


class CreateFolderRequest(BaseModel):
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    folder_path: str
    label: Optional[str] = None
    display_name: Optional[str] = None
    doc_group: Optional[str] = None
    create_physical: bool = False
    root_id: Optional[str] = None
    workspace_root_id: Optional[str] = None
    rel_path: Optional[str] = None
    workspace_rel_path: Optional[str] = None


class ScaffoldFoldersRequest(BaseModel):
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    groups: Optional[List[str]] = None
    group_ids: Optional[List[str]] = None
    sub_modules: Optional[List[str]] = None
    create_physical: bool = False
    root_id: Optional[str] = None
    workspace_root_id: Optional[str] = None
    rel_path: Optional[str] = None
    workspace_rel_path: Optional[str] = None


def _require_authenticated_global_reader(
    request: Optional[Request],
) -> Optional[Dict[str, Any]]:
    """Allow any active authenticated user on global non-tenant metadata routes.

    Enforces ``401`` on missing/invalid/disabled credentials and ``403`` on
    suspended accounts when ``PB_REQUIRE_REST_AUTH=true`` (or when a token is
    supplied), without requiring ``project_id`` for project-scoped accounts.
    """
    from .auth import _ROLE_RANK, _is_rest_auth_required, ensure_auth_schema

    ensure_auth_schema()
    token = extract_bearer_token(request)
    account: Optional[Dict[str, Any]] = None
    if token:
        account = _resolve_token(token, allow_suspended=True, touch_timestamps=True)
        if account and account.get("status") == "disabled":
            raise HTTPException(status_code=401, detail="Invalid or expired token.")
        if account and account.get("status") == "suspended":
            raise HTTPException(status_code=403, detail="Account is suspended.")

    if not account:
        if _is_rest_auth_required():
            detail = "Invalid or expired token." if token else "Authentication required."
            raise HTTPException(status_code=401, detail=detail)
        if token:
            raise HTTPException(status_code=401, detail="Invalid or expired token.")
        return None

    eff_role = str(account.get("role") or "reader").strip().lower()
    if _ROLE_RANK.get(eff_role, 0) < _ROLE_RANK.get("reader", 1):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Minimum role 'reader' required.",
        )
    return account


@router.get("/taxonomy")
async def get_document_taxonomy(request: Request = None):
    """Return the canonical 11-group / 36-type (+ legacy ``spec`` alias) document taxonomy."""
    _require_authenticated_global_reader(request)
    from ...graphify_engine.doc_taxonomy import get_taxonomy_payload

    return {"status": "ok", **get_taxonomy_payload()}


@router.get("/workspace/roots")
async def list_doc_workspace_roots(
    project_id: Optional[str] = Query(default=None),
    request: Request = None,
):
    """List allowlisted server workspace roots using opaque aliases (never raw OS paths)."""
    from ...graphify_engine.workspace_guard import (
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
        get_project_scoped_roots,
    )

    base_proj: Optional[str] = None
    if project_id and project_id.strip():
        base_proj, _, _, _ = _parse_source_route_spec(project_id)
    account = _require_any_capability(
        request,
        ("docs:import_server", "docs:manage_folders"),
        min_role="reader",
        project_id=base_proj,
    )
    caller_is_admin = is_admin_account(account)
    try:
        roots = await asyncio.to_thread(
            get_project_scoped_roots,
            base_proj or "",
            is_admin=caller_is_admin,
            scope_kind="docs",
            include_all_for_admin=caller_is_admin,
        )
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_or_folder_error(exc, is_admin=caller_is_admin)
    return {
        "roots": [
            {
                "root_id": r.root_id,
                "label": r.label,
                "is_primary": r.is_primary,
                "available": True,
            }
            for r in roots
        ]
    }


@router.get("/workspace/browse")
async def browse_doc_workspace(
    root_id: str = Query(default="primary"),
    rel_path: str = Query(default=""),
    project_id: str = Query(default="default"),
    branch: str = Query(default="main"),
    include_files: bool = Query(default=False),
    max_entries: int = Query(default=500, ge=1, le=2000),
    request: Request = None,
):
    """Browse safe child directories under the project-jailed docs root (zero OS path leaks)."""
    from ...graphify_engine.workspace_guard import (
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
    )

    base_proj, eff_branch, eff_source_id, _ = _parse_source_route_spec(
        project_id,
        branch=branch,
    )
    if include_files:
        account = _require_capability(
            request,
            min_role="reader",
            capability="docs:import_server",
            project_id=base_proj,
            source_id=eff_source_id,
        )
    else:
        account = _require_any_capability(
            request,
            ("docs:import_server", "docs:manage_folders"),
            min_role="reader",
            project_id=base_proj,
            source_id=eff_source_id,
        )
    caller_is_admin = is_admin_account(account)
    try:
        return await asyncio.to_thread(
            _browse_workspace_docs,
            root_id=root_id,
            rel_path=rel_path,
            project_id=base_proj,
            branch=eff_branch,
            include_files=include_files,
            max_entries=max_entries,
            is_admin=caller_is_admin,
        )
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_or_folder_error(exc, is_admin=caller_is_admin)


@router.post("/workspace/scan-docs")
async def scan_workspace_documents(req: WorkspaceScanDocsRequest, request: Request = None):
    """Scan a jailed project docs folder with auto-classification and SHA-256 sync status."""
    from ...graphify_engine.workspace_guard import (
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
    )

    base_proj, eff_branch, eff_source_id, _ = _parse_source_route_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
    )
    account = _require_capability(
        request,
        min_role="reader",
        capability="docs:import_server",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    caller_is_admin = is_admin_account(account)
    try:
        return await asyncio.to_thread(
            _scan_workspace_docs,
            root_id=req.root_id,
            rel_path=req.rel_path,
            project_id=base_proj,
            branch=eff_branch,
            source_id=eff_source_id,
            recursive=req.recursive,
            max_files=req.max_files,
            include_unsupported=req.include_unsupported,
            ext_filter=req.ext_filter,
            keyword=req.keyword,
            doc_group_filter=req.doc_group_filter,
            is_admin=caller_is_admin,
        )
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_or_folder_error(exc, is_admin=caller_is_admin)
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to scan workspace documents.")


@router.post("/workspace/import-docs")
async def import_workspace_documents(req: WorkspaceImportDocsRequest, request: Request = None):
    """Import ticked server workspace documents with taxonomy routing, virtual folders, and SHA-256 sync."""
    _check_read_only()
    from ...graphify_engine.doc_folders import (
        FolderConflictError,
        FolderNotFoundError,
        FolderValidationError,
        ensure_virtual_folder_chain,
    )
    from ...graphify_engine.doc_taxonomy import (
        normalize_doc_role,
        normalize_virtual_folder_path,
    )
    from ...graphify_engine.doc_versioning import (
        ConflictError,
        QuotaExceededError,
        upload_batch_documents,
    )
    from ...graphify_engine.workspace_guard import (
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
        resolve_project_safe_dir,
    )

    raw_items = req.selected_files if req.selected_files else (req.items or [])
    if not raw_items:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request", "message": "At least one file must be selected for import."},
        )

    eff_folder_mode = str(req.folder_mode or "taxonomy").strip().lower()
    if eff_folder_mode not in ("taxonomy", "preserve", "flat"):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_folder_mode",
                "message": f"Invalid folder_mode: {req.folder_mode!r}. Expected 'taxonomy', 'preserve', or 'flat'.",
            },
        )
    try:
        target_folder = normalize_virtual_folder_path(req.target_folder_path or "/", strict=True)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_folder_path", "message": str(exc)},
        )
    try:
        raw_default_role = str(req.default_doc_role or "general").strip() or "general"
        default_role = normalize_doc_role(raw_default_role, strict=True)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_doc_role", "message": str(exc)},
        )

    base_proj, eff_branch, eff_source_id, eff_scope = _parse_source_route_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
        scope=req.scope,
    )
    account = _require_all_capabilities(
        request,
        ("docs:import_server", "doc:write"),
        min_role="collaborator",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    _enforce_initial_status_governance(request, account, base_proj, req.initial_status)
    actor = _extract_actor(account)
    caller_is_admin = is_admin_account(account)

    try:
        root, base_dir, _canon_root_rel = await asyncio.to_thread(
            resolve_project_safe_dir,
            base_proj,
            req.root_id,
            req.rel_path,
            is_admin=caller_is_admin,
            scope_kind="docs",
        )
        canon_rel = base_dir.relative_to(root.path).as_posix()
        _validate_doc_rel_segments("" if canon_rel == "." else canon_rel)
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_or_folder_error(exc, is_admin=caller_is_admin)

    max_bytes, max_import_files, max_total_bytes, max_total_mb = _parse_import_limits()
    total_budget_label = f"{max_total_mb:g} MB"
    if len(raw_items) > max(1000, max_import_files * 5):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "import_limit_exceeded",
                "message": f"Batch import request exceeds maximum allowed entries ({max_import_files}).",
            },
        )

    file_tuples: List[Tuple[str, bytes]] = []
    rel_paths: List[str] = []
    file_overrides: List[Optional[Dict[str, Any]]] = []
    seen_rel: set[str] = set()
    seen_resolved: set[str] = set()
    total_bytes = 0

    for entry in raw_items:
        if isinstance(entry, str):
            raw_rel = entry
            item_role = None
            item_folder = None
            item_key = None
            item_title = None
        else:
            raw_rel = entry.relative_path if entry.relative_path is not None else (entry.rel_path or "")
            item_role = entry.doc_role
            item_folder = entry.folder_path
            item_key = entry.doc_key
            item_title = entry.title

        if not isinstance(raw_rel, str) or not raw_rel.strip():
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_path", "message": "Selected file relative_path is required."},
            )
        rel_norm = _normalize_candidate_rel(raw_rel)
        if rel_norm in seen_rel:
            continue
        seen_rel.add(rel_norm)

        override: Dict[str, Any] = {}
        if item_role is not None and str(item_role).strip():
            try:
                override["doc_role"] = normalize_doc_role(item_role, strict=True)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"error": "invalid_doc_role", "message": str(exc)},
                )
        if item_folder is not None and str(item_folder).strip():
            try:
                override["folder_path"] = normalize_virtual_folder_path(item_folder, strict=True)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"error": "invalid_folder_path", "message": str(exc)},
                )
        if item_key is not None and str(item_key).strip():
            validate_doc_key(str(item_key).strip())
            override["doc_key"] = str(item_key).strip()
        if item_title is not None and str(item_title).strip():
            override["title"] = str(item_title).strip()

        resolved_file = _resolve_selected_folder_file(
            base_dir,
            rel_norm,
            workspace_root_path=root.path,
        )
        canon_key = resolved_file.relative_to(base_dir).as_posix()
        if canon_key in seen_resolved:
            continue
        if len(file_tuples) >= max_import_files:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "import_limit_exceeded",
                    "message": f"Batch import exceeds maximum allowed file count ({max_import_files}).",
                },
            )
        remaining_budget = max_total_bytes - total_bytes
        try:
            data = await asyncio.to_thread(
                _read_file_bytes_nofollow,
                resolved_file,
                max_bytes,
                total_budget_remaining=remaining_budget,
                total_budget_label=total_budget_label,
            )
        except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
            raise _map_workspace_or_folder_error(exc)

        seen_resolved.add(canon_key)
        seen_rel.add(canon_key)
        total_bytes += len(data)
        file_tuples.append((resolved_file.name, data))
        rel_paths.append(canon_key)
        file_overrides.append(override or None)

    if not file_tuples:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request", "message": "No valid files were selected for import."},
        )

    try:
        prior_doc_keys = await asyncio.to_thread(
            _load_existing_doc_keys,
            base_proj,
            eff_branch,
            eff_source_id,
        )
        res = await upload_batch_documents(
            files=file_tuples,
            project_id=base_proj,
            branch=eff_branch,
            source_id=eff_source_id,
            scope=eff_scope,
            doc_role=default_role,
            folder_path=target_folder,
            initial_status=req.initial_status,
            actor_username=actor["created_by_username"],
            auth_method=actor["auth_method"],
            relative_paths=rel_paths,
            preserve_subfolders=(eff_folder_mode == "preserve"),
            folder_mode=eff_folder_mode,
            file_overrides=file_overrides,
        )

        uploaded_out: List[Dict[str, Any]] = []
        imported_count = 0
        updated_versions_count = 0
        target_folders: set[str] = set()

        for item in res.get("uploaded") or []:
            row = dict(item)
            dk = str(row.get("doc_key") or "")
            ver = str(row.get("doc_version") or row.get("version") or "")
            is_update = bool(dk and dk in prior_doc_keys)
            row["version"] = ver
            row["is_update"] = is_update
            uploaded_out.append(row)
            if is_update:
                updated_versions_count += 1
            else:
                imported_count += 1
            if row.get("folder_path") and row["folder_path"] != "/":
                target_folders.add(str(row["folder_path"]))

        skipped_out = list(res.get("skipped_unchanged") or [])
        for item in skipped_out:
            if item.get("folder_path") and item["folder_path"] != "/":
                target_folders.add(str(item["folder_path"]))

        folders_created: List[str] = []
        for fp in sorted(target_folders):
            created = await asyncio.to_thread(
                ensure_virtual_folder_chain,
                base_proj,
                fp,
                source_id=eff_source_id,
                branch=eff_branch,
                created_by=actor["created_by_username"],
            )
            folders_created.extend(created)
        folders_created = sorted(set(folders_created))
        errors_out = list(res.get("errors") or [])

        return {
            "status": res.get("status") or ("completed" if not errors_out else "partial"),
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": eff_source_id,
            "scope": eff_scope,
            "root_id": root.root_id,
            "folder_mode": eff_folder_mode,
            "selected_count": len(file_tuples),
            "imported": imported_count,
            "updated_versions": updated_versions_count,
            "error_count": len(errors_out),
            "uploaded": uploaded_out,
            "skipped_unchanged": skipped_out,
            "errors": errors_out,
            "folders_created": folders_created,
        }
    except (
        FolderValidationError,
        FolderNotFoundError,
        FolderConflictError,
        WorkspaceRootUnconfiguredError,
        WorkspacePathError,
    ) as exc:
        raise _map_workspace_or_folder_error(exc)
    except ConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except QuotaExceededError as qe:
        raise HTTPException(status_code=413, detail=str(qe))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to import selected workspace documents.")


@router.get("/folders")
async def get_document_folders(
    project_id: str = "default",
    branch: str = "main",
    source_id: Optional[str] = None,
    include_shared: bool = True,
    request: Request = None,
):
    """Return merged virtual + document folder tree with ACL-aware counts (zero OS path leaks)."""
    from ...graphify_engine.doc_folders import (
        FolderConflictError,
        FolderNotFoundError,
        FolderValidationError,
        list_project_folders,
    )
    from ...graphify_engine.doc_governance import (
        GovernancePermissionError,
        NotFoundError,
        ValidationError,
    )
    from ...graphify_engine.doc_versioning import list_documents

    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "default",
        default_branch=(branch.strip() if branch and branch.strip() else eff_root),
        default_source=eff_source_id,
    )
    cap_source = eff_source_id or parsed_src
    eff_branch = (
        branch.strip()
        if (branch and branch.strip() and (":" not in (project_id or "") or branch.strip() != "main"))
        else (parsed_br or eff_root)
    )
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=cap_source,
    )
    approved_only = _is_approved_only_account(account)

    try:
        raw_docs: List[Dict[str, Any]] = []
        fetch_statuses = ("active",) if approved_only else ("active", "draft")
        for st_name in fetch_statuses:
            raw_docs.extend(
                list_documents(
                    project_id=project_id,
                    branch=eff_branch,
                    status=st_name,
                    source_id=eff_source_id,
                    include_shared=include_shared,
                    approved_only=approved_only,
                )
            )
        preloaded_active = (
            [d for d in raw_docs if str(d.get("status") or "").strip().lower() == "active"]
            if include_shared
            else None
        )
        scoped_docs, _, _, _ = _apply_doc_scope_filter(
            raw_docs,
            base_proj=base_proj,
            eff_scope_branch=eff_branch,
            cap_source=cap_source,
            account=account,
            approved_only=approved_only,
            preloaded_candidates=preloaded_active,
        )
        folders = await asyncio.to_thread(
            list_project_folders,
            base_proj,
            source_id=eff_source_id,
            branch=eff_branch,
            include_shared=include_shared,
            accessible_docs=scoped_docs,
            is_admin=is_admin_account(account),
        )
        return {
            "status": "ok",
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": eff_source_id,
            "folders": [_with_physical_link_alias(f) for f in folders],
        }
    except (FolderValidationError, FolderNotFoundError, FolderConflictError) as exc:
        raise _map_workspace_or_folder_error(exc)
    except GovernancePermissionError as gpe:
        raise HTTPException(status_code=403, detail=str(gpe))
    except NotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except ValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to list document folders.")


@router.post("/folders", status_code=201)
async def create_document_folder(req: CreateFolderRequest, request: Request = None):
    """Create a virtual Document Hub folder (and optional physical directory inside workspace root)."""
    _check_read_only()
    from ...graphify_engine.doc_folders import (
        FolderConflictError,
        FolderNotFoundError,
        FolderValidationError,
        create_project_folder,
    )
    from ...graphify_engine.workspace_guard import (
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
    )

    base_proj, eff_branch, eff_source_id, _ = _parse_source_route_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
    )
    account = _require_capability(
        request,
        min_role="reader",
        capability="docs:manage_folders",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)
    caller_is_admin = is_admin_account(account)
    eff_root_id = req.root_id if req.root_id is not None else req.workspace_root_id
    eff_rel_path = req.rel_path if req.rel_path is not None else (req.workspace_rel_path or "")

    try:
        entry = await asyncio.to_thread(
            create_project_folder,
            base_proj,
            req.folder_path,
            source_id=eff_source_id,
            branch=eff_branch,
            doc_group=req.doc_group,
            display_name=req.display_name,
            label=req.label,
            created_by=actor["created_by_username"],
            create_physical=req.create_physical,
            workspace_root_id=eff_root_id,
            workspace_rel_path=eff_rel_path,
            is_admin=caller_is_admin,
        )
        return {"status": "ok", **_with_physical_link_alias(entry)}
    except (
        FolderValidationError,
        FolderNotFoundError,
        FolderConflictError,
        WorkspaceRootUnconfiguredError,
        WorkspacePathError,
    ) as exc:
        raise _map_workspace_or_folder_error(exc, is_admin=caller_is_admin)
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to create document folder.")


@router.post("/folders/scaffold")
async def scaffold_document_folders(req: ScaffoldFoldersRequest, request: Request = None):
    """Scaffold standard taxonomy virtual folders (+ optional safe physical directories on disk)."""
    _check_read_only()
    from ...graphify_engine.doc_folders import (
        FolderConflictError,
        FolderNotFoundError,
        FolderValidationError,
        scaffold_taxonomy_folders,
    )
    from ...graphify_engine.workspace_guard import (
        WorkspacePathError,
        WorkspaceRootUnconfiguredError,
    )

    base_proj, eff_branch, eff_source_id, _ = _parse_source_route_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
    )
    account = _require_capability(
        request,
        min_role="reader",
        capability="docs:manage_folders",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)
    caller_is_admin = is_admin_account(account)
    eff_groups = req.groups if req.groups is not None else req.group_ids
    eff_root_id = req.root_id if req.root_id is not None else req.workspace_root_id
    eff_rel_path = req.rel_path if req.rel_path is not None else (req.workspace_rel_path or "")

    try:
        res = await asyncio.to_thread(
            scaffold_taxonomy_folders,
            base_proj,
            source_id=eff_source_id,
            branch=eff_branch,
            groups=eff_groups,
            sub_modules=req.sub_modules,
            created_by=actor["created_by_username"],
            create_physical=req.create_physical,
            workspace_root_id=eff_root_id,
            workspace_rel_path=eff_rel_path,
            is_admin=caller_is_admin,
        )
        return {
            **res,
            "folders": [_with_physical_link_alias(f) for f in (res.get("folders") or [])],
        }
    except (
        FolderValidationError,
        FolderNotFoundError,
        FolderConflictError,
        WorkspaceRootUnconfiguredError,
        WorkspacePathError,
    ) as exc:
        raise _map_workspace_or_folder_error(exc, is_admin=caller_is_admin)
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to scaffold standard taxonomy folders.")


@router.delete("/folders")
async def remove_document_folder(
    folder_path: str = Query(...),
    project_id: str = Query(default="default"),
    branch: str = Query(default="main"),
    source_id: Optional[str] = Query(default=None),
    recursive: bool = Query(default=False),
    request: Request = None,
):
    """Delete an empty virtual DB folder record only (never touches server disk)."""
    _check_read_only()
    from ...graphify_engine.doc_folders import (
        FolderConflictError,
        FolderNotFoundError,
        FolderValidationError,
        delete_project_folder,
    )

    base_proj, eff_branch, eff_source_id, _ = _parse_source_route_spec(
        project_id,
        branch=branch,
        source_id=source_id,
    )
    _require_capability(
        request,
        min_role="reader",
        capability="docs:manage_folders",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    try:
        return await asyncio.to_thread(
            delete_project_folder,
            base_proj,
            folder_path,
            source_id=eff_source_id,
            branch=eff_branch,
            recursive=recursive,
        )
    except (FolderValidationError, FolderNotFoundError, FolderConflictError) as exc:
        raise _map_workspace_or_folder_error(exc)
    except HTTPException:
        raise
    except Exception as exc:
        return _sanitized_500_response(exc, "Failed to delete virtual folder.")


class FolderScanRequest(BaseModel):
    folder_path: str
    project_id: str = "default"
    source_id: Optional[str] = None
    recursive: bool = True
    max_files: Optional[int] = Field(default=None, ge=1)
    include_unsupported: bool = True


class FolderIngestRequest(BaseModel):
    local_folder_path: str
    selected_files: List[str]
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    scope: str = "source"
    doc_role: str = "general"
    folder_path: str = "/"
    preserve_subfolders: bool = True
    initial_status: Optional[str] = None


def _scan_existing_folder(
    root_dir: Path,
    *,
    recursive: bool,
    max_files: int,
    include_unsupported: bool,
    opaque_folder_token: Optional[str] = None,
    workspace_root_id: Optional[str] = None,
    workspace_rel_path: Optional[str] = None,
    project_id: Optional[str] = None,
    custom_folder_mappings: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Enumerate files under ``root_dir`` for selective checkbox RAG ingestion."""
    from ...graphify_engine.doc_taxonomy import auto_classify_document
    from ...graphify_engine.workspace_guard import (
        _is_forbidden_system_path,
        is_sensitive_filename,
    )

    folder_mapping = (
        custom_folder_mappings
        if custom_folder_mappings is not None
        else _load_project_folder_mapping(project_id)
    )

    max_mb = float(pb_getenv("PB_MAX_UPLOAD_MB", "50"))
    max_bytes = int(max_mb * 1024 * 1024)
    scan_cap = _get_max_scan_docs_cap()
    eff_max_files = (
        int(max_files)
        if max_files is not None and int(max_files) > 0
        else _get_default_preview_max_files()
    )
    cap = max(1, min(scan_cap, eff_max_files))

    items: List[Dict[str, Any]] = []
    ext_counts: Dict[str, int] = {}
    group_counts: Dict[str, int] = {}
    total_scanned = 0
    supported_count = 0
    skipped_sensitive = 0
    skipped_symlinks = 0
    truncated = False

    def _walk(curr_dir: Path) -> None:
        nonlocal total_scanned, supported_count, skipped_sensitive, skipped_symlinks, truncated
        if len(items) >= cap:
            truncated = True
            return
        try:
            with os.scandir(curr_dir) as it:
                entries = sorted(
                    list(it),
                    key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
                )
        except OSError:
            return
        for entry in entries:
            if len(items) >= cap:
                truncated = True
                return
            try:
                if entry.is_symlink():
                    skipped_symlinks += 1
                    continue
            except OSError:
                continue
            name = entry.name
            epath = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                if not recursive:
                    continue
                if _is_blocked_dir_name(name):
                    continue
                try:
                    sub_resolved = epath.resolve(strict=True)
                except OSError:
                    continue
                if sub_resolved.is_relative_to(root_dir) and not _is_forbidden_system_path(sub_resolved):
                    _walk(sub_resolved)
                continue
            if not entry.is_file(follow_symlinks=False):
                continue
            if name.startswith(".") or is_sensitive_filename(name):
                skipped_sensitive += 1
                continue
            try:
                resolved_file = epath.resolve(strict=True)
                if not resolved_file.is_relative_to(root_dir) or _is_forbidden_system_path(resolved_file):
                    skipped_symlinks += 1
                    continue
                st = resolved_file.stat()
            except OSError:
                continue

            total_scanned += 1
            rel_posix = resolved_file.relative_to(root_dir).as_posix()
            ext = resolved_file.suffix.lower()
            is_supported = ext in ALLOWED_UPLOAD_EXTENSIONS
            exceeds_limit = st.st_size > max_bytes
            is_empty = st.st_size == 0

            cls = auto_classify_document(
                rel_posix,
                name,
                custom_folder_mappings=folder_mapping,
            )
            grp_id = str(cls["suggested_doc_group"])

            if is_supported:
                supported_count += 1
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
                group_counts[grp_id] = group_counts.get(grp_id, 0) + 1
            elif not include_unsupported:
                continue

            items.append(
                {
                    "relative_path": rel_posix,
                    "filename": name,
                    "sub_folder": resolved_file.parent.relative_to(root_dir).as_posix()
                    if resolved_file.parent != root_dir
                    else "/",
                    "ext": ext or "(none)",
                    "size_bytes": st.st_size,
                    "supported": is_supported,
                    "exceeds_limit": exceeds_limit,
                    "is_empty": is_empty,
                    "selected_default": bool(is_supported and not exceeds_limit and not is_empty),
                    "doc_group": grp_id,
                    "suggested_doc_group": grp_id,
                    "suggested_doc_role": cls["suggested_doc_role"],
                    "suggested_folder_path": cls["suggested_folder_path"],
                    "confidence": cls["confidence"],
                    "matched_rule": cls["matched_rule"],
                }
            )

    _walk(root_dir)
    items.sort(key=lambda it: (not it["supported"], it["relative_path"].lower()))
    out: Dict[str, Any] = {
        "folder_path": opaque_folder_token if opaque_folder_token is not None else ".",
        "total_scanned": total_scanned,
        "supported_count": supported_count,
        "skipped_sensitive": skipped_sensitive,
        "skipped_symlinks": skipped_symlinks,
        "truncated": truncated,
        "allowed_extensions": sorted(ALLOWED_UPLOAD_EXTENSIONS),
        "max_upload_mb": max_mb,
        "extension_counts": dict(sorted(ext_counts.items())),
        "group_counts": dict(sorted(group_counts.items())),
        "files": items,
    }
    if workspace_root_id is not None:
        out["root_id"] = workspace_root_id
    if workspace_rel_path is not None:
        out["rel_path"] = workspace_rel_path
    return out


@router.post("/folder-scan")
async def scan_local_folder(req: FolderScanRequest, request: Request = None):
    """Hardened legacy folder scan enforcing ``docs:import_server`` and fail-closed workspace allowlist."""
    base_proj, _, eff_source_id, _ = _parse_source_route_spec(
        req.project_id,
        source_id=req.source_id,
    )
    account = _require_capability(
        request,
        min_role="reader",
        capability="docs:import_server",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    caller_is_admin = (
        is_admin_account(account)
        if account is not None
        else (not _is_rest_auth_required())
    )
    ws_root, root_dir = await asyncio.to_thread(
        _resolve_safe_existing_folder_with_root,
        req.folder_path,
        project_id=base_proj,
        is_admin=caller_is_admin,
    )
    opaque_token, rel_clean = _format_legacy_opaque_folder(ws_root, root_dir)
    scan_res = await asyncio.to_thread(
        _scan_existing_folder,
        root_dir,
        recursive=req.recursive,
        max_files=req.max_files,
        include_unsupported=req.include_unsupported,
        opaque_folder_token=opaque_token,
        workspace_root_id=ws_root.root_id,
        workspace_rel_path=rel_clean,
        project_id=base_proj,
    )
    return {
        "status": "ok",
        "project_id": base_proj,
        "source_id": eff_source_id,
        **scan_res,
    }


@router.post("/ingest-folder")
async def ingest_selected_folder_files(req: FolderIngestRequest, request: Request = None):
    """Hardened legacy selective folder ingest enforcing ``docs:import_server`` and workspace allowlist."""
    _check_read_only()
    if not req.selected_files:
        raise HTTPException(status_code=400, detail="selected_files must include at least one file.")

    base_proj, eff_branch, eff_source_id, eff_scope = _parse_source_route_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
        scope=req.scope,
    )
    eff_doc_role = (req.doc_role or "general").strip() or "general"

    account = _require_all_capabilities(
        request,
        ("docs:import_server", "doc:write"),
        min_role="collaborator",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    _enforce_initial_status_governance(request, account, base_proj, req.initial_status)
    actor = _extract_actor(account)
    caller_is_admin = (
        is_admin_account(account)
        if account is not None
        else (not _is_rest_auth_required())
    )

    ws_root, root_dir = await asyncio.to_thread(
        _resolve_safe_existing_folder_with_root,
        req.local_folder_path,
        project_id=base_proj,
        is_admin=caller_is_admin,
    )
    opaque_token, rel_clean = _format_legacy_opaque_folder(ws_root, root_dir)
    max_bytes, max_import_files, max_total_bytes, max_total_mb = _parse_import_limits()
    total_budget_label = f"{max_total_mb:g} MB"
    if len(req.selected_files) > max(1000, max_import_files * 5):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "import_limit_exceeded",
                "message": f"Batch import request exceeds maximum allowed entries ({max_import_files}).",
            },
        )

    file_tuples: List[Tuple[str, bytes]] = []
    rel_paths: List[str] = []
    seen_rel: set[str] = set()
    seen_resolved: set[str] = set()
    total_bytes = 0

    for raw_rel in req.selected_files:
        rel_norm = _normalize_candidate_rel(str(raw_rel or ""))
        if not rel_norm or rel_norm in seen_rel:
            continue
        seen_rel.add(rel_norm)
        resolved_file = _resolve_selected_folder_file(
            root_dir,
            rel_norm,
            workspace_root_path=ws_root.path,
        )
        canon_key = resolved_file.relative_to(root_dir).as_posix()
        if canon_key in seen_resolved:
            continue
        if len(file_tuples) >= max_import_files:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "import_limit_exceeded",
                    "message": f"Batch import exceeds maximum allowed file count ({max_import_files}).",
                },
            )
        remaining_budget = max_total_bytes - total_bytes
        try:
            data = await asyncio.to_thread(
                _read_file_bytes_nofollow,
                resolved_file,
                max_bytes,
                total_budget_remaining=remaining_budget,
                total_budget_label=total_budget_label,
            )
        except Exception as exc:
            from ...graphify_engine.workspace_guard import (
                WorkspacePathError,
                WorkspaceRootUnconfiguredError,
            )

            if isinstance(exc, (WorkspaceRootUnconfiguredError, WorkspacePathError)):
                raise _map_workspace_or_folder_error(exc)
            raise
        seen_resolved.add(canon_key)
        seen_rel.add(canon_key)
        total_bytes += len(data)
        file_tuples.append((resolved_file.name, data))
        rel_paths.append(canon_key)

    if not file_tuples:
        raise HTTPException(status_code=400, detail="No valid files were selected for ingestion.")

    try:
        from ...graphify_engine.doc_versioning import (
            ConflictError,
            QuotaExceededError,
            upload_batch_documents,
        )

        res = await upload_batch_documents(
            files=file_tuples,
            project_id=base_proj,
            branch=eff_branch,
            source_id=eff_source_id,
            scope=eff_scope,
            doc_role=eff_doc_role,
            folder_path=(req.folder_path or "/").strip() or "/",
            initial_status=req.initial_status,
            actor_username=actor["created_by_username"],
            auth_method=actor["auth_method"],
            relative_paths=rel_paths,
            preserve_subfolders=req.preserve_subfolders,
        )
        return {
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": eff_source_id,
            "scope": eff_scope,
            "root_id": ws_root.root_id,
            "rel_path": rel_clean,
            "local_folder_path": opaque_token,
            "selected_count": len(file_tuples),
            **res,
        }
    except ConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except QuotaExceededError as qe:
        raise HTTPException(status_code=413, detail=str(qe))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to ingest selected folder files.")


# =====================================================================
# Document Listing, History Search, Content, Download, Diff, Lifecycle
# =====================================================================


@router.get("/documents")
async def get_documents(
    project_id: str = "default",
    branch: Optional[str] = None,
    status: str = "active",
    approval_status: Optional[str] = None,
    source_id: Optional[str] = None,
    include_shared: bool = True,
    doc_role: Optional[str] = None,
    doc_roles: Optional[str] = None,
    doc_group: Optional[str] = None,
    doc_groups: Optional[str] = None,
    tag: Optional[str] = None,
    folder_path: Optional[str] = None,
    folder_prefix: Optional[str] = None,
    language: Optional[str] = None,
    q: Optional[str] = None,
    working_set_id: Optional[str] = None,
    doc_keys: Optional[str] = None,
    request: Request = None,
):
    from ...graphify_engine.doc_governance import (
        GovernancePermissionError,
        NotFoundError,
        ValidationError,
    )
    from ...graphify_engine.doc_versioning import list_documents

    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "default",
        default_branch=(branch.strip() if branch and branch.strip() else eff_root),
        default_source=eff_source_id,
    )
    cap_source = eff_source_id or parsed_src
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=cap_source,
    )
    approved_only = _is_approved_only_account(account)
    eff_status = "active" if approved_only else status
    eff_approval = None if approved_only else approval_status
    eff_ws_id = working_set_id.strip() if working_set_id and working_set_id.strip() else None
    parsed_doc_keys = _parse_csv_param(doc_keys)
    parsed_doc_roles = _parse_csv_param(doc_roles)
    parsed_doc_groups = _parse_csv_param(doc_groups)
    eff_scope_branch = (
        branch.strip()
        if branch and branch.strip()
        else (parsed_br if ":" in (project_id or "") else eff_root)
    )

    try:
        docs = list_documents(
            project_id=project_id,
            branch=branch,
            status=eff_status,
            source_id=eff_source_id,
            include_shared=include_shared,
            approval_status=eff_approval,
            doc_role=doc_role,
            doc_roles=parsed_doc_roles,
            doc_group=doc_group,
            doc_groups=parsed_doc_groups,
            tag=tag,
            folder_path=folder_path,
            folder_prefix=folder_prefix,
            language=language,
            q_filter=q,
            approved_only=approved_only,
        )
        can_reuse_docs_as_candidates = (
            eff_status == "active"
            and include_shared
            and not eff_approval
            and not doc_role
            and not parsed_doc_roles
            and not doc_group
            and not parsed_doc_groups
            and not tag
            and not folder_path
            and not folder_prefix
            and not language
            and not q
        )
        docs, active_scope, total_project_docs, authorized_docs_count = _apply_doc_scope_filter(
            docs,
            base_proj=base_proj,
            eff_scope_branch=eff_scope_branch,
            cap_source=cap_source,
            account=account,
            approved_only=approved_only,
            eff_ws_id=eff_ws_id,
            parsed_doc_keys=parsed_doc_keys,
            preloaded_candidates=docs if can_reuse_docs_as_candidates else None,
        )

        return {
            "project_id": project_id,
            "branch": branch,
            "status": eff_status,
            "source_id": eff_source_id,
            "include_shared": include_shared,
            "total": len(docs),
            "total_project_docs": total_project_docs,
            "authorized_docs_count": authorized_docs_count,
            "active_scope": active_scope,
            "documents": docs,
        }
    except GovernancePermissionError as gpe:
        raise HTTPException(status_code=403, detail=str(gpe))
    except NotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except ValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to list documents.")


# Registered BEFORE `/documents/{doc_key}/...` so FastAPI matches literal path first.
@router.get("/documents/search-history")
async def get_document_search_history(
    project_id: str = "default",
    q: str = Query(..., min_length=1),
    doc_key: Optional[str] = None,
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    include_superseded: bool = True,
    limit: int = Query(30, ge=1, le=500),
    working_set_id: Optional[str] = None,
    doc_role: Optional[str] = None,
    doc_roles: Optional[str] = None,
    doc_group: Optional[str] = None,
    doc_groups: Optional[str] = None,
    folder_path: Optional[str] = None,
    folder_prefix: Optional[str] = None,
    request: Request = None,
):
    from ...graphify_engine.doc_governance import (
        GovernancePermissionError,
        NotFoundError,
        ValidationError,
    )
    from ...graphify_engine.doc_scope_engine import resolve_effective_doc_scope

    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "default",
        default_branch=(branch.strip() if branch and branch.strip() else eff_root),
        default_source=eff_source_id,
    )
    cap_source = eff_source_id or parsed_src
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=cap_source,
    )
    if _is_client_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot search document history.",
        )

    if doc_key is not None and doc_key.strip():
        validate_doc_key(doc_key.strip())

    eff_ws_id = working_set_id.strip() if working_set_id and working_set_id.strip() else None
    eff_scope_branch = (
        branch.strip()
        if branch and branch.strip()
        else (parsed_br if ":" in (project_id or "") else eff_root)
    )

    try:
        from ...graphify_engine.doc_versioning import search_document_history

        should_scope = (
            account is not None
            or eff_ws_id is not None
            or _has_active_doc_acl(base_proj)
        )
        active_scope: Optional[Dict[str, Any]] = None
        allowed_set: Optional[set] = None
        denied_set: set = set()
        fetch_limit = limit

        if should_scope:
            principal = _extract_scope_principal(account)
            active_scope = resolve_effective_doc_scope(
                base_proj,
                username=principal["username"],
                role=principal["role"],
                persona=principal["persona"],
                branch=eff_scope_branch,
                source_id=cap_source,
                working_set_id=eff_ws_id,
                doc_keys=None,
                use_active_working_set=False,
                approved_only=_is_approved_only_account(account),
            )
            allowed_keys = active_scope.get("allowed_doc_keys")
            denied_set = {
                str(k).strip()
                for k in (active_scope.get("denied_doc_keys") or [])
                if str(k).strip()
            }
            if allowed_keys is not None:
                allowed_set = {str(k).strip() for k in allowed_keys if str(k).strip()}
            if allowed_set is not None or denied_set:
                fetch_limit = min(500, max(limit, limit * 5))

        hits = search_document_history(
            project_id=project_id,
            q=q,
            doc_key=doc_key.strip() if doc_key and doc_key.strip() else None,
            source_id=eff_source_id,
            branch=branch,
            include_superseded=include_superseded,
            limit=fetch_limit,
            doc_role=doc_role,
            doc_roles=_parse_csv_param(doc_roles),
            doc_group=doc_group,
            doc_groups=_parse_csv_param(doc_groups),
            folder_path=folder_path,
            folder_prefix=folder_prefix,
        )
        if allowed_set is not None or denied_set:
            hits = [
                h
                for h in hits
                if str(h.get("doc_key") or "").strip() not in denied_set
                and (
                    allowed_set is None
                    or str(h.get("doc_key") or "").strip() in allowed_set
                )
            ][:limit]

        return {
            "project_id": base_proj,
            "query": q,
            "total": len(hits),
            "active_scope": active_scope,
            "hits": hits,
        }
    except GovernancePermissionError as gpe:
        raise HTTPException(status_code=403, detail=str(gpe))
    except NotFoundError as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except ValidationError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to search document history.")


@router.get("/documents/{doc_key}/versions")
async def get_document_versions(
    doc_key: str,
    project_id: str = "default",
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    include_archived: bool = False,
    request: Request = None,
):
    validate_doc_key(doc_key)
    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "default",
        default_branch=(branch.strip() if branch and branch.strip() else eff_root),
        default_source=eff_source_id,
    )
    cap_source = eff_source_id or parsed_src
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=cap_source,
    )
    approved_only = _is_approved_only_account(account)
    eff_scope_branch = (
        branch.strip()
        if branch and branch.strip()
        else (parsed_br if ":" in (project_id or "") else eff_root)
    )
    _enforce_doc_access(
        base_proj,
        doc_key,
        account=account,
        branch=eff_scope_branch,
        source_id=cap_source,
        approved_only=approved_only,
    )

    try:
        from ...graphify_engine.doc_versioning import list_document_versions

        versions = list_document_versions(
            project_id=project_id,
            doc_key=doc_key,
            branch=branch,
            source_id=eff_source_id,
            include_archived=False if approved_only else include_archived,
            approved_only=approved_only,
        )
        return {
            "project_id": project_id,
            "doc_key": doc_key,
            "branch": branch,
            "source_id": eff_source_id,
            "versions": versions,
        }
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to list document versions.")


@router.get("/documents/{doc_key}/versions/{version}/content")
async def get_document_version_content(
    doc_key: str,
    version: str,
    project_id: str = "default",
    branch: str = "main",
    source_id: Optional[str] = None,
    format: str = "both",
    unit_offset: int = Query(0, ge=0),
    unit_limit: int = Query(100, ge=1, le=500),
    request: Request = None,
):
    validate_doc_key(doc_key)
    validate_doc_version(version)
    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "default",
        default_branch=branch or "main",
        default_source=eff_source_id,
    )
    cap_source = eff_source_id or parsed_src
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=cap_source,
    )
    _deny_auditor_raw_doc_access(
        account,
        required_capability="doc:read",
        action="read raw source document content",
    )
    approved_only = _is_approved_only_account(account)
    eff_scope_branch = branch if (":" not in (project_id or "") or branch != "main") else parsed_br
    _enforce_doc_access(
        base_proj,
        doc_key,
        account=account,
        branch=eff_scope_branch,
        source_id=cap_source,
        approved_only=approved_only,
    )

    try:
        from ...graphify_engine.doc_versioning import get_document_content

        return get_document_content(
            project_id=project_id,
            doc_key=doc_key,
            version=version,
            branch=branch,
            source_id=eff_source_id,
            unit_offset=unit_offset,
            unit_limit=unit_limit,
            format=format,
            approved_only=approved_only,
        )
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except KeyError as ke:
        raise HTTPException(status_code=404, detail=str(ke))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to fetch document content.")


@router.get("/documents/{doc_key}/versions/{version}/download")
async def download_document_version(
    doc_key: str,
    version: str,
    project_id: str = "default",
    branch: str = "main",
    source_id: Optional[str] = None,
    format: str = "md",
    include_cover: bool = True,
    baseline_tag: Optional[str] = None,
    request: Request = None,
):
    validate_doc_key(doc_key)
    validate_doc_version(version)
    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "default",
        default_branch=branch or "main",
        default_source=eff_source_id,
    )
    cap_source = eff_source_id or parsed_src
    # Enforce `export:download` for ALL authenticated callers (trainee, auditor,
    # or any user whose admin revoked download rights) -> HTTP 403 while view-only
    # `/content` stays accessible on approved active docs.
    account = _require_capability(
        request,
        min_role="reader",
        capability="export:download",
        project_id=base_proj,
        source_id=cap_source,
    )
    _deny_auditor_raw_doc_access(
        account,
        required_capability="export:download",
        action="download source documents",
    )
    approved_only = _is_approved_only_account(account)
    eff_scope_branch = branch if (":" not in (project_id or "") or branch != "main") else parsed_br
    _enforce_doc_access(
        base_proj,
        doc_key,
        account=account,
        branch=eff_scope_branch,
        source_id=cap_source,
        approved_only=approved_only,
    )
    actor_username = str((account or {}).get("username") or "system")

    try:
        from ...graphify_engine.doc_versioning import prepare_document_download

        dl = await prepare_document_download(
            project_id=project_id,
            doc_key=doc_key,
            version=version,
            format=format,
            branch=branch,
            source_id=eff_source_id,
            include_cover=include_cover,
            baseline_tag=baseline_tag,
            actor_username=actor_username,
            approved_only=approved_only,
        )
        headers = dict(dl.get("headers") or {})
        headers.setdefault("Content-Disposition", f'attachment; filename="{dl["filename"]}"')
        headers["X-Content-Type-Options"] = "nosniff"
        headers["Content-Security-Policy"] = "sandbox"
        return Response(
            content=dl["content_bytes"],
            media_type=dl["media_type"],
            headers=headers,
        )
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except (KeyError, FileNotFoundError) as nfe:
        raise HTTPException(status_code=404, detail=str(nfe))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to prepare document download.")


@router.get("/documents/{doc_key}/diff")
async def get_document_diff(
    doc_key: str,
    from_version: str,
    to_version: str,
    project_id: str = "default",
    branch: str = "main",
    from_branch: Optional[str] = None,
    to_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    from_source_id: Optional[str] = None,
    to_source_id: Optional[str] = None,
    include_content: bool = False,
    include_line_diff: bool = False,
    ai_summary: bool = False,
    unit_offset: int = Query(0, ge=0),
    unit_limit: int = Query(100, ge=1, le=500),
    request: Request = None,
):
    validate_doc_key(doc_key)
    _validate_doc_version_compat(from_version)
    _validate_doc_version_compat(to_version)

    eff_source_id = source_id.strip() if source_id and source_id.strip() else None
    eff_from_src = from_source_id.strip() if from_source_id and from_source_id.strip() else None
    eff_to_src = to_source_id.strip() if to_source_id and to_source_id.strip() else None
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "default",
        default_branch=branch or "main",
        default_source=eff_source_id,
    )
    account = _require_capability(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source_id or eff_from_src or eff_to_src or parsed_src,
    )
    if include_content or include_line_diff:
        _deny_auditor_raw_doc_access(
            account,
            required_capability="doc:read",
            action="read raw source document diff content",
        )
    approved_only = _is_approved_only_account(account)
    eff_scope_branch = branch if (":" not in (project_id or "") or branch != "main") else parsed_br
    check_from_br = (from_branch or eff_scope_branch).strip() or eff_scope_branch
    check_to_br = (to_branch or eff_scope_branch).strip() or eff_scope_branch
    check_from_src = eff_from_src or eff_source_id or parsed_src
    check_to_src = eff_to_src or eff_source_id or parsed_src
    _enforce_doc_access(
        base_proj,
        doc_key,
        account=account,
        branch=check_from_br,
        source_id=check_from_src,
        approved_only=approved_only,
    )
    if (check_to_br, check_to_src) != (check_from_br, check_from_src):
        _enforce_doc_access(
            base_proj,
            doc_key,
            account=account,
            branch=check_to_br,
            source_id=check_to_src,
            approved_only=approved_only,
        )

    try:
        from ...graphify_engine.doc_versioning import diff_document_versions_async

        return await diff_document_versions_async(
            project_id=project_id,
            doc_key=doc_key,
            from_version=from_version,
            to_version=to_version,
            branch=branch,
            from_branch=from_branch,
            to_branch=to_branch,
            source_id=eff_source_id,
            from_source_id=eff_from_src,
            to_source_id=eff_to_src,
            include_content=include_content,
            include_line_diff=include_line_diff,
            ai_summary=ai_summary,
            unit_offset=unit_offset,
            unit_limit=unit_limit,
            approved_only=approved_only,
        )
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except (KeyError, ValueError) as not_found_err:
        raise HTTPException(status_code=404, detail=str(not_found_err))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to diff document versions.")


@router.post("/documents/{doc_key}/rollback")
async def rollback_document(
    doc_key: str,
    req: RollbackDocumentRequest,
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(doc_key)
    validate_doc_version(req.target_version)
    if req.new_version is not None and req.new_version.strip():
        validate_doc_version(req.new_version.strip())

    base_proj, eff_branch, eff_source_id, eff_scope = _parse_source_route_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
        scope=req.scope,
    )
    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)

    try:
        from ...graphify_engine.doc_versioning import (
            ConflictError,
            rollback_document_version,
        )

        res = await rollback_document_version(
            project_id=base_proj,
            doc_key=doc_key,
            target_version=req.target_version,
            branch=eff_branch,
            source_id=eff_source_id,
            scope=req.scope,
            activate=req.activate,
            new_version=req.new_version,
            actor_username=actor["created_by_username"],
            actor_role=actor["actor_role"],
            actor_persona=actor["actor_persona"],
            auth_method=actor["auth_method"],
            reason=req.reason,
            expected_active_version=req.expected_active_version,
            expected_parent_version=req.expected_parent_version,
        )
        return res
    except ConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except KeyError as ke:
        raise HTTPException(status_code=404, detail=str(ke))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to rollback document version.")


@router.patch("/documents/{doc_key}")
async def patch_document(
    doc_key: str,
    req: PatchDocumentRequest,
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(doc_key)
    if req.version is not None and req.version.strip():
        validate_doc_version(req.version.strip())

    base_proj, eff_branch, eff_source_id, _ = _parse_source_route_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
    )
    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)

    try:
        from ...graphify_engine.doc_versioning import (
            ConflictError,
            update_document_metadata,
        )

        return update_document_metadata(
            project_id=base_proj,
            doc_key=doc_key,
            version=req.version,
            branch=eff_branch,
            source_id=eff_source_id,
            title=req.title,
            folder_path=req.folder_path,
            tags=req.tags,
            doc_role=req.doc_role,
            scope=req.scope,
            language=req.language,
            translation_source_ref=req.translation_source_ref,
            owner_username=req.owner_username,
            owner=req.owner,
            supersedes_doc_keys=req.supersedes_doc_keys,
            change_summary=req.change_summary,
            expected_state=req.expected_state,
            actor_username=actor["created_by_username"],
            actor_role=actor["actor_role"],
            actor_persona=actor["actor_persona"],
            auth_method=actor["auth_method"],
        )
    except ConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except KeyError as ke:
        raise HTTPException(status_code=404, detail=str(ke))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to update document metadata.")


@router.delete("/documents/{doc_key}")
async def delete_document(
    doc_key: str,
    project_id: str = "default",
    branch: str = "main",
    source_id: Optional[str] = None,
    version: Optional[str] = None,
    mode: str = "archive",
    reason: str = "",
    expected_state: Optional[str] = None,
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(doc_key)
    if version is not None and version.strip():
        validate_doc_version(version.strip())

    base_proj, eff_branch, eff_source_id, eff_scope = _parse_source_route_spec(
        project_id,
        branch=branch,
        source_id=source_id,
    )
    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)

    try:
        from ...graphify_engine.doc_versioning import (
            ConflictError,
            archive_document,
            list_document_versions,
        )

        # Look up filename beforehand so we can purge active graph nodes on archive
        filename_to_purge: Optional[str] = None
        if (mode or "archive").strip().lower() == "archive":
            try:
                vers = list_document_versions(
                    project_id=base_proj,
                    doc_key=doc_key,
                    branch=eff_branch,
                    source_id=eff_source_id,
                    include_archived=False,
                )
                for vrow in vers:
                    if version and vrow.get("version") == version:
                        filename_to_purge = vrow.get("filename")
                        break
                    if not version and vrow.get("status") == "active":
                        filename_to_purge = vrow.get("filename")
                        break
            except Exception:
                filename_to_purge = None

        res = await archive_document(
            project_id=base_proj,
            doc_key=doc_key,
            version=version,
            branch=eff_branch,
            source_id=eff_source_id,
            mode=mode,
            reason=reason,
            expected_state=expected_state,
            actor_username=actor["created_by_username"],
            actor_role=actor["actor_role"],
            actor_persona=actor["actor_persona"],
            auth_method=actor["auth_method"],
        )

        # Best-effort purge of active graph nodes when archiving
        if res.get("status") == "archived" and filename_to_purge:
            try:
                from ...graphify_engine.models import GraphDelta

                eff_graph_proj = _effective_graph_project_id(
                    base_proj,
                    res.get("source_id") if res.get("source_id") != "__default__" else eff_source_id,
                    "project_shared" if res.get("source_id") == "__shared__" else eff_scope,
                )
                store = _get_store()
                try:
                    store.sync_branch_delta(
                        project_id=eff_graph_proj,
                        branch_name=eff_branch,
                        delta=GraphDelta(project_id=base_proj, branch=eff_branch),
                        partial=True,
                        synced_files=[],
                        deleted_files=[filename_to_purge],
                        author=actor["created_by_username"],
                    )
                finally:
                    store.close()
            except Exception as ge:
                logger.debug(f"Graph node cleanup skipped on archive for {doc_key}: {ge}")

        return res
    except ConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except KeyError as ke:
        raise HTTPException(status_code=404, detail=str(ke))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to archive or deprecate document.")


@router.post("/documents/{doc_key}/restore")
async def restore_document_route(
    doc_key: str,
    req: Optional[RestoreDocumentRequest] = None,
    project_id: str = "default",
    branch: str = "main",
    source_id: Optional[str] = None,
    version: Optional[str] = None,
    reason: str = "",
    request: Request = None,
):
    _check_read_only()
    validate_doc_key(doc_key)

    eff_proj_in = (req.project_id if req and req.project_id else project_id) or "default"
    eff_br_in = (req.branch if req and req.branch else branch) or "main"
    eff_src_in = req.source_id if (req and req.source_id is not None) else source_id
    eff_ver_in = req.version if (req and req.version is not None) else version
    eff_reason = (req.reason if req and req.reason else reason) or ""

    if eff_ver_in is not None and eff_ver_in.strip():
        validate_doc_version(eff_ver_in.strip())

    base_proj, eff_branch, eff_source_id, _ = _parse_source_route_spec(
        eff_proj_in,
        branch=eff_br_in,
        source_id=eff_src_in,
    )
    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)

    try:
        from ...graphify_engine.doc_versioning import ConflictError, restore_document

        return restore_document(
            project_id=base_proj,
            doc_key=doc_key,
            version=eff_ver_in,
            branch=eff_branch,
            source_id=eff_source_id,
            actor_username=actor["created_by_username"],
            actor_role=actor["actor_role"],
            actor_persona=actor["actor_persona"],
            auth_method=actor["auth_method"],
            reason=eff_reason,
        )
    except ConflictError as ce:
        raise HTTPException(status_code=409, detail=str(ce))
    except KeyError as ke:
        raise HTTPException(status_code=404, detail=str(ke))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to restore document.")


# =====================================================================
# External Connector & Webhook Routes
# =====================================================================


@router.get("")
async def list_sources():
    return {
        "sources": [
            "github",
            "notion",
            "google_drive",
            "google_sheets",
            "google_slides",
            "onedrive",
            "web_crawler",
        ],
        "usage": {
            "ingest": "POST /sources/{source}/ingest { creds: {}, filters: {}, user_id? }",
            "webhook": "POST /sources/webhook/{source} (source-specific payload)",
        },
    }


@router.post("/{source}/ingest")
async def ingest_source(source: str, req: ingest_req, request: Request = None):
    _check_read_only()
    if source in _EXTERNAL_CONNECTORS:
        _check_odc_external_connector_blocked(source, request)
    base_proj, _eff_branch, eff_source_id, _eff_scope = _parse_source_route_spec(
        req.user_id or "default",
    )
    _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    from ...connectors import (
        github_connector,
        google_drive_connector,
        google_sheets_connector,
        google_slides_connector,
        notion_connector,
        onedrive_connector,
        web_crawler_connector,
    )

    source_map = {
        "github": github_connector,
        "notion": notion_connector,
        "google_drive": google_drive_connector,
        "google_sheets": google_sheets_connector,
        "google_slides": google_slides_connector,
        "onedrive": onedrive_connector,
        "web_crawler": web_crawler_connector,
    }

    if source not in source_map:
        raise HTTPException(
            400,
            f"unknown source: {source}. available: {list(source_map.keys())}",
        )

    try:
        src = source_map[source](user_id=req.user_id)
        await src.connect(**req.creds)
        ids = await src.ingest_all(**req.filters)
        return {"ok": True, "ingested": len(ids), "memory_ids": ids}
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to ingest external source.")


@router.post("/webhook/github")
async def github_webhook(request: Request):
    _check_read_only()
    _check_odc_external_connector_blocked("webhook.github", request)
    from ...ops.ingest import ingest_document

    event_type = request.headers.get("x-github-event", "unknown")
    payload = await request.json()

    if not payload:
        raise HTTPException(400, "no payload")

    try:
        content = ""
        meta = {"source": "github_webhook", "event": event_type}

        if event_type == "push":
            commits = payload.get("commits", [])
            content = "\n\n".join([f"{c['message']}\n{c['url']}" for c in commits])
            meta["repo"] = payload.get("repository", {}).get("full_name")
            meta["ref"] = payload.get("ref")
        elif event_type == "issues":
            issue = payload.get("issue", {})
            content = f"[{payload.get('action')}] {issue.get('title')}\n{issue.get('body', '')}"
            meta["repo"] = payload.get("repository", {}).get("full_name")
            meta["issue_number"] = issue.get("number")
        elif event_type == "pull_request":
            pr = payload.get("pull_request", {})
            content = f"[{payload.get('action')}] PR: {pr.get('title')}\n{pr.get('body', '')}"
            meta["repo"] = payload.get("repository", {}).get("full_name")
            meta["pr_number"] = pr.get("number")
        else:
            content = json.dumps(payload, indent=2)

        if content:
            result = await ingest_document("text", content, meta=meta)
            return {
                "ok": True,
                "memory_id": result.get("root_memory_id"),
                "event": event_type,
            }
        return {"ok": True, "skipped": True, "reason": "no content"}
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to process GitHub webhook.")


@router.post("/webhook/notion")
async def notion_webhook(request: Request):
    _check_read_only()
    _check_odc_external_connector_blocked("webhook.notion", request)
    from ...ops.ingest import ingest_document

    payload = await request.json()

    try:
        content = json.dumps(payload, indent=2)
        result = await ingest_document("text", content, meta={"source": "notion_webhook"})
        return {"ok": True, "memory_id": result.get("root_memory_id")}
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to process Notion webhook.")
