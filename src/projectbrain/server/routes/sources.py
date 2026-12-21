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

import base64
import inspect
import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict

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
from .auth import _log_audit, _require_capability, _resolve_token, extract_bearer_token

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
    try:
        return int(os.getenv("PB_MAX_PDF_PAGES", "500") or 500)
    except ValueError:
        return 500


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
    actor = _extract_actor(account, fallback_author=author)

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
                    "folder_path": (folder_path or "/").strip() or "/",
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
    actor = _extract_actor(account)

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
        for uf in files:
            safe_name = Path(uf.filename or "uploaded_file").name
            data = await uf.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"Payload Too Large: '{safe_name}' exceeds {max_mb}MB limit",
                )
            if safe_name.lower().endswith(".zip"):
                # Explicitly enforce ZIP bomb / Zip Slip / symlink guard -> HTTP 400
                validate_zip_archive(data)
            file_tuples.append((safe_name, data))

        try:
            res = await upload_batch_documents(
                files=file_tuples,
                project_id=base_proj,
                branch=eff_branch,
                source_id=eff_source_id,
                scope=eff_scope,
                doc_role=eff_doc_role,
                folder_path=(folder_path or "/").strip() or "/",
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

        return {
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": eff_source_id,
            "scope": eff_scope,
            **res,
        }
    except HTTPException:
        raise
    except Exception as e:
        return _sanitized_500_response(e, "Failed to process batch upload.")


class FolderScanRequest(BaseModel):
    folder_path: str
    project_id: str = "default"
    source_id: Optional[str] = None
    recursive: bool = True
    max_files: int = 500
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


def _resolve_safe_existing_folder(raw_folder_path: str) -> Path:
    """Resolve an existing local/workspace directory safely while blocking traversal, symlinks, and sensitive paths."""
    from ...graphify_engine.hub_bootstrap import _check_forbidden_path

    p_str = str(raw_folder_path or "").strip()
    if not p_str or "\x00" in p_str:
        raise HTTPException(status_code=400, detail="folder_path is required")
    norm_slashes = p_str.replace("\\", "/")
    raw_path = Path(p_str)
    if ".." in raw_path.parts or ".." in norm_slashes.split("/"):
        raise HTTPException(status_code=400, detail="Path traversal ('..') is not allowed in folder_path")

    cwd = Path.cwd().resolve()
    try:
        cand = raw_path.expanduser() if raw_path.is_absolute() else (cwd / raw_path)
        if cand.is_symlink():
            raise HTTPException(status_code=400, detail="Symlink folder_path is not permitted")
        resolved = cand.resolve()
        _check_forbidden_path(p_str, resolved)
    except HTTPException:
        raise
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    if not resolved.exists() or not resolved.is_dir():
        raise HTTPException(status_code=404, detail=f"Folder does not exist: {p_str}")
    return resolved


def _resolve_selected_folder_file(root_dir: Path, rel_path: str) -> Path:
    """Resolve a user-ticked relative path strictly inside `root_dir`, rejecting traversal and symlinks."""
    rel_clean = str(rel_path or "").replace("\\", "/").strip()
    if (
        not rel_clean
        or "\x00" in rel_clean
        or rel_clean.startswith("/")
        or (len(rel_clean) >= 2 and rel_clean[1] == ":")
    ):
        raise HTTPException(status_code=400, detail=f"Invalid relative file path: '{rel_path}'")

    parts = [p for p in Path(rel_clean).parts if p not in ("", ".")]
    if not parts or ".." in parts:
        raise HTTPException(status_code=400, detail=f"Path traversal blocked for '{rel_path}'")

    curr = root_dir
    for part in parts:
        curr = curr / part
        if curr.is_symlink():
            raise HTTPException(status_code=400, detail=f"Symlinks are not permitted: '{rel_path}'")

    resolved = curr.resolve()
    if not resolved.is_relative_to(root_dir):
        raise HTTPException(status_code=400, detail=f"Path escapes selected folder: '{rel_path}'")
    if not resolved.exists() or not resolved.is_file():
        raise HTTPException(status_code=404, detail=f"Selected file does not exist: '{rel_path}'")
    return resolved


def _scan_existing_folder(
    root_dir: Path,
    *,
    recursive: bool,
    max_files: int,
    include_unsupported: bool,
) -> Dict[str, Any]:
    """Enumerate files under `root_dir` for selective checkbox RAG ingestion."""
    max_mb = float(os.getenv("PB_MAX_UPLOAD_MB", "50"))
    max_bytes = int(max_mb * 1024 * 1024)
    cap = max(1, min(2000, int(max_files or 500)))

    items: List[Dict[str, Any]] = []
    ext_counts: Dict[str, int] = {}
    total_scanned = 0
    supported_count = 0
    truncated = False

    def _walk(curr_dir: Path) -> None:
        nonlocal total_scanned, supported_count, truncated
        if len(items) >= cap:
            truncated = True
            return
        try:
            entries = sorted(curr_dir.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for entry in entries:
            if len(items) >= cap:
                truncated = True
                return
            if entry.is_symlink():
                continue
            name = entry.name
            if entry.is_dir():
                if not recursive:
                    continue
                if name in _FOLDER_SKIP_DIRS or name.startswith("."):
                    continue
                if entry.resolve().is_relative_to(root_dir):
                    _walk(entry)
                continue
            if not entry.is_file() or name.startswith("."):
                continue
            try:
                resolved_file = entry.resolve()
                if not resolved_file.is_relative_to(root_dir):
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

            if is_supported:
                supported_count += 1
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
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
                }
            )

    _walk(root_dir)
    items.sort(key=lambda it: (not it["supported"], it["relative_path"].lower()))
    return {
        "folder_path": str(root_dir),
        "total_scanned": total_scanned,
        "supported_count": supported_count,
        "truncated": truncated,
        "allowed_extensions": sorted(ALLOWED_UPLOAD_EXTENSIONS),
        "max_upload_mb": max_mb,
        "extension_counts": dict(sorted(ext_counts.items())),
        "files": items,
    }


@router.post("/folder-scan")
async def scan_local_folder(req: FolderScanRequest, request: Request = None):
    """Scan an existing directory so users can tick-select files before RAG parsing & ingestion."""
    base_proj, _, eff_source_id, _ = _parse_source_route_spec(
        req.project_id,
        source_id=req.source_id,
    )
    _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    root_dir = _resolve_safe_existing_folder(req.folder_path)
    scan_res = _scan_existing_folder(
        root_dir,
        recursive=req.recursive,
        max_files=req.max_files,
        include_unsupported=req.include_unsupported,
    )
    return {
        "status": "ok",
        "project_id": base_proj,
        "source_id": eff_source_id,
        **scan_res,
    }


@router.post("/ingest-folder")
async def ingest_selected_folder_files(req: FolderIngestRequest, request: Request = None):
    """Ingest user-ticked files from an existing local/workspace directory into Document Hub & Silent RAG."""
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

    account = _require_capability(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    actor = _extract_actor(account)

    root_dir = _resolve_safe_existing_folder(req.local_folder_path)
    max_mb = float(os.getenv("PB_MAX_UPLOAD_MB", "50"))
    max_bytes = int(max_mb * 1024 * 1024)

    file_tuples: List[Tuple[str, bytes]] = []
    rel_paths: List[str] = []
    seen_rel: set[str] = set()

    for raw_rel in req.selected_files:
        rel_norm = str(raw_rel or "").replace("\\", "/").strip().lstrip("/")
        if not rel_norm or rel_norm in seen_rel:
            continue
        seen_rel.add(rel_norm)
        resolved_file = _resolve_selected_folder_file(root_dir, rel_norm)
        size_bytes = resolved_file.stat().st_size
        if size_bytes > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Payload Too Large: '{rel_norm}' exceeds {max_mb}MB limit",
            )
        data = resolved_file.read_bytes()
        file_tuples.append((resolved_file.name, data))
        rel_paths.append(rel_norm)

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
            "local_folder_path": str(root_dir),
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
    tag: Optional[str] = None,
    folder_path: Optional[str] = None,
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
    from ...graphify_engine.doc_scope_engine import resolve_effective_doc_scope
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
    parsed_doc_keys: Optional[List[str]] = (
        [k.strip() for k in doc_keys.split(",") if k.strip()]
        if doc_keys is not None and doc_keys.strip()
        else None
    )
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
            tag=tag,
            folder_path=folder_path,
            language=language,
            q_filter=q,
            approved_only=approved_only,
        )
        should_scope = (
            account is not None
            or eff_ws_id is not None
            or bool(parsed_doc_keys)
            or _has_active_doc_acl(base_proj)
        )
        active_scope: Optional[Dict[str, Any]] = None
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
                doc_keys=parsed_doc_keys,
                use_active_working_set=False,
                approved_only=approved_only,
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
        else:
            distinct_keys = {
                str(d.get("doc_key") or "").strip()
                for d in docs
                if str(d.get("doc_key") or "").strip()
            }
            total_project_docs = len(distinct_keys)
            authorized_docs_count = len(distinct_keys)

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
