# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""REST, SSE, and WebSocket routes for Project-Brain Dynamic Workflows.

Implements Phase 2 API surface:
- Client runner enrollment, registration (single-use token + CIDR), listing,
  approval/policy governance (Admin/PM + ``validate_pm_target_scope``), and
  ``< 2s`` Kill Switch revocation.
- Outbound-only runner callbacks & HTTP Long-Poll fallback authenticated by
  ``Authorization: Bearer pb_cli_*`` + ``X-PB-Task-Lease`` (single-use lease).
- Workflow definitions, built-in template cloning, immutable versions, runs,
  ``Last-Event-ID`` SSE run streams, kill switches, approvals, audit logs, and
  project-jailed artifact downloads (``nosniff`` + ``attachment``).
- Standalone WebSocket runner hub endpoint ``WS /ws/clients/connect`` with
  query-token rejection, CIDR allowlist, and 5-second auth timeout.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ...core.config import pb_getenv
from ...gateway.db_tx import fetchall, fetchone
from ...workflows.artifacts import ArtifactError, _get_max_artifact_bytes, open_artifact_jailed
from ...workflows.client_registry import (
    ClientRegistryError,
    _get_allowed_client_cidrs,
    approve_client,
    get_client,
    get_client_hub,
    register_client,
    revoke_client,
    update_client_policy,
)
from ...workflows.codevista_capability import get_codevista_capability_descriptors
from ...workflows.dag_engine import get_workflow_engine
from ...workflows.lease import (
    CLIENT_TOKEN_PREFIX,
    DEFAULT_ENROLLMENT_TTL_SECONDS,
    LeaseSecurityError,
    append_audit_log,
    check_client_ip_allowed,
    mint_enrollment_token,
)
from ...workflows.schema import WorkflowSchemaError, get_default_workflow_templates
from ...workflows.session_vault import (
    SessionVaultError,
    delete_session_secret,
    list_session_secrets,
    put_session_secret,
)
from ...workflows.store import (
    WorkflowStoreError,
    clone_workflow_template,
    create_workflow,
    delete_workflow,
    get_approval,
    get_run,
    get_workflow,
    list_approvals,
    list_audit_logs,
    list_runs,
    list_workflow_versions,
    list_workflows,
    update_workflow_version,
)
from ..security_guards import sanitize_download_filename
from .auth import (
    _ROLE_RANK,
    _client_ip,
    _is_trusted_proxy,
    _record_capability_denial,
    _require_capability,
    _resolve_token,
    ensure_auth_schema,
    extract_bearer_token,
    is_project_allowed,
)

logger = logging.getLogger("projectbrain.server.routes.workflows")

router = APIRouter(prefix="/workflows", tags=["workflows"])
ws_router = APIRouter(tags=["workflows-ws"])

_QUERY_TOKEN_PARAMS: Tuple[str, ...] = ("token", "access_token", "api_key")
_WS_AUTH_TIMEOUT_SEC: float = 5.0
_MAX_POLL_TIMEOUT_SEC: float = 30.0
_MAX_POLL_ITEMS: int = 20

_WF_DESIGNER_ALLOWED_PRESETS: frozenset[str] = frozenset(
    {"admin", "pm", "tech_lead", "ba", "qc"}
)
_WF_RUNNER_ALLOWED_PRESETS: frozenset[str] = frozenset(
    {"admin", "pm", "tech_lead", "ba", "qc"}
)
_WF_CLIENT_MGR_ALLOWED_PRESETS: frozenset[str] = frozenset({"admin", "pm"})
_WF_APPROVER_ALLOWED_PRESETS: frozenset[str] = frozenset({"admin", "pm"})

_NO_STORE_HEADERS = {"Cache-Control": "private, no-store"}


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class EnrollmentTokenCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    ttl_sec: int = DEFAULT_ENROLLMENT_TTL_SECONDS


class ClientRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str
    enrollment_token: str
    display_name: Optional[str] = None
    hostname: str = ""
    os_name: str = "windows"
    os: Optional[str] = None
    runner_version: str = ""
    transport: str = "ws"
    capabilities: List[Dict[str, Any]] = Field(default_factory=list)
    tags: Optional[List[str]] = None
    project_ids: Optional[List[str]] = None
    max_concurrency: int = 4


class ClientApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_projects: List[str]
    allowed_url_prefixes: List[str] = Field(default_factory=list)


class ClientRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = ""


class ClientPolicyPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_projects: Optional[List[str]] = None
    allowed_url_prefixes: Optional[List[str]] = None
    capability_overrides: Optional[Dict[str, Dict[str, Any]]] = None
    status: Optional[str] = None


class ClientHeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_jobs: int = 0
    paused: bool = False
    transport: Optional[str] = None
    capabilities: Optional[List[Dict[str, Any]]] = None


class ClientPollRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timeout_sec: Optional[float] = None
    wait_sec: Optional[float] = None
    max_items: int = 10
    client_id: Optional[str] = None
    active_jobs: Optional[int] = None
    paused: Optional[bool] = None
    capabilities: Optional[List[Dict[str, Any]]] = None
    tags: Optional[List[str]] = None
    project_ids: Optional[List[str]] = None
    runner_version: Optional[str] = None
    os: Optional[str] = None
    hostname: Optional[str] = None
    ts: Optional[int] = None


class TaskAckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = "accepted"
    reason: Optional[str] = None
    client_id: Optional[str] = None
    step_run_id: Optional[str] = None
    meta: Optional[Dict[str, Any]] = None
    ts: Optional[int] = None


class TaskLogRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str
    level: str = "info"
    client_id: Optional[str] = None
    step_run_id: Optional[str] = None
    ts: Optional[int] = None
    extra: Optional[Dict[str, Any]] = None


class TaskCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    output: Any = None
    error: Optional[str] = None
    client_id: Optional[str] = None
    step_run_id: Optional[str] = None
    artifacts: Optional[List[Dict[str, Any]]] = None
    ts: Optional[int] = None
    error_code: Optional[str] = None
    error_detail: Optional[str] = None
    duration_ms: Optional[int] = None


class WorkflowCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    name: str
    description: str = ""
    dag: Dict[str, Any]
    template_category: str = ""
    is_template: bool = False
    variables_schema: Optional[Dict[str, Any]] = None
    slug: Optional[str] = None
    status: str = "active"
    change_note: str = "Initial version"


class WorkflowUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    dag: Dict[str, Any]
    name: Optional[str] = None
    description: Optional[str] = None
    variables_schema: Optional[Dict[str, Any]] = None
    change_note: str = ""
    status: Optional[str] = None


class WorkflowCloneTemplateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    name: Optional[str] = None
    description: Optional[str] = None


class WorkflowRunStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    trigger_input: Optional[Dict[str, Any]] = None
    input: Optional[Dict[str, Any]] = None
    version: Optional[int] = None
    trigger_type: str = "manual"


class WorkflowRunKillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = "killed_by_operator"


class ApprovalDecideRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str
    comment: str = ""
    decision_note: Optional[str] = None


class SessionSecretPutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    value: str
    label: str = ""


# ---------------------------------------------------------------------------
# Error & Request Helpers
# ---------------------------------------------------------------------------


def _http_err(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=int(status_code),
        detail={"error": code, "message": message},
    )


def _map_domain_error(exc: Exception) -> HTTPException:
    if isinstance(
        exc,
        (
            ClientRegistryError,
            WorkflowStoreError,
            LeaseSecurityError,
            ArtifactError,
            SessionVaultError,
        ),
    ):
        return _http_err(exc.status_code, exc.code, str(exc))
    if isinstance(exc, WorkflowSchemaError):
        return _http_err(400, exc.code, str(exc))
    if isinstance(exc, ValueError):
        return _http_err(400, "invalid_request", str(exc))
    raise exc


def _count_pending_approvals(project_id: str) -> int:
    row = fetchone(
        "SELECT COUNT(*) AS cnt FROM workflow_approvals "
        "WHERE project_id = ? AND status = 'pending'",
        (project_id,),
    )
    try:
        return int((row or {}).get("cnt") or 0)
    except (TypeError, ValueError):
        return 0


def _enrich_approval_rows(
    project_id: str,
    rows: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    if not rows:
        return []
    unique_run_ids = list(
        {str(r.get("run_id") or "").strip() for r in rows if r.get("run_id")}
    )
    name_map: Dict[str, Tuple[str, str]] = {}
    for idx in range(0, len(unique_run_ids), 200):
        chunk = unique_run_ids[idx : idx + 200]
        placeholders = ",".join("?" for _ in chunk)
        joined_rows = fetchall(
            "SELECT r.run_id, r.workflow_id, d.name AS workflow_name "
            "FROM workflow_runs r "
            "LEFT JOIN workflow_definitions d "
            "ON d.workflow_id = r.workflow_id AND d.project_id = r.project_id "
            f"WHERE r.project_id = ? AND r.run_id IN ({placeholders})",
            (project_id, *chunk),
        )
        for jr in joined_rows or ():
            rid = str(jr.get("run_id") or "").strip()
            if rid:
                name_map[rid] = (
                    str(jr.get("workflow_id") or "").strip(),
                    str(jr.get("workflow_name") or "").strip(),
                )

    enriched: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        raw_summary = item.get("request_summary")
        summary = dict(raw_summary) if isinstance(raw_summary, dict) else {}
        wf_id, wf_name = name_map.get(str(item.get("run_id") or "").strip(), ("", ""))
        if not wf_name:
            wf_name = str(
                item.get("workflow_name")
                or summary.get("workflow_name")
                or summary.get("workflow")
                or ""
            ).strip()
        if wf_id and not item.get("workflow_id"):
            item["workflow_id"] = wf_id
        item["workflow_name"] = wf_name
        if wf_name and not summary.get("workflow_name"):
            summary["workflow_name"] = wf_name
        item["request_summary"] = summary
        enriched.append(item)
    return enriched


def _reject_query_token_params(request: Optional[Request]) -> None:
    """Enforce INV-WF-12: reject bearer/API tokens passed in URL query string."""
    if request is None:
        return
    if any(param in request.query_params for param in _QUERY_TOKEN_PARAMS):
        raise _http_err(
            400,
            "query_token_forbidden",
            "Use Authorization header instead of query token.",
        )


def _has_ws_query_token_params(websocket: WebSocket) -> bool:
    return any(param in websocket.query_params for param in _QUERY_TOKEN_PARAMS)


def _extract_ws_client_ip(websocket: WebSocket) -> str:
    peer_host = (
        str(websocket.client.host)[:64]
        if (websocket.client and websocket.client.host)
        else ""
    )
    trusted_proxies = (os.getenv("PB_TRUSTED_PROXIES") or "").strip()
    if peer_host and trusted_proxies and _is_trusted_proxy(peer_host, trusted_proxies):
        xff = (websocket.headers.get("X-Forwarded-For") or "").strip()
        if xff:
            hops = [h.strip() for h in xff.split(",") if h.strip()]
            for hop in reversed(hops):
                if not _is_trusted_proxy(hop, trusted_proxies):
                    return hop[:64]
            if hops:
                return hops[0][:64]
    return peer_host


def _extract_http_client_ip(request: Request) -> str:
    return str(_client_ip(request) or "").strip()


def _is_client_portal_account(account: Dict[str, Any]) -> bool:
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    caps = {str(c).strip() for c in (account.get("capabilities") or ())}
    persona = str(account.get("primary_persona") or "").strip().lower()
    preset = str(account.get("role_preset") or "").strip().lower()
    return "portal:only" in caps or persona == "client" or preset == "client"


def _effective_preset(account: Dict[str, Any]) -> str:
    preset = str(account.get("role_preset") or "").strip().lower()
    if preset:
        return preset
    return str(account.get("primary_persona") or "").strip().lower()


def _actor_fields(account: Dict[str, Any]) -> Tuple[str, str, str, Tuple[str, ...]]:
    username = str(account.get("username") or "").strip() or "system"
    role = str(account.get("role") or "reader").strip().lower()
    persona = str(
        account.get("active_persona") or account.get("primary_persona") or role
    ).strip().lower()
    caps = tuple(str(c).strip() for c in (account.get("capabilities") or ()))
    return username, role, persona, caps


def _actor_allowed_project_set(account: Dict[str, Any]) -> Optional[Set[str]]:
    role = str(account.get("role") or "").strip().lower()
    raw = str(account.get("allowed_projects") or "").strip()
    if role == "admin" and (not raw or raw == "*"):
        return None
    if not raw or raw == "__none__":
        return set()
    return {item.strip() for item in raw.split(",") if item.strip()}


def _authenticate_internal_account(request: Request) -> Dict[str, Any]:
    """Authenticate an internal non-client account without requiring project_id yet."""
    ensure_auth_schema()
    token = extract_bearer_token(request)
    if not token:
        raise _http_err(401, "auth_required", "Authentication required.")
    account = _resolve_token(token, allow_suspended=True, touch_timestamps=True)
    if not account or account.get("status") == "disabled":
        raise _http_err(401, "invalid_token", "Invalid or expired token.")
    if account.get("status") == "suspended":
        raise _http_err(403, "account_suspended", "Account is suspended.")
    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot access workflow endpoints."
        _record_capability_denial(
            account,
            request,
            project_id=None,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise _http_err(403, "client_portal_blocked", detail)
    if str(account.get("allowed_projects") or "").strip() == "__none__":
        detail = "Permission denied: Account has no allowed projects ('__none__')."
        _record_capability_denial(
            account,
            request,
            project_id=None,
            source_id=None,
            reason="project_scope_none",
            detail=detail,
        )
        raise _http_err(403, "project_scope_none", detail)
    return account


def _require_wf_role_cap(
    request: Request,
    project_id: Optional[str],
    *,
    min_role: str,
    capability: Optional[str],
    allowed_presets: Optional[frozenset[str]],
    reason_code: str,
    deny_message: str,
    require_project: bool = True,
) -> Dict[str, Any]:
    eff_project = (
        project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    )
    if require_project and not eff_project:
        raise _http_err(400, "invalid_project_id", "project_id is required.")

    account = _require_capability(
        request,
        min_role=min_role,
        capability=capability,
        project_id=eff_project,
        require_auth=True,
    )
    if account is None:
        raise _http_err(401, "auth_required", "Authentication required.")

    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot access workflow endpoints."
        _record_capability_denial(
            account,
            request,
            project_id=eff_project,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise _http_err(403, "client_portal_blocked", detail)

    role = str(account.get("role") or "reader").strip().lower()
    caps = {str(c).strip() for c in (account.get("capabilities") or ())}
    eff_preset = _effective_preset(account)

    if _ROLE_RANK.get(role, 0) < _ROLE_RANK.get(min_role, 1):
        _record_capability_denial(
            account,
            request,
            project_id=eff_project,
            source_id=None,
            reason=reason_code,
            detail=deny_message,
        )
        raise _http_err(403, reason_code, deny_message)

    if role != "admin":
        if capability and capability not in caps:
            _record_capability_denial(
                account,
                request,
                project_id=eff_project,
                source_id=None,
                reason=reason_code,
                detail=deny_message,
            )
            raise _http_err(403, reason_code, deny_message)
        if allowed_presets is not None and eff_preset not in allowed_presets:
            _record_capability_denial(
                account,
                request,
                project_id=eff_project,
                source_id=None,
                reason=reason_code,
                detail=deny_message,
            )
            raise _http_err(403, reason_code, deny_message)

    if eff_project and not is_project_allowed(eff_project, account.get("allowed_projects")):
        detail = f"Permission denied: Account is not authorized for project '{eff_project}'."
        _record_capability_denial(
            account,
            request,
            project_id=eff_project,
            source_id=None,
            reason="project_not_allowed",
            detail=detail,
        )
        raise _http_err(403, "project_not_allowed", detail)

    return account


def _require_wf_designer(request: Request, project_id: str) -> Dict[str, Any]:
    return _require_wf_role_cap(
        request,
        project_id,
        min_role="collaborator",
        capability="workflow:design",
        allowed_presets=_WF_DESIGNER_ALLOWED_PRESETS,
        reason_code="workflow_design_forbidden",
        deny_message="Permission denied: Requires admin, pm, tech_lead, ba, or qc with 'workflow:design'.",
    )


def _require_wf_runner(request: Request, project_id: str) -> Dict[str, Any]:
    return _require_wf_role_cap(
        request,
        project_id,
        min_role="collaborator",
        capability="workflow:run",
        allowed_presets=_WF_RUNNER_ALLOWED_PRESETS,
        reason_code="workflow_run_forbidden",
        deny_message="Permission denied: Requires admin, pm, tech_lead, ba, or qc with 'workflow:run'.",
    )


def _require_wf_client_mgr(
    request: Request,
    project_id: Optional[str] = None,
    *,
    require_project: bool = True,
) -> Dict[str, Any]:
    return _require_wf_role_cap(
        request,
        project_id,
        min_role="collaborator",
        capability="workflow:manage_clients",
        allowed_presets=_WF_CLIENT_MGR_ALLOWED_PRESETS,
        reason_code="workflow_manage_clients_forbidden",
        deny_message="Permission denied: Requires admin or pm with 'workflow:manage_clients'.",
        require_project=require_project,
    )


def _require_wf_client_mgr_identity(request: Request) -> Dict[str, Any]:
    """Verify caller is admin or pm with ``workflow:manage_clients`` (scope checked per target)."""
    account = _authenticate_internal_account(request)
    role = str(account.get("role") or "reader").strip().lower()
    caps = {str(c).strip() for c in (account.get("capabilities") or ())}
    eff_preset = _effective_preset(account)

    if role != "admin" and (
        _ROLE_RANK.get(role, 0) < _ROLE_RANK.get("collaborator", 2)
        or "workflow:manage_clients" not in caps
        or eff_preset not in _WF_CLIENT_MGR_ALLOWED_PRESETS
    ):
        detail = "Permission denied: Requires admin or pm with 'workflow:manage_clients'."
        _record_capability_denial(
            account,
            request,
            project_id=None,
            source_id=None,
            reason="workflow_manage_clients_forbidden",
            detail=detail,
        )
        raise _http_err(403, "workflow_manage_clients_forbidden", detail)
    return account


def _require_wf_approver(request: Request, project_id: str) -> Dict[str, Any]:
    return _require_wf_role_cap(
        request,
        project_id,
        min_role="collaborator",
        capability="workflow:approve_high_risk",
        allowed_presets=_WF_APPROVER_ALLOWED_PRESETS,
        reason_code="workflow_approve_forbidden",
        deny_message="Permission denied: Requires admin or pm with 'workflow:approve_high_risk'.",
    )


def _require_wf_viewer(request: Request, project_id: str) -> Dict[str, Any]:
    return _require_wf_role_cap(
        request,
        project_id,
        min_role="reader",
        capability=None,
        allowed_presets=None,
        reason_code="workflow_view_forbidden",
        deny_message="Permission denied: Authorized project membership required.",
    )


def _require_wf_runner_or_client_mgr(request: Request, project_id: str) -> Dict[str, Any]:
    """Allow either workflow runner (admin/pm/tech_lead/ba/qc) or client manager (admin/pm)."""
    account = _require_wf_viewer(request, project_id)
    role = str(account.get("role") or "reader").strip().lower()
    if role == "admin":
        return account
    caps = {str(c).strip() for c in (account.get("capabilities") or ())}
    eff_preset = _effective_preset(account)
    is_runner = (
        _ROLE_RANK.get(role, 0) >= _ROLE_RANK.get("collaborator", 2)
        and "workflow:run" in caps
        and eff_preset in _WF_RUNNER_ALLOWED_PRESETS
    )
    is_mgr = (
        _ROLE_RANK.get(role, 0) >= _ROLE_RANK.get("collaborator", 2)
        and "workflow:manage_clients" in caps
        and eff_preset in _WF_CLIENT_MGR_ALLOWED_PRESETS
    )
    if not (is_runner or is_mgr):
        detail = "Permission denied: Requires 'workflow:run' or 'workflow:manage_clients' capability."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="workflow_kill_forbidden",
            detail=detail,
        )
        raise _http_err(403, "workflow_kill_forbidden", detail)
    return account


def _authenticate_runner_request(request: Request, client_id: str) -> Dict[str, Any]:
    """Authenticate an outbound runner callback strictly via ``Authorization: Bearer pb_cli_*``."""
    _reject_query_token_params(request)
    auth_header = (request.headers.get("Authorization") or "").strip()
    if not auth_header.lower().startswith("bearer "):
        raise _http_err(
            401,
            "missing_client_token",
            "Authorization: Bearer pb_cli_... header is required.",
        )
    raw_token = auth_header[7:].strip()
    if not raw_token or not raw_token.startswith(CLIENT_TOKEN_PREFIX):
        raise _http_err(
            401,
            "invalid_client_token",
            "Bearer token must be a valid pb_cli_* client token.",
        )
    client_ip = _extract_http_client_ip(request)
    try:
        return get_client_hub().authenticate_client(client_id, raw_token, client_ip)
    except ClientRegistryError as exc:
        raise _map_domain_error(exc) from exc


def _extract_lease_token(request: Request) -> str:
    lease = (
        request.headers.get("X-PB-Task-Lease")
        or request.headers.get("X-PB-Lease")
        or ""
    ).strip()
    if not lease:
        raise _http_err(
            401,
            "missing_task_lease",
            "X-PB-Task-Lease header is required.",
        )
    return lease


async def _read_bounded_bytes(request: Request, max_bytes: int) -> bytes:
    """Read raw request body without buffering unbounded payloads into RAM."""
    content_length = (request.headers.get("content-length") or "").strip()
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise _http_err(
                    413,
                    "artifact_too_large",
                    f"Artifact size exceeds limit of {max_bytes} bytes.",
                )
        except ValueError:
            pass

    chunks: List[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise _http_err(
                413,
                "artifact_too_large",
                f"Artifact size exceeds limit of {max_bytes} bytes.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _read_bounded_upload_file(upload_file: Any, max_bytes: int) -> bytes:
    chunks: List[bytes] = []
    total = 0
    chunk_size = 65536
    while True:
        chunk = await upload_file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise _http_err(
                413,
                "artifact_too_large",
                f"Artifact size exceeds limit of {max_bytes} bytes.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# 1. Client & Capability Management Endpoints
# ---------------------------------------------------------------------------


@router.post("/clients/enrollment-tokens", status_code=201)
async def create_enrollment_token(req: EnrollmentTokenCreateRequest, request: Request):
    account = _require_wf_client_mgr(request, req.project_id)
    actor_username, actor_role, _, _ = _actor_fields(account)
    try:
        raw_token, row = mint_enrollment_token(
            project_id=req.project_id.strip(),
            created_by=actor_username,
            ttl_sec=int(req.ttl_sec),
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc

    append_audit_log(
        event_type="client.enrollment_token_minted",
        outcome="ok",
        project_id=row["project_id"],
        actor_username=actor_username,
        actor_role=actor_role,
        details={"token_id": row["token_id"], "expires_at": row["expires_at"]},
        ip_address=_extract_http_client_ip(request) or None,
    )
    return {
        "token_id": row["token_id"],
        "enrollment_token": raw_token,
        "project_id": row["project_id"],
        "expires_at": row["expires_at"],
    }


@router.post("/clients/register", status_code=201)
async def register_client_endpoint(req: ClientRegisterRequest, request: Request):
    _reject_query_token_params(request)
    client_ip = _extract_http_client_ip(request)
    try:
        res = register_client(
            client_id=req.client_id,
            enrollment_token=req.enrollment_token,
            display_name=req.display_name,
            hostname=req.hostname,
            os_name=req.os_name,
            runner_version=req.runner_version,
            transport=req.transport,
            capabilities=req.capabilities,
            client_ip=client_ip,
            tags=req.tags,
            max_concurrency=req.max_concurrency,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc

    return {
        "client": res["client"],
        "client_token": res["client_token"],
    }


@router.get("/clients")
async def list_clients_endpoint(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    include_capabilities: bool = Query(default=True),
):
    clean_proj = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    if clean_proj is not None:
        _require_wf_viewer(request, clean_proj)
        clients = get_client_hub().list_clients(
            project_id=clean_proj,
            include_capabilities=include_capabilities,
        )
        return {"clients": clients, "project_id": clean_proj}

    account = _authenticate_internal_account(request)
    allowed_set = _actor_allowed_project_set(account)
    all_clients = get_client_hub().list_clients(
        project_id=None,
        include_capabilities=include_capabilities,
    )
    if allowed_set is not None:
        filtered = [
            c
            for c in all_clients
            if set(c.get("allowed_projects") or ()).intersection(allowed_set)
        ]
        return {"clients": filtered}
    return {"clients": all_clients}


@router.post("/clients/{client_id}/approve")
async def approve_client_endpoint(
    client_id: str,
    req: ClientApproveRequest,
    request: Request,
):
    account = _require_wf_client_mgr_identity(request)
    actor_username, actor_role, _, _ = _actor_fields(account)
    actor_allowed = _actor_allowed_project_set(account)
    try:
        updated = approve_client(
            client_id,
            allowed_projects=req.allowed_projects,
            allowed_url_prefixes=req.allowed_url_prefixes,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_allowed_projects=actor_allowed if actor_allowed is not None else (),
            ip_address=_extract_http_client_ip(request) or None,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {"client": updated, **updated}


@router.post("/clients/{client_id}/revoke")
async def revoke_client_endpoint(
    client_id: str,
    request: Request,
    req: Optional[ClientRevokeRequest] = None,
):
    account = _require_wf_client_mgr_identity(request)
    actor_username, actor_role, _, _ = _actor_fields(account)
    actor_allowed = _actor_allowed_project_set(account)
    reason = req.reason if req is not None else ""
    try:
        result = await revoke_client(
            client_id,
            actor_username=actor_username,
            actor_role=actor_role,
            reason=reason,
            actor_allowed_projects=actor_allowed if actor_allowed is not None else None,
            ip_address=_extract_http_client_ip(request) or None,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {"client": result, **result}


@router.patch("/clients/{client_id}/policy")
async def update_client_policy_endpoint(
    client_id: str,
    req: ClientPolicyPatchRequest,
    request: Request,
):
    account = _require_wf_client_mgr_identity(request)
    actor_username, actor_role, _, _ = _actor_fields(account)
    actor_allowed = _actor_allowed_project_set(account)
    try:
        updated = update_client_policy(
            client_id,
            allowed_projects=req.allowed_projects,
            allowed_url_prefixes=req.allowed_url_prefixes,
            capability_overrides=req.capability_overrides,
            status=req.status,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_allowed_projects=actor_allowed if actor_allowed is not None else (),
            ip_address=_extract_http_client_ip(request) or None,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {"client": updated, **updated}


@router.get("/capabilities")
async def list_capabilities_endpoint(
    request: Request,
    project_id: str = Query(...),
):
    _require_wf_viewer(request, project_id)
    clean_proj = project_id.strip()
    try:
        caps = get_client_hub().list_effective_capabilities(clean_proj)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {
        "project_id": clean_proj,
        "capabilities": caps,
        "optional_client_templates": get_codevista_capability_descriptors(),
        "templates": get_default_workflow_templates(),
    }


# ---------------------------------------------------------------------------
# 2. Runner Outbound Callbacks & Long-Poll Fallback
# ---------------------------------------------------------------------------


@router.post("/clients/{client_id}/heartbeat")
async def client_heartbeat_endpoint(
    client_id: str,
    request: Request,
    req: Optional[ClientHeartbeatRequest] = None,
):
    _authenticate_runner_request(request, client_id)
    body = req or ClientHeartbeatRequest()
    try:
        updated = get_client_hub().record_heartbeat(
            client_id,
            active_jobs=body.active_jobs,
            paused=body.paused,
            transport=body.transport,
            client_ip=_extract_http_client_ip(request),
            capabilities=body.capabilities,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {"ok": True, "client": updated}


@router.post("/clients/{client_id}/poll")
async def client_poll_endpoint(
    client_id: str,
    request: Request,
    req: Optional[ClientPollRequest] = None,
):
    _authenticate_runner_request(request, client_id)
    body = req or ClientPollRequest()
    raw_timeout = body.timeout_sec if body.timeout_sec is not None else (
        body.wait_sec if body.wait_sec is not None else 15.0
    )
    eff_timeout = max(0.0, min(float(raw_timeout), _MAX_POLL_TIMEOUT_SEC))
    eff_max_items = max(1, min(int(body.max_items), _MAX_POLL_ITEMS))
    try:
        items = await get_client_hub().poll_tasks(
            client_id,
            timeout_sec=eff_timeout,
            max_items=eff_max_items,
            active_jobs=body.active_jobs,
            paused=body.paused,
            capabilities=body.capabilities,
            tags=body.tags,
            runner_version=body.runner_version,
            client_ip=_extract_http_client_ip(request),
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc

    tasks = [it for it in items if it.get("type") == "task.dispatch"]
    controls = [it for it in items if str(it.get("type") or "").startswith("control.")]
    return {
        "items": items,
        "tasks": tasks,
        "controls": controls,
        "count": len(items),
    }


@router.post("/clients/{client_id}/tasks/{step_run_id}/ack")
async def client_task_ack_endpoint(
    client_id: str,
    step_run_id: str,
    request: Request,
    req: Optional[TaskAckRequest] = None,
):
    _authenticate_runner_request(request, client_id)
    lease_token = _extract_lease_token(request)
    body = req or TaskAckRequest()
    try:
        return await get_workflow_engine().handle_client_ack(
            client_id,
            step_run_id,
            lease_token,
            status=body.status,
            reason=body.reason,
            client_ip=_extract_http_client_ip(request),
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/clients/{client_id}/tasks/{step_run_id}/log")
async def client_task_log_endpoint(
    client_id: str,
    step_run_id: str,
    req: TaskLogRequest,
    request: Request,
):
    _authenticate_runner_request(request, client_id)
    lease_token = _extract_lease_token(request)
    try:
        return await get_workflow_engine().handle_client_log(
            client_id,
            step_run_id,
            lease_token,
            req.message,
            level=req.level,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/clients/{client_id}/tasks/{step_run_id}/artifact", status_code=201)
async def client_task_artifact_endpoint(
    client_id: str,
    step_run_id: str,
    request: Request,
):
    _authenticate_runner_request(request, client_id)
    lease_token = _extract_lease_token(request)
    max_bytes = _get_max_artifact_bytes()

    ctype_header = (request.headers.get("Content-Type") or "").strip()
    ctype_lower = ctype_header.lower()
    if ctype_lower.startswith("multipart/form-data"):
        form = await request.form()
        upload_file = form.get("file")
        if upload_file is None or not hasattr(upload_file, "read"):
            raise _http_err(
                400,
                "missing_artifact_file",
                "Multipart upload requires a 'file' form field.",
            )
        filename = str(
            getattr(upload_file, "filename", None)
            or request.headers.get("X-Artifact-Filename")
            or "artifact"
        )
        part_ctype = str(
            getattr(upload_file, "content_type", None)
            or form.get("content_type")
            or ""
        ).strip()
        if not part_ctype or part_ctype.lower() == "application/octet-stream":
            part_ctype = str(
                request.headers.get("X-Artifact-Content-Type") or part_ctype
            ).strip()
        data = await _read_bounded_upload_file(upload_file, max_bytes)
        try:
            await upload_file.close()
        except Exception:
            pass
    else:
        filename = (request.headers.get("X-Artifact-Filename") or "").strip()
        if not filename:
            raise _http_err(
                400,
                "missing_artifact_filename",
                "X-Artifact-Filename header is required for raw artifact uploads.",
            )
        part_ctype = ctype_header.split(";", 1)[0].strip()
        data = await _read_bounded_bytes(request, max_bytes)

    try:
        return await get_workflow_engine().handle_client_artifact(
            client_id,
            step_run_id,
            lease_token,
            filename=filename,
            data=data,
            content_type=part_ctype,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.post("/clients/{client_id}/tasks/{step_run_id}/complete")
async def client_task_complete_endpoint(
    client_id: str,
    step_run_id: str,
    req: TaskCompleteRequest,
    request: Request,
):
    _authenticate_runner_request(request, client_id)
    lease_token = _extract_lease_token(request)
    try:
        return await get_workflow_engine().handle_client_complete(
            client_id,
            step_run_id,
            lease_token,
            status=req.status,
            output=req.output,
            error=req.error or req.error_detail or req.error_code,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc


# ---------------------------------------------------------------------------
# 3. Approvals, Artifacts, Audit Logs, Templates & Runs (static paths first)
# ---------------------------------------------------------------------------


@router.get("/session-secrets")
async def list_session_secrets_endpoint(
    request: Request,
    project_id: str = Query(...),
):
    _require_wf_client_mgr(request, project_id)
    clean_proj = project_id.strip()
    try:
        items = list_session_secrets(clean_proj)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return JSONResponse(
        content={"secrets": items, "project_id": clean_proj},
        headers=_NO_STORE_HEADERS,
    )


@router.put("/session-secrets/{secret_key}")
async def put_session_secret_endpoint(
    secret_key: str,
    req: SessionSecretPutRequest,
    request: Request,
):
    account = _require_wf_client_mgr(request, req.project_id)
    actor_username, actor_role, _, _ = _actor_fields(account)
    try:
        meta = put_session_secret(
            project_id=req.project_id.strip(),
            secret_key=secret_key,
            plaintext_value=req.value,
            label=req.label,
            actor_username=actor_username,
            actor_role=actor_role,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return JSONResponse(
        content={"secret": meta, **meta},
        headers=_NO_STORE_HEADERS,
    )


@router.delete("/session-secrets/{secret_key}")
async def delete_session_secret_endpoint(
    secret_key: str,
    request: Request,
    project_id: str = Query(...),
):
    account = _require_wf_client_mgr(request, project_id)
    actor_username, actor_role, _, _ = _actor_fields(account)
    try:
        deleted = delete_session_secret(
            project_id=project_id.strip(),
            secret_key=secret_key,
            actor_username=actor_username,
            actor_role=actor_role,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return JSONResponse(
        content={"deleted": bool(deleted)},
        headers=_NO_STORE_HEADERS,
    )


@router.get("/approvals")
async def list_approvals_endpoint(
    request: Request,
    project_id: str = Query(...),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    _require_wf_viewer(request, project_id)
    clean_proj = project_id.strip()
    try:
        rows = list_approvals(clean_proj, status=status, limit=limit)
        enriched = _enrich_approval_rows(clean_proj, rows)
        pending_count = _count_pending_approvals(clean_proj)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {
        "approvals": enriched,
        "project_id": clean_proj,
        "pending_count": pending_count,
    }


@router.post("/approvals/{approval_id}/decide")
async def decide_approval_endpoint(
    approval_id: str,
    req: ApprovalDecideRequest,
    request: Request,
):
    _authenticate_internal_account(request)
    try:
        approval = get_approval(approval_id)
    except Exception as exc:
        raise _map_domain_error(exc) from exc

    account = _require_wf_approver(request, approval["project_id"])
    actor_username, actor_role, _, _ = _actor_fields(account)
    eff_comment = (
        req.comment
        if req.comment
        else (req.decision_note if req.decision_note is not None else "")
    )
    try:
        decided = await get_workflow_engine().decide_approval(
            approval_id,
            decision=req.decision,
            decided_by=actor_username,
            decided_role=actor_role,
            comment=eff_comment,
            project_id=approval["project_id"],
        )
        enriched = _enrich_approval_rows(approval["project_id"], [decided])[0]
        pending_count = _count_pending_approvals(approval["project_id"])
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {
        "approval": enriched,
        "pending_count": pending_count,
        **enriched,
    }


@router.get("/artifacts/{artifact_id}")
async def download_artifact_endpoint(
    artifact_id: str,
    request: Request,
    project_id: str = Query(...),
):
    _require_wf_viewer(request, project_id)
    try:
        safe_path, content_type, safe_filename = open_artifact_jailed(
            artifact_id, project_id=project_id.strip()
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc

    clean_filename = sanitize_download_filename(safe_filename)
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'attachment; filename="{clean_filename}"',
        **_NO_STORE_HEADERS,
    }
    return FileResponse(
        path=str(safe_path),
        media_type=content_type,
        headers=headers,
    )


@router.get("/audit-logs")
async def list_audit_logs_endpoint(
    request: Request,
    project_id: str = Query(...),
    event_type: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
):
    _require_wf_viewer(request, project_id)
    try:
        logs = list_audit_logs(project_id.strip(), limit=limit, event_type=event_type)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {"logs": logs, "project_id": project_id.strip()}


@router.post("/templates/{template_id}/clone", status_code=201)
async def clone_template_endpoint(
    template_id: str,
    req: WorkflowCloneTemplateRequest,
    request: Request,
):
    account = _require_wf_designer(request, req.project_id)
    actor_username, actor_role, _, _ = _actor_fields(account)
    try:
        wf = clone_workflow_template(
            template_id,
            req.project_id.strip(),
            name=req.name,
            description=req.description,
            actor_username=actor_username,
            actor_role=actor_role,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return wf


@router.get("/runs")
async def list_runs_endpoint(
    request: Request,
    project_id: str = Query(...),
    workflow_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
):
    _require_wf_viewer(request, project_id)
    try:
        runs = list_runs(
            project_id.strip(),
            workflow_id=workflow_id,
            status=status,
            limit=limit,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {"runs": runs, "project_id": project_id.strip()}


@router.get("/runs/{run_id}")
async def get_run_endpoint(run_id: str, request: Request):
    _authenticate_internal_account(request)
    try:
        run = get_run(run_id, include_steps=True)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    _require_wf_viewer(request, run["project_id"])
    return {"run": run, "steps": run.get("steps") or []}


@router.get("/runs/{run_id}/stream")
async def stream_run_endpoint(run_id: str, request: Request):
    _reject_query_token_params(request)
    _authenticate_internal_account(request)
    try:
        run = get_run(run_id)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    _require_wf_viewer(request, run["project_id"])

    raw_last_id = (request.headers.get("Last-Event-ID") or "").strip()
    last_seq = 0
    if raw_last_id:
        try:
            last_seq = max(0, int(raw_last_id))
        except ValueError:
            last_seq = 0

    return StreamingResponse(
        get_workflow_engine().subscribe_run(run_id, last_event_id=last_seq),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/runs/{run_id}/kill")
async def kill_run_endpoint(
    run_id: str,
    request: Request,
    req: Optional[WorkflowRunKillRequest] = None,
):
    _authenticate_internal_account(request)
    try:
        run = get_run(run_id)
    except Exception as exc:
        raise _map_domain_error(exc) from exc

    account = _require_wf_runner_or_client_mgr(request, run["project_id"])
    actor_username, actor_role, _, _ = _actor_fields(account)
    reason = req.reason if req is not None else "killed_by_operator"
    try:
        result = await get_workflow_engine().kill_run(
            run_id,
            run["project_id"],
            actor_username=actor_username,
            actor_role=actor_role,
            reason=reason,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return result


# ---------------------------------------------------------------------------
# 4. Workflow Definitions, Versions & Run Triggers
# ---------------------------------------------------------------------------


@router.get("")
async def list_workflows_endpoint(
    request: Request,
    project_id: str = Query(...),
    include_templates: bool = Query(default=True),
    include_archived: bool = Query(default=False),
):
    _require_wf_viewer(request, project_id)
    try:
        workflows = list_workflows(
            project_id.strip(),
            include_templates=include_templates,
            include_archived=include_archived,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {"workflows": workflows, "project_id": project_id.strip()}


@router.post("", status_code=201)
async def create_workflow_endpoint(req: WorkflowCreateRequest, request: Request):
    account = _require_wf_designer(request, req.project_id)
    actor_username, actor_role, _, _ = _actor_fields(account)
    try:
        wf = create_workflow(
            req.project_id.strip(),
            name=req.name,
            description=req.description,
            dag=req.dag,
            template_category=req.template_category,
            is_template=req.is_template,
            variables_schema=req.variables_schema,
            slug=req.slug,
            status=req.status,
            change_note=req.change_note,
            actor_username=actor_username,
            actor_role=actor_role,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return wf


@router.get("/{workflow_id}")
async def get_workflow_endpoint(
    workflow_id: str,
    request: Request,
    project_id: str = Query(...),
):
    _require_wf_viewer(request, project_id)
    try:
        return get_workflow(workflow_id, project_id.strip())
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.put("/{workflow_id}")
async def update_workflow_endpoint(
    workflow_id: str,
    req: WorkflowUpdateRequest,
    request: Request,
):
    account = _require_wf_designer(request, req.project_id)
    actor_username, actor_role, _, _ = _actor_fields(account)
    try:
        return update_workflow_version(
            workflow_id,
            req.project_id.strip(),
            dag=req.dag,
            name=req.name,
            description=req.description,
            variables_schema=req.variables_schema,
            change_note=req.change_note,
            status=req.status,
            actor_username=actor_username,
            actor_role=actor_role,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.delete("/{workflow_id}")
async def delete_workflow_endpoint(
    workflow_id: str,
    request: Request,
    project_id: str = Query(...),
    hard_delete: bool = Query(default=False),
):
    account = _require_wf_designer(request, project_id)
    actor_username, actor_role, _, _ = _actor_fields(account)
    try:
        return delete_workflow(
            workflow_id,
            project_id.strip(),
            actor_username=actor_username,
            actor_role=actor_role,
            hard_delete=hard_delete,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc


@router.get("/{workflow_id}/versions")
async def list_workflow_versions_endpoint(
    workflow_id: str,
    request: Request,
    project_id: str = Query(...),
):
    _require_wf_viewer(request, project_id)
    try:
        versions = list_workflow_versions(workflow_id, project_id.strip())
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return {
        "workflow_id": workflow_id,
        "project_id": project_id.strip(),
        "versions": versions,
    }


@router.post("/{workflow_id}/runs", status_code=202)
async def start_workflow_run_endpoint(
    workflow_id: str,
    req: WorkflowRunStartRequest,
    request: Request,
):
    account = _require_wf_runner(request, req.project_id)
    actor_username, actor_role, actor_persona, actor_caps = _actor_fields(account)
    trigger_input = req.trigger_input if req.trigger_input is not None else req.input
    try:
        run_summary = await get_workflow_engine().start_run(
            workflow_id,
            req.project_id.strip(),
            trigger_input=trigger_input,
            version=req.version,
            trigger_type=req.trigger_type,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            actor_capabilities=actor_caps,
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return JSONResponse(status_code=202, content=run_summary)


# ---------------------------------------------------------------------------
# 5. Outbound WebSocket Runner Endpoint (/ws/clients/connect)
# ---------------------------------------------------------------------------


@ws_router.websocket("/ws/clients/connect")
async def ws_client_connect(websocket: WebSocket):
    # 1. Reject ANY bearer/API token passed via query string BEFORE accepting.
    if _has_ws_query_token_params(websocket):
        await websocket.close(code=4400, reason="query_token_forbidden")
        return

    # 2. Enforce CIDR allowlist BEFORE accepting.
    client_ip = _extract_ws_client_ip(websocket)
    if not check_client_ip_allowed(client_ip, _get_allowed_client_cidrs()):
        append_audit_log(
            event_type="client.ws_denied",
            outcome="denied",
            details={"reason": "client_ip_denied"},
            ip_address=client_ip or None,
        )
        await websocket.close(code=4403, reason="client_ip_denied")
        return

    hub = get_client_hub()
    auth_header = (websocket.headers.get("Authorization") or "").strip()
    header_client_id = (websocket.headers.get("X-PB-Client-Id") or "").strip()

    client_id = ""
    capabilities: Optional[Sequence[Dict[str, Any]]] = None
    tags: Optional[Sequence[str]] = None
    runner_version: Optional[str] = None
    max_concurrency: Optional[int] = None
    initial_paused = False
    initial_active_jobs = 0

    if auth_header or header_client_id:
        # 3a. Header-based authentication (verified before accepting).
        if not auth_header.lower().startswith("bearer ") or not header_client_id:
            await websocket.close(code=4401, reason="auth_required")
            return
        raw_token = auth_header[7:].strip()
        if not raw_token or not raw_token.startswith(CLIENT_TOKEN_PREFIX):
            await websocket.close(code=4401, reason="invalid_client_token")
            return
        try:
            hub.authenticate_client(header_client_id, raw_token, client_ip)
        except ClientRegistryError as exc:
            close_code = 4401 if exc.code == "invalid_client_token" else 4403
            await websocket.close(code=close_code, reason=exc.code)
            return
        client_id = header_client_id
        await websocket.accept()
    else:
        # 3b. First-frame JSON authentication within 5.0 seconds.
        await websocket.accept()
        try:
            auth_frame = await asyncio.wait_for(
                websocket.receive_json(),
                timeout=_WS_AUTH_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            await websocket.close(code=4401, reason="auth_timeout")
            return
        except WebSocketDisconnect:
            return
        except Exception:
            await websocket.close(code=4401, reason="auth_required")
            return

        if not isinstance(auth_frame, dict) or auth_frame.get("type") != "auth":
            await websocket.close(code=4401, reason="auth_required")
            return

        raw_cid = auth_frame.get("client_id")
        raw_token = auth_frame.get("token")
        if (
            not isinstance(raw_cid, str)
            or not raw_cid.strip()
            or not isinstance(raw_token, str)
            or not raw_token.strip().startswith(CLIENT_TOKEN_PREFIX)
        ):
            await websocket.close(code=4401, reason="invalid_client_token")
            return

        client_id = raw_cid.strip()
        try:
            hub.authenticate_client(client_id, raw_token.strip(), client_ip)
        except ClientRegistryError as exc:
            close_code = 4401 if exc.code == "invalid_client_token" else 4403
            await websocket.close(code=close_code, reason=exc.code)
            return

        if "capabilities" in auth_frame and auth_frame["capabilities"] is not None:
            capabilities = auth_frame["capabilities"]
        if "tags" in auth_frame and auth_frame["tags"] is not None:
            tags = auth_frame["tags"]
        if isinstance(auth_frame.get("runner_version"), str):
            runner_version = auth_frame["runner_version"]
        if isinstance(auth_frame.get("max_concurrency"), int):
            max_concurrency = auth_frame["max_concurrency"]
        initial_paused = bool(auth_frame.get("paused", False))
        if isinstance(auth_frame.get("active_jobs"), int) and not isinstance(
            auth_frame.get("active_jobs"), bool
        ):
            initial_active_jobs = max(0, auth_frame["active_jobs"])

    send_lock = asyncio.Lock()

    async def _send_json(payload: Dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_json(payload)

    async def _close_ws() -> None:
        try:
            await websocket.close(code=4403, reason="client_revoked")
        except Exception:
            pass

    try:
        conn_id = hub.register_ws(
            client_id,
            send_fn=_send_json,
            close_fn=_close_ws,
            capabilities=capabilities,
            client_ip=client_ip,
            runner_version=runner_version,
            max_concurrency=max_concurrency,
            tags=tags,
        )
    except ClientRegistryError as exc:
        close_code = 4400 if exc.status_code == 400 else 4403
        try:
            await websocket.close(code=close_code, reason=exc.code)
        except Exception:
            pass
        return

    try:
        if initial_paused or initial_active_jobs > 0:
            hub.record_heartbeat(
                client_id,
                active_jobs=initial_active_jobs,
                paused=initial_paused,
                transport="ws",
                client_ip=client_ip,
            )
        await _send_json(
            {
                "type": "auth.ok",
                "client_id": client_id,
                "conn_id": conn_id,
                "paused": initial_paused,
                "ts": int(time.time()),
            }
        )

        while True:
            msg = await websocket.receive_json()
            if not isinstance(msg, dict):
                continue
            msg_type = str(msg.get("type") or "").strip().lower()
            now_ts = int(time.time())
            if msg_type == "ping":
                await _send_json({"type": "pong", "ts": now_ts})
            elif msg_type in ("heartbeat", "status"):
                raw_jobs = msg.get("active_jobs", 0)
                active_jobs = (
                    raw_jobs
                    if isinstance(raw_jobs, int) and not isinstance(raw_jobs, bool) and raw_jobs >= 0
                    else 0
                )
                paused = bool(msg.get("paused", False))
                hb_caps = msg.get("capabilities") if "capabilities" in msg else None
                try:
                    hub.record_heartbeat(
                        client_id,
                        active_jobs=active_jobs,
                        paused=paused,
                        transport="ws",
                        client_ip=client_ip,
                        capabilities=hb_caps,
                    )
                except ClientRegistryError as exc:
                    close_code = 4400 if exc.status_code == 400 else 4403
                    try:
                        await websocket.close(code=close_code, reason=exc.code)
                    except Exception:
                        pass
                    return
                await _send_json(
                    {
                        "type": "heartbeat.ack",
                        "client_id": client_id,
                        "paused": paused,
                        "active_jobs": active_jobs,
                        "ts": now_ts,
                    }
                )
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("WS client '%s' disconnected with error: %s", client_id, exc)
    finally:
        hub.unregister_ws(client_id, conn_id=conn_id)


__all__ = ["router", "ws_router"]
