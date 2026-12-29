# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Admin Gateway management and read-only Auditor routes (``/admin/gateway/*``, ``/audit/*``).

Implements spec §3.4, §3.5, INV-01, INV-02, INV-03, INV-04, INV-09, INV-10, INV-11, INV-12,
and Plan §2.12:

Admin Gateway Router (``router``, prefix ``/admin/gateway``):
- ``GET    /admin/gateway/upstreams``
- ``POST   /admin/gateway/upstreams`` (201)
- ``PATCH  /admin/gateway/upstreams/{upstream_id}``
- ``DELETE /admin/gateway/upstreams/{upstream_id}``
- ``POST   /admin/gateway/upstreams/{upstream_id}/test``
- ``POST   /admin/gateway/upstreams/{upstream_id}/sync-models``
- ``GET    /admin/gateway/models``
- ``POST   /admin/gateway/models`` (201)
- ``PATCH  /admin/gateway/models/{alias_id}``
- ``DELETE /admin/gateway/models/{alias_id}``
- ``GET    /admin/gateway/project-policies/{project_id}``
- ``PUT    /admin/gateway/project-policies/{project_id}``
- ``GET    /admin/gateway/queue-status``
- ``GET    /admin/gateway/live-sessions``
- ``POST   /admin/gateway/live-sessions/{request_id}/cancel``
- ``POST   /admin/gateway/live-sessions/user/{username}/cancel``
- ``GET    /admin/gateway/audit-logs``
- ``POST   /admin/gateway/audit-logs/purge``
- ``GET    /admin/gateway/settings``
- ``PUT    /admin/gateway/settings``

Read-Only Audit Router (``audit_router``, prefix ``/audit``):
- ``GET /audit/gateway-logs``
- ``GET /audit/dlp-alerts``
- ``GET /audit/access-matrix``
- ``GET /audit/usage``
- ``GET /audit/token-savings``
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ...gateway.config import (
    GatewaySettings,
    GatewaySettingsError,
    get_gateway_settings,
    get_locked_setting_fields,
    is_odc_local_only,
    update_gateway_settings,
)
from ...gateway.db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from ...gateway.dlp import compile_custom_patterns, redact_error_message
from ...gateway.presets import ODC_ROLE_PRESETS, PolicyViolation
from ...gateway import role_catalog
from ...gateway.schema import ensure_gateway_schema
from ...gateway.upstream_pool import (
    _mask_api_key,
    live_sessions,
    probe_upstream,
    registry as upstream_registry,
)
from ...gateway.validators import (
    UpstreamURLValidationError,
    validate_internal_upstream_url,
)
from ..security_guards import decrypt_secret, encrypt_secret
from .auth import _log_audit, ensure_auth_schema, require_authenticated_user

logger = logging.getLogger("projectbrain.admin_gateway")

router = APIRouter(prefix="/admin/gateway", tags=["admin-gateway"])
audit_router = APIRouter(prefix="/audit", tags=["audit"])

_UPSTREAM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PROVIDER_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_MODEL_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_VALID_MODEL_TYPES = frozenset({"chat", "embedding"})
_VALID_MIN_ROLE_TIERS = frozenset(
    name for name in ODC_ROLE_PRESETS.keys() if name != "auditor"
)
_AUDIT_READ_CAPABILITIES = frozenset(
    {"audit:read", "audit:read_global", "audit:read_project"}
)
_HARD_DENY_LLM_PRESETS = frozenset({"auditor", "client"})

_MIN_RETENTION_DAYS = 1
_MAX_RETENTION_DAYS = 3650
_MAX_AUDIT_LIMIT = 500
_NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class UpstreamCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    upstream_id: str
    display_name: str
    base_url: str
    api_key: Optional[str] = None
    provider_type: str = "lmstudio"
    max_concurrent_requests: int = 2
    max_concurrent_per_user: int = 2
    max_queued_per_user: int = 5
    min_request_interval_ms: int = 0
    max_queue_size: int = 20
    queue_timeout_seconds: int = 60
    request_timeout_seconds: int = 180
    is_enabled: bool = True
    priority: int = 100


class UpstreamPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: Optional[str] = None
    base_url: Optional[str] = None
    provider_type: Optional[str] = None
    rotate_api_key: Optional[str] = None
    max_concurrent_requests: Optional[int] = None
    max_concurrent_per_user: Optional[int] = None
    max_queued_per_user: Optional[int] = None
    min_request_interval_ms: Optional[int] = None
    max_queue_size: Optional[int] = None
    queue_timeout_seconds: Optional[int] = None
    request_timeout_seconds: Optional[int] = None
    is_enabled: Optional[bool] = None
    priority: Optional[int] = None


class ModelUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alias_id: str
    display_name: str
    family: Optional[str] = None
    upstream_id: str
    upstream_model_name: str
    model_type: str = "chat"
    context_length: Optional[int] = None
    max_input_tokens: Optional[int] = None
    supports_tools: bool = True
    supports_vision: bool = False
    min_role_tier: str = "trainee"
    is_enabled: bool = True


class ModelPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alias_id: Optional[str] = None
    display_name: Optional[str] = None
    family: Optional[str] = None
    upstream_id: Optional[str] = None
    upstream_model_name: Optional[str] = None
    model_type: Optional[str] = None
    context_length: Optional[int] = None
    max_input_tokens: Optional[int] = None
    supports_tools: Optional[bool] = None
    supports_vision: Optional[bool] = None
    min_role_tier: Optional[str] = None
    is_enabled: Optional[bool] = None


class ProjectPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: Optional[str] = None
    allow_all_models: bool = False
    allowed_models: Optional[List[str]] = None
    allowed_models_json: Optional[str] = None
    max_rpm_limit: Optional[int] = None
    max_tpm_limit: Optional[int] = None
    max_daily_token_limit: Optional[int] = None
    project_daily_token_limit: Optional[int] = None
    max_concurrent_requests: int = 2
    max_concurrent_per_user: Optional[int] = None
    max_queued_per_user: Optional[int] = None
    min_request_interval_ms: Optional[int] = None
    max_key_ttl_days: int = 30
    block_secrets: bool = True
    block_db_passwords: bool = False
    block_jwt_tokens: bool = False
    custom_dlp_patterns: Optional[List[Dict[str, Any]]] = None
    custom_dlp_patterns_json: Optional[str] = None


class AuditPurgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retention_days: Optional[int] = None
    days: Optional[int] = None


class RoleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role_id: str
    display_name: str
    description: str = ""
    base_role: str = "collaborator"
    creatable_by_pm: bool = False
    capabilities: List[str]
    default_route: str = "/app/overview"
    allowed_tools: Optional[str] = None
    mcp_tools: Optional[List[str]] = None
    llm_enabled: bool = True
    default_rpm_limit: Optional[int] = None
    default_tpm_limit: Optional[int] = None
    default_daily_token_limit: Optional[int] = None
    default_max_concurrent: Optional[int] = None
    default_max_queued: Optional[int] = None
    default_min_interval_ms: Optional[int] = None
    sort_order: int = 100


class RoleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: Optional[str] = None
    description: Optional[str] = None
    base_role: Optional[str] = None
    creatable_by_pm: Optional[bool] = None
    capabilities: Optional[List[str]] = None
    default_route: Optional[str] = None
    allowed_tools: Optional[str] = None
    mcp_tools: Optional[List[str]] = None
    llm_enabled: Optional[bool] = None
    default_rpm_limit: Optional[int] = None
    default_tpm_limit: Optional[int] = None
    default_daily_token_limit: Optional[int] = None
    default_max_concurrent: Optional[int] = None
    default_max_queued: Optional[int] = None
    default_min_interval_ms: Optional[int] = None
    sort_order: Optional[int] = None


class UserPermissionsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capabilities: Optional[List[str]] = None
    role_preset: Optional[str] = None
    reset_to_role_default: bool = False
    allowed_tools: Optional[str] = None
    mcp_tools: Optional[List[str]] = None
    reset_mcp_tools_to_role: bool = False


# ---------------------------------------------------------------------------
# Authorization Helpers
# ---------------------------------------------------------------------------


def _require_gateway_admin(request: Request) -> Dict[str, Any]:
    """Require an active admin account holding ``gateway:admin``.

    When ``is_odc_local_only()`` is active, rejects the default seed token
    (``has_default_token == True``) with HTTP 403 (INV-02 / T-16).
    """
    ensure_auth_schema()
    ensure_gateway_schema()
    account = require_authenticated_user(request)
    role = (account.get("role") or "").strip().lower()
    caps = set(account.get("capabilities") or ())

    if role != "admin" or "gateway:admin" not in caps:
        _log_audit(
            "gateway_admin_denied",
            "denied",
            actor_username=account.get("username"),
            request=request,
            details={"role": role, "path": str(request.url.path)},
        )
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Admin role with 'gateway:admin' capability required.",
        )

    if is_odc_local_only() and account.get("has_default_token"):
        _log_audit(
            "default_seed_token_blocked",
            "denied",
            actor_username=account.get("username"),
            request=request,
            details={"reason": "odc_local_only", "path": str(request.url.path)},
        )
        raise HTTPException(
            status_code=403,
            detail=(
                "Permission denied: Default seed token cannot access gateway admin "
                "endpoints while PB_ODC_LOCAL_ONLY is enabled. Rotate the admin token first."
            ),
        )

    return account


def _parse_project_set(raw: Optional[str]) -> Set[str]:
    if not raw:
        return set()
    return {item.strip() for item in str(raw).split(",") if item.strip()}


def _require_audit_reader(request: Request) -> Dict[str, Any]:
    """Require an active account holding any audit read capability.

    Allows:
    - ``admin`` (global when ``allowed_projects == '*'``, else scoped)
    - ``auditor`` (global when ``allowed_projects == '*'`` and ``audit:read_global``,
      else strictly scoped to explicit ``allowed_projects``)
    - ``pm`` (strictly scoped to explicit non-empty ``allowed_projects``)
    Rejects ``developer``, ``qc``, ``ba``, ``tech_lead``, ``trainee``, ``client`` with 403.
    """
    ensure_auth_schema()
    ensure_gateway_schema()
    account = require_authenticated_user(request)
    role = (account.get("role") or "").strip().lower()
    persona = (account.get("primary_persona") or "").strip().lower()
    caps = set(account.get("capabilities") or ())
    raw_projects = (account.get("allowed_projects") or "").strip()

    if persona == "client" or "portal:only" in caps or not caps.intersection(_AUDIT_READ_CAPABILITIES):
        _log_audit(
            "audit_read_denied",
            "denied",
            actor_username=account.get("username"),
            request=request,
            details={"role": role, "persona": persona, "path": str(request.url.path)},
        )
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Audit read capability required.",
        )

    if raw_projects == "__none__":
        _log_audit(
            "audit_read_denied",
            "denied",
            actor_username=account.get("username"),
            request=request,
            details={"reason": "project_scope_none", "path": str(request.url.path)},
        )
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Account has no allowed projects ('__none__').",
        )

    is_admin = role == "admin"
    is_global = (raw_projects == "*") and (
        is_admin or (persona == "auditor" and "audit:read_global" in caps)
    )

    scoped_projects: Set[str] = set()
    if not is_global:
        parsed = _parse_project_set(raw_projects)
        if not parsed or "*" in parsed or "__none__" in parsed:
            _log_audit(
                "audit_read_denied",
                "denied",
                actor_username=account.get("username"),
                request=request,
                details={
                    "reason": "explicit_project_scope_required",
                    "persona": persona,
                    "path": str(request.url.path),
                },
            )
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Explicit non-wildcard project scope required for audit access.",
            )
        scoped_projects = parsed

    out = dict(account)
    out["is_global"] = is_global
    out["scoped_projects"] = scoped_projects
    return out


# ---------------------------------------------------------------------------
# Formatting & Validation Helpers
# ---------------------------------------------------------------------------


def _validate_int_range(value: Any, field_name: str, min_val: int, max_val: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(
            status_code=400,
            detail=f"Field '{field_name}' must be an integer between {min_val} and {max_val}.",
        )
    if value < min_val or value > max_val:
        raise HTTPException(
            status_code=400,
            detail=f"Field '{field_name}' must be between {min_val} and {max_val}.",
        )
    return value


def _validate_optional_int_range(
    value: Any, field_name: str, min_val: int, max_val: int
) -> Optional[int]:
    if value is None:
        return None
    return _validate_int_range(value, field_name, min_val, max_val)


def _validate_optional_positive_int(
    value: Any, field_name: str, *, max_val: Optional[int] = None
) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(
            status_code=400,
            detail=f"Field '{field_name}' must be an integer >= 1 or null.",
        )
    if value < 1:
        raise HTTPException(
            status_code=400,
            detail=f"Field '{field_name}' must be >= 1.",
        )
    if max_val is not None and value > max_val:
        raise HTTPException(
            status_code=400,
            detail=f"Field '{field_name}' must be <= {max_val}.",
        )
    return value


def _validate_non_empty_text(value: Any, field_name: str, max_len: int = 128) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"Field '{field_name}' must be a string.")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len or _CONTROL_CHAR_RE.search(cleaned):
        raise HTTPException(
            status_code=400,
            detail=f"Field '{field_name}' must be 1-{max_len} printable characters.",
        )
    return cleaned


def _validate_upstream_id(upstream_id: str) -> str:
    cleaned = (upstream_id or "").strip()
    if not _UPSTREAM_ID_RE.fullmatch(cleaned):
        raise HTTPException(
            status_code=400,
            detail="upstream_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$.",
        )
    return cleaned


def _validate_provider_type(provider_type: str) -> str:
    cleaned = (provider_type or "").strip().lower()
    if not _PROVIDER_TYPE_RE.fullmatch(cleaned):
        raise HTTPException(
            status_code=400,
            detail="provider_type must match ^[a-z0-9][a-z0-9_-]{0,31}$.",
        )
    return cleaned


def _validate_alias_id(alias_id: str) -> str:
    cleaned = (alias_id or "").strip()
    if not _MODEL_ALIAS_RE.fullmatch(cleaned):
        raise HTTPException(
            status_code=400,
            detail="alias_id must match ^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$.",
        )
    return cleaned


def _validate_project_id(project_id: str) -> str:
    cleaned = (project_id or "").strip()
    if not _PROJECT_ID_RE.fullmatch(cleaned):
        raise HTTPException(
            status_code=400,
            detail="Invalid project_id format.",
        )
    return cleaned


def _validate_and_normalize_upstream_url(
    base_url: str,
    *,
    actor: Dict[str, Any],
    upstream_id: str,
    request: Request,
) -> str:
    settings = get_gateway_settings()
    try:
        return validate_internal_upstream_url(
            base_url,
            allowed_hosts=settings.allowed_upstream_hosts,
            resolve_dns=True,
        )
    except UpstreamURLValidationError as exc:
        _log_audit(
            "upstream_url_rejected",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"upstream_id": upstream_id, "code": exc.code},
        )
        raise HTTPException(
            status_code=400,
            detail=f"{exc.code}: {exc}",
            headers={"X-Error-Code": exc.code},
        ) from exc


def _decrypt_upstream_key_strict(api_key_enc: Any) -> Tuple[Optional[str], bool]:
    """Return ``(plaintext_key, ok)``. Fails closed when ciphertext cannot decrypt."""
    if not api_key_enc:
        return None, True
    try:
        return decrypt_secret(str(api_key_enc)), True
    except Exception as exc:
        logger.warning("Failed to decrypt upstream API key: %s", type(exc).__name__)
        return None, False


def _scrub_error(message: Optional[str], api_key: Optional[str] = None) -> Optional[str]:
    if not message:
        return None
    cleaned = str(message)
    if api_key:
        cleaned = cleaned.replace(str(api_key), "[REDACTED]")
    return redact_error_message(cleaned)[:500]


def _format_upstream_row(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    api_key_enc = out.pop("api_key_enc", None)
    if api_key_enc:
        plain, ok = _decrypt_upstream_key_strict(api_key_enc)
        masked = _mask_api_key(plain) if ok else "••••••••"
        masked = masked or "••••••••"
        has_api_key = True
    elif isinstance(out.get("api_key_masked"), str) and out["api_key_masked"]:
        masked = out["api_key_masked"]
        has_api_key = bool(out.get("has_api_key", True))
    elif isinstance(out.get("api_key"), str) and out["api_key"]:
        masked = out["api_key"]
        has_api_key = bool(out.get("has_api_key", True))
    else:
        masked = None
        has_api_key = False

    out["api_key"] = masked
    out["api_key_masked"] = masked
    out["has_api_key"] = has_api_key
    out["is_enabled"] = bool(out.get("is_enabled"))
    out["max_concurrent_per_user"] = (
        int(out["max_concurrent_per_user"])
        if out.get("max_concurrent_per_user") is not None
        else 2
    )
    out["max_queued_per_user"] = (
        int(out["max_queued_per_user"])
        if out.get("max_queued_per_user") is not None
        else 5
    )
    out["min_request_interval_ms"] = (
        int(out["min_request_interval_ms"])
        if out.get("min_request_interval_ms") is not None
        else 0
    )
    return out


def _format_model_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "alias_id": row.get("alias_id"),
        "display_name": row.get("display_name"),
        "family": row.get("family"),
        "upstream_id": row.get("upstream_id"),
        "upstream_model_name": row.get("upstream_model_name"),
        "model_type": row.get("model_type") or "chat",
        "context_length": row.get("context_length"),
        "max_input_tokens": row.get("max_input_tokens"),
        "supports_tools": bool(row.get("supports_tools")),
        "supports_vision": bool(row.get("supports_vision")),
        "min_role_tier": row.get("min_role_tier") or "trainee",
        "is_enabled": bool(row.get("is_enabled")),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _safe_json_list(raw: Any) -> List[Any]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return list(raw)
    try:
        parsed = json.loads(str(raw))
        return list(parsed) if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _format_policy_row(project_id: str, row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if row is None:
        return {
            "project_id": project_id,
            "display_name": None,
            "allow_all_models": False,
            "allowed_models": [],
            "allowed_models_json": "[]",
            "max_rpm_limit": None,
            "max_tpm_limit": None,
            "max_daily_token_limit": None,
            "project_daily_token_limit": None,
            "max_concurrent_requests": 2,
            "max_concurrent_per_user": None,
            "max_queued_per_user": None,
            "min_request_interval_ms": None,
            "max_key_ttl_days": 30,
            "block_secrets": True,
            "block_db_passwords": False,
            "block_jwt_tokens": False,
            "custom_dlp_patterns": [],
            "custom_dlp_patterns_json": "[]",
            "updated_by": None,
            "created_at": None,
            "updated_at": None,
            "configured": False,
        }

    models_list = [
        str(m).strip()
        for m in _safe_json_list(row.get("allowed_models_json"))
        if str(m).strip()
    ]
    patterns_list = _safe_json_list(row.get("custom_dlp_patterns_json"))
    return {
        "project_id": row.get("project_id") or project_id,
        "display_name": row.get("display_name"),
        "allow_all_models": bool(row.get("allow_all_models")),
        "allowed_models": models_list,
        "allowed_models_json": json.dumps(models_list),
        "max_rpm_limit": row.get("max_rpm_limit"),
        "max_tpm_limit": row.get("max_tpm_limit"),
        "max_daily_token_limit": row.get("max_daily_token_limit"),
        "project_daily_token_limit": row.get("project_daily_token_limit"),
        "max_concurrent_requests": int(row.get("max_concurrent_requests") or 2),
        "max_concurrent_per_user": row.get("max_concurrent_per_user"),
        "max_queued_per_user": row.get("max_queued_per_user"),
        "min_request_interval_ms": row.get("min_request_interval_ms"),
        "max_key_ttl_days": int(row.get("max_key_ttl_days") or 30),
        "block_secrets": bool(row.get("block_secrets")),
        "block_db_passwords": bool(row.get("block_db_passwords")),
        "block_jwt_tokens": bool(row.get("block_jwt_tokens")),
        "custom_dlp_patterns": patterns_list,
        "custom_dlp_patterns_json": json.dumps(patterns_list),
        "updated_by": row.get("updated_by"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "configured": True,
    }


def _serialize_settings(settings: GatewaySettings) -> Dict[str, Any]:
    return {
        "local_only": settings.local_only,
        "public_base_url": settings.public_base_url,
        "public_gateway_url": settings.public_gateway_url,
        "allow_registration": settings.allow_registration,
        "require_rest_auth": settings.require_rest_auth,
        "block_secrets": settings.block_secrets,
        "audit_mode": settings.audit_mode,
        "audit_preview_chars": settings.audit_preview_chars,
        "audit_retention_days": settings.audit_retention_days,
        "access_token_ttl_seconds": settings.access_token_ttl_seconds,
        "refresh_token_ttl_seconds": settings.refresh_token_ttl_seconds,
        "auth_code_ttl_seconds": settings.auth_code_ttl_seconds,
        "device_code_ttl_seconds": settings.device_code_ttl_seconds,
        "device_poll_interval_seconds": settings.device_poll_interval_seconds,
        "allow_device_flow": settings.allow_device_flow,
        "fallback_email_domain": settings.fallback_email_domain,
        "rate_limit_ip_max": settings.rate_limit_ip_max,
        "rate_limit_user_max": settings.rate_limit_user_max,
        "allowed_upstream_hosts": list(settings.allowed_upstream_hosts),
        "secret_key_configured": settings.secret_key_configured,
        "default_max_concurrent_per_user": settings.default_max_concurrent_per_user,
        "default_max_queued_per_user": settings.default_max_queued_per_user,
        "default_min_request_interval_ms": settings.default_min_request_interval_ms,
        "smart_context_profile": settings.smart_context_profile,
        "smart_context_target_tokens": settings.smart_context_target_tokens,
        "smart_context_auto_enrich": settings.smart_context_auto_enrich,
        "smart_context_enrich_max_tokens": settings.smart_context_enrich_max_tokens,
    }


def _compute_smart_context_stats(window_days: int = 7) -> Dict[str, Any]:
    """Compute trailing window Smart Context distillation telemetry (SQLite + PG safe)."""
    days = max(1, min(365, int(window_days or 7)))
    cutoff_ts = int(time.time()) - (days * 86400)
    empty = {
        "window_days": days,
        "total_requests": 0,
        "distilled_requests": 0,
        "tokens_before_total": 0,
        "tokens_after_total": 0,
        "tokens_saved_total": 0,
        "avg_saved_pct": 0.0,
        "deduped_tools_total": 0,
        "enriched_requests": 0,
        "prompt_tokens_total": 0,
        "cached_tokens_total": 0,
        "avg_cache_hit_pct": 0.0,
    }
    try:
        row = fetchone(
            """
            SELECT
                COUNT(*) AS total_requests,
                COALESCE(SUM(
                    CASE
                        WHEN context_profile IS NOT NULL
                         AND context_profile != 'off'
                         AND (
                             (context_tokens_before IS NOT NULL
                              AND context_tokens_after IS NOT NULL
                              AND context_tokens_after < context_tokens_before)
                             OR COALESCE(context_deduped_tools, 0) > 0
                         )
                        THEN 1 ELSE 0
                    END
                ), 0) AS distilled_requests,
                COALESCE(SUM(
                    CASE
                        WHEN context_profile IS NOT NULL AND context_profile != 'off'
                        THEN COALESCE(context_tokens_before, 0) ELSE 0
                    END
                ), 0) AS tokens_before_total,
                COALESCE(SUM(
                    CASE
                        WHEN context_profile IS NOT NULL AND context_profile != 'off'
                        THEN COALESCE(context_tokens_after, 0) ELSE 0
                    END
                ), 0) AS tokens_after_total,
                COALESCE(SUM(
                    CASE
                        WHEN context_tokens_before IS NOT NULL
                         AND context_tokens_after IS NOT NULL
                         AND context_tokens_before > context_tokens_after
                        THEN context_tokens_before - context_tokens_after ELSE 0
                    END
                ), 0) AS tokens_saved_total,
                COALESCE(SUM(COALESCE(context_deduped_tools, 0)), 0) AS deduped_tools_total,
                COALESCE(SUM(
                    CASE WHEN COALESCE(context_enriched, 0) != 0 THEN 1 ELSE 0 END
                ), 0) AS enriched_requests,
                COALESCE(SUM(COALESCE(prompt_tokens, 0)), 0) AS prompt_tokens_total,
                COALESCE(SUM(COALESCE(cached_tokens, 0)), 0) AS cached_tokens_total
            FROM gateway_audit_logs
            WHERE created_at >= ?
              AND endpoint = '/v1/chat/completions'
            """,
            (cutoff_ts,),
        )
    except Exception as exc:
        logger.debug("Unable to compute smart_context_stats: %s", exc)
        return empty

    if not row:
        return empty
    total_requests = max(0, int(row.get("total_requests") or 0))
    distilled_requests = max(0, int(row.get("distilled_requests") or 0))
    tokens_before = max(0, int(row.get("tokens_before_total") or 0))
    tokens_after = max(0, int(row.get("tokens_after_total") or 0))
    tokens_saved = max(0, int(row.get("tokens_saved_total") or 0))
    deduped_tools = max(0, int(row.get("deduped_tools_total") or 0))
    enriched_requests = max(0, int(row.get("enriched_requests") or 0))
    prompt_tokens_total = max(0, int(row.get("prompt_tokens_total") or 0))
    cached_tokens_total = max(0, int(row.get("cached_tokens_total") or 0))
    if prompt_tokens_total > 0 and cached_tokens_total > prompt_tokens_total:
        cached_tokens_total = prompt_tokens_total
    avg_saved_pct = (
        round(min(100.0, (tokens_saved / tokens_before) * 100.0), 1)
        if tokens_before > 0
        else 0.0
    )
    avg_cache_hit_pct = (
        round(min(100.0, 100.0 * cached_tokens_total / prompt_tokens_total), 1)
        if prompt_tokens_total > 0
        else 0.0
    )
    return {
        "window_days": days,
        "total_requests": total_requests,
        "distilled_requests": distilled_requests,
        "tokens_before_total": tokens_before,
        "tokens_after_total": tokens_after,
        "tokens_saved_total": tokens_saved,
        "avg_saved_pct": avg_saved_pct,
        "deduped_tools_total": deduped_tools,
        "enriched_requests": enriched_requests,
        "prompt_tokens_total": prompt_tokens_total,
        "cached_tokens_total": cached_tokens_total,
        "avg_cache_hit_pct": avg_cache_hit_pct,
    }


def _parse_ts_param(raw: Optional[str], field_name: str) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        pass
    iso = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        dt_val = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid timestamp for '{field_name}': expected epoch seconds or ISO-8601.",
        ) from exc
    if dt_val.tzinfo is None:
        dt_val = dt_val.replace(tzinfo=timezone.utc)
    return int(dt_val.timestamp())


def _format_audit_row(row: Dict[str, Any]) -> Dict[str, Any]:
    rules = [
        str(r) for r in _safe_json_list(row.get("dlp_rules_json")) if r is not None
    ]
    prompt_tokens = max(0, int(row.get("prompt_tokens") or 0))
    cached_tokens = max(0, int(row.get("cached_tokens") or 0))
    if prompt_tokens > 0 and cached_tokens > prompt_tokens:
        cached_tokens = prompt_tokens
    cache_hit_pct = (
        round(min(100.0, (cached_tokens / prompt_tokens) * 100.0), 1)
        if prompt_tokens > 0
        else 0.0
    )
    return {
        "id": row.get("id"),
        "trace_id": row.get("trace_id"),
        "actor_username": row.get("actor_username"),
        "username": row.get("actor_username"),
        "role_preset": row.get("role_preset"),
        "project_id": row.get("project_id"),
        "key_alias": row.get("key_alias"),
        "session_id": row.get("session_id"),
        "client_type": row.get("client_type"),
        "client_ip": row.get("client_ip"),
        "endpoint": row.get("endpoint"),
        "model_alias": row.get("model_alias"),
        "upstream_id": row.get("upstream_id"),
        "prompt_tokens": prompt_tokens,
        "cached_tokens": cached_tokens,
        "cache_hit_pct": cache_hit_pct,
        "completion_tokens": int(row.get("completion_tokens") or 0),
        "total_tokens": int(row.get("total_tokens") or 0),
        "latency_ms": int(row.get("latency_ms") or 0),
        "queue_wait_ms": int(row.get("queue_wait_ms") or 0),
        "status": row.get("status"),
        "http_status": row.get("http_status"),
        "dlp_findings_count": int(row.get("dlp_findings_count") or 0),
        "dlp_rules": rules,
        "dlp_rules_json": json.dumps(rules),
        "input_json": row.get("input_json"),
        "output_json": row.get("output_json"),
        "error_message": row.get("error_message"),
        "context_profile": row.get("context_profile"),
        "context_tokens_before": (
            int(row["context_tokens_before"])
            if row.get("context_tokens_before") is not None
            else None
        ),
        "context_tokens_after": (
            int(row["context_tokens_after"])
            if row.get("context_tokens_after") is not None
            else None
        ),
        "context_deduped_tools": int(row.get("context_deduped_tools") or 0),
        "context_enriched": bool(row.get("context_enriched")),
        "created_at": row.get("created_at"),
    }


def _suggest_alias_id(raw_model_name: str) -> str:
    slug = _SLUG_NON_ALNUM_RE.sub("-", str(raw_model_name or "").strip().lower()).strip("-")
    return slug[:64] or "local-model"


def _query_audit_logs(
    *,
    is_global: bool,
    scoped_projects: Set[str],
    project_id: Optional[str],
    username: Optional[str],
    status: Optional[str],
    model_alias: Optional[str],
    has_dlp: Optional[bool],
    dlp_only: bool,
    since_ts: Optional[int],
    until_ts: Optional[int],
    limit: int,
    offset: int,
) -> Tuple[List[Dict[str, Any]], int]:
    clauses: List[str] = []
    params: List[Any] = []

    if project_id is not None and project_id.strip():
        clean_pid = _validate_project_id(project_id)
        if not is_global and clean_pid not in scoped_projects:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: Not authorized to read audit logs for project '{clean_pid}'.",
            )
        clauses.append("project_id = ?")
        params.append(clean_pid)
    elif not is_global:
        ordered = sorted(scoped_projects)
        placeholders = ",".join("?" for _ in ordered)
        clauses.append(f"project_id IN ({placeholders})")
        params.extend(ordered)

    if username is not None and username.strip():
        clauses.append("actor_username = ?")
        params.append(username.strip())

    if status is not None and status.strip():
        clauses.append("status = ?")
        params.append(status.strip().lower())

    if model_alias is not None and model_alias.strip():
        clauses.append("model_alias = ?")
        params.append(model_alias.strip())

    if dlp_only or has_dlp is True:
        clauses.append("(dlp_findings_count > 0 OR status = 'blocked')")
    elif has_dlp is False:
        clauses.append("(dlp_findings_count = 0 AND status != 'blocked')")

    if since_ts is not None:
        clauses.append("created_at >= ?")
        params.append(since_ts)

    if until_ts is not None:
        clauses.append("created_at <= ?")
        params.append(until_ts)

    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    count_row = fetchone(
        f"SELECT COUNT(*) AS cnt FROM gateway_audit_logs{where_sql}",
        tuple(params),
    )
    total = int((count_row or {}).get("cnt") or 0)

    rows = fetchall(
        f"SELECT * FROM gateway_audit_logs{where_sql} "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params + [limit, offset]),
    )
    return [_format_audit_row(r) for r in rows], total


def _record_probe_outcome(
    upstream_id: str,
    *,
    health_status: str,
    probe_error: Optional[str],
    now: int,
) -> None:
    with atomic_txn():
        execute_rowcount(
            "UPDATE gateway_upstreams "
            "SET health_status = ?, last_probe_at = ?, last_probe_error = ?, updated_at = ? "
            "WHERE upstream_id = ?",
            (health_status, now, probe_error, now, upstream_id),
        )
    upstream_registry.reload_from_db()


def _parse_allowed_models_input(req: ProjectPolicyRequest) -> List[str]:
    if req.allowed_models is not None and req.allowed_models_json is not None:
        raise HTTPException(
            status_code=400,
            detail="Provide either 'allowed_models' or 'allowed_models_json', not both.",
        )

    raw_list: Any
    if req.allowed_models is not None:
        raw_list = req.allowed_models
    elif req.allowed_models_json is not None:
        stripped = req.allowed_models_json.strip()
        if not stripped:
            return []
        try:
            raw_list = json.loads(stripped)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid JSON in 'allowed_models_json'.",
            ) from exc
    else:
        return []

    if not isinstance(raw_list, list):
        raise HTTPException(
            status_code=400,
            detail="Field 'allowed_models' must be a list of model alias strings.",
        )

    deduped: List[str] = []
    seen: Set[str] = set()
    for idx, item in enumerate(raw_list):
        if not isinstance(item, str):
            raise HTTPException(
                status_code=400,
                detail=f"allowed_models[{idx}] must be a non-empty string.",
            )
        cleaned = item.strip()
        if not cleaned or _CONTROL_CHAR_RE.search(cleaned) or len(cleaned) > 128:
            raise HTTPException(
                status_code=400,
                detail=f"allowed_models[{idx}] is empty or contains invalid characters.",
            )
        if cleaned not in seen:
            seen.add(cleaned)
            deduped.append(cleaned)
    return deduped


def _parse_and_validate_custom_patterns(req: ProjectPolicyRequest) -> List[Dict[str, Any]]:
    if req.custom_dlp_patterns is not None and req.custom_dlp_patterns_json is not None:
        raise HTTPException(
            status_code=400,
            detail="Provide either 'custom_dlp_patterns' or 'custom_dlp_patterns_json', not both.",
        )

    if req.custom_dlp_patterns is not None:
        raw_patterns: Any = req.custom_dlp_patterns
    elif req.custom_dlp_patterns_json is not None:
        raw_patterns = req.custom_dlp_patterns_json
    else:
        return []

    try:
        compiled = compile_custom_patterns(raw_patterns)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return [
        {"name": cp.name, "pattern": cp.pattern.pattern, "block": bool(cp.block)}
        for cp in compiled
    ]


# ---------------------------------------------------------------------------
# Admin Gateway: Upstreams CRUD + Ops
# ---------------------------------------------------------------------------


@router.get("/upstreams")
async def list_upstreams(request: Request) -> Dict[str, Any]:
    """List registered LLM upstreams with masked API keys only."""
    _require_gateway_admin(request)
    upstream_registry.reload_from_db()
    rows = [_format_upstream_row(r) for r in upstream_registry.list()]
    return {"status": "success", "upstreams": rows}


@router.post("/upstreams", status_code=201)
async def create_upstream(req: UpstreamCreateRequest, request: Request) -> JSONResponse:
    """Register a new internal LLM upstream after air-gap URL validation."""
    actor = _require_gateway_admin(request)
    upstream_id = _validate_upstream_id(req.upstream_id)
    display_name = _validate_non_empty_text(req.display_name, "display_name", 128)
    provider_type = _validate_provider_type(req.provider_type)
    normalized_url = _validate_and_normalize_upstream_url(
        req.base_url,
        actor=actor,
        upstream_id=upstream_id,
        request=request,
    )
    max_concurrent = _validate_int_range(
        req.max_concurrent_requests, "max_concurrent_requests", 1, 16
    )
    max_concurrent_per_user = _validate_int_range(
        req.max_concurrent_per_user, "max_concurrent_per_user", 1, 32
    )
    max_queued_per_user = _validate_int_range(
        req.max_queued_per_user, "max_queued_per_user", 0, 100
    )
    min_request_interval_ms = _validate_int_range(
        req.min_request_interval_ms, "min_request_interval_ms", 0, 60000
    )
    max_queue_size = _validate_int_range(req.max_queue_size, "max_queue_size", 0, 200)
    queue_timeout = _validate_int_range(
        req.queue_timeout_seconds, "queue_timeout_seconds", 1, 600
    )
    request_timeout = _validate_int_range(
        req.request_timeout_seconds, "request_timeout_seconds", 5, 900
    )
    priority = _validate_int_range(req.priority, "priority", 0, 10000)

    api_key_enc: Optional[str] = None
    if req.api_key is not None and req.api_key.strip():
        api_key_enc = encrypt_secret(req.api_key.strip())

    now = int(time.time())
    with atomic_txn():
        existing = fetchone(
            "SELECT upstream_id FROM gateway_upstreams WHERE upstream_id = ?",
            (upstream_id,),
        )
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Upstream '{upstream_id}' already exists.",
            )
        execute_rowcount(
            """
            INSERT INTO gateway_upstreams (
                upstream_id, display_name, provider_type, base_url, api_key_enc,
                max_concurrent_requests, max_concurrent_per_user, max_queued_per_user,
                min_request_interval_ms, max_queue_size, queue_timeout_seconds,
                request_timeout_seconds, is_enabled, priority, health_status,
                last_probe_at, last_probe_error, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'unknown', NULL, NULL, ?, ?)
            """,
            (
                upstream_id,
                display_name,
                provider_type,
                normalized_url,
                api_key_enc,
                max_concurrent,
                max_concurrent_per_user,
                max_queued_per_user,
                min_request_interval_ms,
                max_queue_size,
                queue_timeout,
                request_timeout,
                1 if req.is_enabled else 0,
                priority,
                now,
                now,
            ),
        )
        created_row = fetchone(
            "SELECT * FROM gateway_upstreams WHERE upstream_id = ?",
            (upstream_id,),
        )

    upstream_registry.reload_from_db()
    _log_audit(
        "gateway_upstream_created",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={
            "upstream_id": upstream_id,
            "provider_type": provider_type,
            "has_api_key": bool(api_key_enc),
            "max_concurrent_requests": max_concurrent,
            "max_concurrent_per_user": max_concurrent_per_user,
            "max_queued_per_user": max_queued_per_user,
            "min_request_interval_ms": min_request_interval_ms,
            "max_queue_size": max_queue_size,
            "is_enabled": bool(req.is_enabled),
        },
    )
    return JSONResponse(
        status_code=201,
        content={
            "status": "success",
            "upstream": _format_upstream_row(created_row or {}),
        },
        headers=_NO_STORE_HEADERS,
    )


@router.patch("/upstreams/{upstream_id}")
async def patch_upstream(
    upstream_id: str, req: UpstreamPatchRequest, request: Request
) -> Dict[str, Any]:
    """Update upstream settings, re-validating ``base_url`` and supporting key rotation."""
    actor = _require_gateway_admin(request)
    clean_id = _validate_upstream_id(upstream_id)
    fields_set = getattr(req, "model_fields_set", set())

    updates: List[str] = []
    params: List[Any] = []
    changed_fields: List[str] = []
    key_rotated = False

    if "display_name" in fields_set and req.display_name is not None:
        updates.append("display_name = ?")
        params.append(_validate_non_empty_text(req.display_name, "display_name", 128))
        changed_fields.append("display_name")

    if "provider_type" in fields_set and req.provider_type is not None:
        updates.append("provider_type = ?")
        params.append(_validate_provider_type(req.provider_type))
        changed_fields.append("provider_type")

    if "base_url" in fields_set and req.base_url is not None:
        normalized_url = _validate_and_normalize_upstream_url(
            req.base_url,
            actor=actor,
            upstream_id=clean_id,
            request=request,
        )
        updates.append("base_url = ?")
        params.append(normalized_url)
        changed_fields.append("base_url")

    if "rotate_api_key" in fields_set:
        if req.rotate_api_key is None or not req.rotate_api_key.strip():
            updates.append("api_key_enc = ?")
            params.append(None)
        else:
            updates.append("api_key_enc = ?")
            params.append(encrypt_secret(req.rotate_api_key.strip()))
        key_rotated = True
        changed_fields.append("api_key_rotated")

    if "max_concurrent_requests" in fields_set and req.max_concurrent_requests is not None:
        updates.append("max_concurrent_requests = ?")
        params.append(
            _validate_int_range(
                req.max_concurrent_requests, "max_concurrent_requests", 1, 16
            )
        )
        changed_fields.append("max_concurrent_requests")

    if "max_concurrent_per_user" in fields_set and req.max_concurrent_per_user is not None:
        updates.append("max_concurrent_per_user = ?")
        params.append(
            _validate_int_range(
                req.max_concurrent_per_user, "max_concurrent_per_user", 1, 32
            )
        )
        changed_fields.append("max_concurrent_per_user")

    if "max_queued_per_user" in fields_set and req.max_queued_per_user is not None:
        updates.append("max_queued_per_user = ?")
        params.append(
            _validate_int_range(
                req.max_queued_per_user, "max_queued_per_user", 0, 100
            )
        )
        changed_fields.append("max_queued_per_user")

    if "min_request_interval_ms" in fields_set and req.min_request_interval_ms is not None:
        updates.append("min_request_interval_ms = ?")
        params.append(
            _validate_int_range(
                req.min_request_interval_ms, "min_request_interval_ms", 0, 60000
            )
        )
        changed_fields.append("min_request_interval_ms")

    if "max_queue_size" in fields_set and req.max_queue_size is not None:
        updates.append("max_queue_size = ?")
        params.append(_validate_int_range(req.max_queue_size, "max_queue_size", 0, 200))
        changed_fields.append("max_queue_size")

    if "queue_timeout_seconds" in fields_set and req.queue_timeout_seconds is not None:
        updates.append("queue_timeout_seconds = ?")
        params.append(
            _validate_int_range(
                req.queue_timeout_seconds, "queue_timeout_seconds", 1, 600
            )
        )
        changed_fields.append("queue_timeout_seconds")

    if "request_timeout_seconds" in fields_set and req.request_timeout_seconds is not None:
        updates.append("request_timeout_seconds = ?")
        params.append(
            _validate_int_range(
                req.request_timeout_seconds, "request_timeout_seconds", 5, 900
            )
        )
        changed_fields.append("request_timeout_seconds")

    if "is_enabled" in fields_set and req.is_enabled is not None:
        updates.append("is_enabled = ?")
        params.append(1 if req.is_enabled else 0)
        changed_fields.append("is_enabled")

    if "priority" in fields_set and req.priority is not None:
        updates.append("priority = ?")
        params.append(_validate_int_range(req.priority, "priority", 0, 10000))
        changed_fields.append("priority")

    now = int(time.time())
    with atomic_txn():
        existing = fetchone(
            "SELECT * FROM gateway_upstreams WHERE upstream_id = ?",
            (clean_id,),
        )
        if existing is None:
            raise HTTPException(
                status_code=404, detail=f"Upstream '{clean_id}' not found."
            )
        if updates:
            updates.append("updated_at = ?")
            params.append(now)
            params.append(clean_id)
            execute_rowcount(
                f"UPDATE gateway_upstreams SET {', '.join(updates)} WHERE upstream_id = ?",
                tuple(params),
            )
        updated_row = fetchone(
            "SELECT * FROM gateway_upstreams WHERE upstream_id = ?",
            (clean_id,),
        )

    upstream_registry.reload_from_db()
    if updated_row is not None:
        upstream_registry.queue_for(clean_id, updated_row)
    _log_audit(
        "gateway_upstream_updated",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={
            "upstream_id": clean_id,
            "changed_fields": changed_fields,
            "api_key_rotated": key_rotated,
        },
    )
    return {
        "status": "success",
        "upstream": _format_upstream_row(updated_row or {}),
    }


@router.delete("/upstreams/{upstream_id}")
async def delete_upstream(
    upstream_id: str,
    request: Request,
    force: bool = Query(default=False),
) -> Dict[str, Any]:
    """Delete an upstream; rejects with 409 if active models reference it unless ``force=True``."""
    actor = _require_gateway_admin(request)
    clean_id = _validate_upstream_id(upstream_id)
    deleted_models = 0

    with atomic_txn():
        existing = fetchone(
            "SELECT upstream_id FROM gateway_upstreams WHERE upstream_id = ?",
            (clean_id,),
        )
        if existing is None:
            raise HTTPException(
                status_code=404, detail=f"Upstream '{clean_id}' not found."
            )
        active_row = fetchone(
            "SELECT COUNT(*) AS cnt FROM gateway_models "
            "WHERE upstream_id = ? AND is_enabled = 1",
            (clean_id,),
        )
        active_count = int((active_row or {}).get("cnt") or 0)
        if active_count > 0 and not force:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Upstream '{clean_id}' is referenced by {active_count} active model alias(es). "
                    "Disable/delete those models first or pass force=true."
                ),
            )
        deleted_models = execute_rowcount(
            "DELETE FROM gateway_models WHERE upstream_id = ?",
            (clean_id,),
        )
        execute_rowcount(
            "DELETE FROM gateway_upstreams WHERE upstream_id = ?",
            (clean_id,),
        )

    upstream_registry.reload_from_db()
    _log_audit(
        "gateway_upstream_deleted",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={
            "upstream_id": clean_id,
            "force": bool(force),
            "deleted_models": deleted_models,
        },
    )
    return {
        "status": "success",
        "upstream_id": clean_id,
        "deleted": True,
        "deleted_models": deleted_models,
    }


@router.post("/upstreams/{upstream_id}/test")
async def test_upstream(upstream_id: str, request: Request) -> Dict[str, Any]:
    """Probe ``{base_url}/models`` with DNS revalidation and persist health status."""
    actor = _require_gateway_admin(request)
    clean_id = _validate_upstream_id(upstream_id)
    row = fetchone(
        "SELECT * FROM gateway_upstreams WHERE upstream_id = ?",
        (clean_id,),
    )
    if row is None:
        raise HTTPException(
            status_code=404, detail=f"Upstream '{clean_id}' not found."
        )

    api_key, ok = _decrypt_upstream_key_strict(row.get("api_key_enc"))
    now = int(time.time())
    if not ok:
        err = "api_key_decryption_failed"
        _record_probe_outcome(
            clean_id, health_status="unhealthy", probe_error=err, now=now
        )
        upstream_registry.mark_upstream_unhealthy(clean_id, err)
        _log_audit(
            "gateway_upstream_tested",
            "error",
            actor_username=actor.get("username"),
            request=request,
            details={"upstream_id": clean_id, "healthy": False, "error": err},
        )
        return {
            "status": "success",
            "upstream_id": clean_id,
            "healthy": False,
            "models": [],
            "error": err,
            "latency_ms": 0,
            "health_status": "unhealthy",
            "last_probe_at": now,
            "last_probe_error": err,
        }

    probe = await probe_upstream(str(row.get("base_url") or ""), api_key=api_key)
    health_status = "healthy" if probe.healthy else "unhealthy"
    probe_error = _scrub_error(probe.error, api_key) if not probe.healthy else None
    _record_probe_outcome(
        clean_id, health_status=health_status, probe_error=probe_error, now=now
    )
    if probe.healthy:
        upstream_registry.mark_upstream_healthy(clean_id)
        upstream_registry.record_discovered_models(clean_id, probe.models)
    else:
        upstream_registry.mark_upstream_unhealthy(clean_id, probe_error)
    _log_audit(
        "gateway_upstream_tested",
        "success" if probe.healthy else "warning",
        actor_username=actor.get("username"),
        request=request,
        details={
            "upstream_id": clean_id,
            "healthy": probe.healthy,
            "latency_ms": probe.latency_ms,
            "model_count": len(probe.models),
            "error": probe_error,
        },
    )
    return {
        "status": "success",
        "upstream_id": clean_id,
        "healthy": probe.healthy,
        "models": probe.models,
        "error": probe_error,
        "latency_ms": probe.latency_ms,
        "health_status": health_status,
        "last_probe_at": now,
        "last_probe_error": probe_error,
    }


@router.post("/upstreams/{upstream_id}/sync-models")
async def sync_upstream_models(upstream_id: str, request: Request) -> Dict[str, Any]:
    """Probe upstream ``/models`` and return discovered IDs plus existing alias mappings.

    Never auto-exposes raw upstream model IDs into ``gateway_models`` (INV-08).
    """
    actor = _require_gateway_admin(request)
    clean_id = _validate_upstream_id(upstream_id)
    row = fetchone(
        "SELECT * FROM gateway_upstreams WHERE upstream_id = ?",
        (clean_id,),
    )
    if row is None:
        raise HTTPException(
            status_code=404, detail=f"Upstream '{clean_id}' not found."
        )

    api_key, ok = _decrypt_upstream_key_strict(row.get("api_key_enc"))
    now = int(time.time())
    if not ok:
        err = "api_key_decryption_failed"
        _record_probe_outcome(
            clean_id, health_status="unhealthy", probe_error=err, now=now
        )
        upstream_registry.mark_upstream_unhealthy(clean_id, err)
        raise HTTPException(
            status_code=502,
            detail=f"Failed to sync models from upstream '{clean_id}': {err}",
        )

    probe = await probe_upstream(str(row.get("base_url") or ""), api_key=api_key)
    health_status = "healthy" if probe.healthy else "unhealthy"
    probe_error = _scrub_error(probe.error, api_key) if not probe.healthy else None
    _record_probe_outcome(
        clean_id, health_status=health_status, probe_error=probe_error, now=now
    )
    if probe.healthy:
        upstream_registry.mark_upstream_healthy(clean_id)
        upstream_registry.record_discovered_models(clean_id, probe.models)
    else:
        upstream_registry.mark_upstream_unhealthy(clean_id, probe_error)

    if not probe.healthy:
        _log_audit(
            "gateway_upstream_sync_failed",
            "error",
            actor_username=actor.get("username"),
            request=request,
            details={"upstream_id": clean_id, "error": probe_error},
        )
        raise HTTPException(
            status_code=502,
            detail=f"Failed to sync models from upstream '{clean_id}': {probe_error or 'upstream_unhealthy'}",
        )

    existing_rows = fetchall(
        "SELECT * FROM gateway_models WHERE upstream_id = ? ORDER BY alias_id ASC",
        (clean_id,),
    )
    existing_aliases = [_format_model_row(m) for m in existing_rows]
    mapped_raw_names = {str(m.get("upstream_model_name") or "") for m in existing_rows}
    suggested_aliases = [
        {
            "upstream_model_name": model_id,
            "suggested_alias_id": _suggest_alias_id(model_id),
            "already_mapped": model_id in mapped_raw_names,
        }
        for model_id in probe.models
    ]

    _log_audit(
        "gateway_upstream_models_synced",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={
            "upstream_id": clean_id,
            "discovered_count": len(probe.models),
            "existing_alias_count": len(existing_aliases),
        },
    )
    return {
        "status": "success",
        "upstream_id": clean_id,
        "healthy": True,
        "latency_ms": probe.latency_ms,
        "discovered_models": probe.models,
        "models": probe.models,
        "existing_aliases": existing_aliases,
        "suggested_aliases": suggested_aliases,
    }


# ---------------------------------------------------------------------------
# Admin Gateway: Model Aliases CRUD
# ---------------------------------------------------------------------------


@router.get("/models")
async def list_models(
    request: Request,
    upstream_id: Optional[str] = Query(default=None),
    model_type: Optional[str] = Query(default=None),
    enabled_only: bool = Query(default=False),
) -> Dict[str, Any]:
    """List configured public-to-upstream model alias mappings."""
    _require_gateway_admin(request)
    clauses: List[str] = []
    params: List[Any] = []

    if upstream_id is not None and upstream_id.strip():
        clauses.append("upstream_id = ?")
        params.append(_validate_upstream_id(upstream_id))
    if model_type is not None and model_type.strip():
        mt = model_type.strip().lower()
        if mt not in _VALID_MODEL_TYPES:
            raise HTTPException(
                status_code=400,
                detail="model_type must be 'chat' or 'embedding'.",
            )
        clauses.append("model_type = ?")
        params.append(mt)
    if enabled_only:
        clauses.append("is_enabled = 1")

    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = fetchall(
        f"SELECT * FROM gateway_models{where_sql} ORDER BY alias_id ASC",
        tuple(params),
    )
    return {"status": "success", "models": [_format_model_row(r) for r in rows]}


@router.post("/models", status_code=201)
async def create_model(req: ModelUpsertRequest, request: Request) -> JSONResponse:
    """Create a public model alias mapped to a registered internal upstream model."""
    actor = _require_gateway_admin(request)
    alias_id = _validate_alias_id(req.alias_id)
    display_name = _validate_non_empty_text(req.display_name, "display_name", 128)
    family = (
        _validate_non_empty_text(req.family, "family", 64)
        if req.family is not None and req.family.strip()
        else None
    )
    upstream_id = _validate_upstream_id(req.upstream_id)
    upstream_model_name = _validate_non_empty_text(
        req.upstream_model_name, "upstream_model_name", 256
    )
    model_type = (req.model_type or "").strip().lower()
    if model_type not in _VALID_MODEL_TYPES:
        raise HTTPException(
            status_code=400,
            detail="model_type must be 'chat' or 'embedding'.",
        )
    min_role_tier = (req.min_role_tier or "").strip().lower()
    if min_role_tier not in _VALID_MIN_ROLE_TIERS:
        raise HTTPException(
            status_code=400,
            detail=(
                "min_role_tier must be one of: "
                + ", ".join(sorted(_VALID_MIN_ROLE_TIERS))
                + "."
            ),
        )
    context_length = _validate_optional_positive_int(req.context_length, "context_length")
    max_input_tokens = _validate_optional_positive_int(
        req.max_input_tokens, "max_input_tokens"
    )

    now = int(time.time())
    with atomic_txn():
        upstream = fetchone(
            "SELECT upstream_id FROM gateway_upstreams WHERE upstream_id = ?",
            (upstream_id,),
        )
        if upstream is None:
            raise HTTPException(
                status_code=404, detail=f"Upstream '{upstream_id}' not found."
            )
        existing = fetchone(
            "SELECT alias_id FROM gateway_models WHERE alias_id = ?",
            (alias_id,),
        )
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Model alias '{alias_id}' already exists.",
            )
        execute_rowcount(
            """
            INSERT INTO gateway_models (
                alias_id, display_name, family, upstream_id, upstream_model_name,
                model_type, context_length, max_input_tokens, supports_tools,
                supports_vision, min_role_tier, is_enabled, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alias_id,
                display_name,
                family,
                upstream_id,
                upstream_model_name,
                model_type,
                context_length,
                max_input_tokens,
                1 if req.supports_tools else 0,
                1 if req.supports_vision else 0,
                min_role_tier,
                1 if req.is_enabled else 0,
                now,
                now,
            ),
        )
        created_row = fetchone(
            "SELECT * FROM gateway_models WHERE alias_id = ?",
            (alias_id,),
        )

    _log_audit(
        "gateway_model_created",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={
            "alias_id": alias_id,
            "upstream_id": upstream_id,
            "model_type": model_type,
            "min_role_tier": min_role_tier,
            "is_enabled": bool(req.is_enabled),
        },
    )
    return JSONResponse(
        status_code=201,
        content={"status": "success", "model": _format_model_row(created_row or {})},
    )


@router.patch("/models/{alias_id}")
async def patch_model(
    alias_id: str, req: ModelPatchRequest, request: Request
) -> Dict[str, Any]:
    """Update an existing public model alias mapping."""
    actor = _require_gateway_admin(request)
    clean_alias = _validate_alias_id(alias_id)
    fields_set = getattr(req, "model_fields_set", set())

    if "alias_id" in fields_set and req.alias_id is not None:
        if _validate_alias_id(req.alias_id) != clean_alias:
            raise HTTPException(
                status_code=400,
                detail="Body alias_id does not match path parameter.",
            )

    updates: List[str] = []
    params: List[Any] = []
    changed_fields: List[str] = []
    new_upstream_id: Optional[str] = None

    if "display_name" in fields_set and req.display_name is not None:
        updates.append("display_name = ?")
        params.append(_validate_non_empty_text(req.display_name, "display_name", 128))
        changed_fields.append("display_name")

    if "family" in fields_set:
        fam_val = (
            _validate_non_empty_text(req.family, "family", 64)
            if req.family is not None and req.family.strip()
            else None
        )
        updates.append("family = ?")
        params.append(fam_val)
        changed_fields.append("family")

    if "upstream_id" in fields_set and req.upstream_id is not None:
        new_upstream_id = _validate_upstream_id(req.upstream_id)
        updates.append("upstream_id = ?")
        params.append(new_upstream_id)
        changed_fields.append("upstream_id")

    if "upstream_model_name" in fields_set and req.upstream_model_name is not None:
        updates.append("upstream_model_name = ?")
        params.append(
            _validate_non_empty_text(
                req.upstream_model_name, "upstream_model_name", 256
            )
        )
        changed_fields.append("upstream_model_name")

    if "model_type" in fields_set and req.model_type is not None:
        mt = req.model_type.strip().lower()
        if mt not in _VALID_MODEL_TYPES:
            raise HTTPException(
                status_code=400,
                detail="model_type must be 'chat' or 'embedding'.",
            )
        updates.append("model_type = ?")
        params.append(mt)
        changed_fields.append("model_type")

    if "context_length" in fields_set:
        updates.append("context_length = ?")
        params.append(
            _validate_optional_positive_int(req.context_length, "context_length")
        )
        changed_fields.append("context_length")

    if "max_input_tokens" in fields_set:
        updates.append("max_input_tokens = ?")
        params.append(
            _validate_optional_positive_int(req.max_input_tokens, "max_input_tokens")
        )
        changed_fields.append("max_input_tokens")

    if "supports_tools" in fields_set and req.supports_tools is not None:
        updates.append("supports_tools = ?")
        params.append(1 if req.supports_tools else 0)
        changed_fields.append("supports_tools")

    if "supports_vision" in fields_set and req.supports_vision is not None:
        updates.append("supports_vision = ?")
        params.append(1 if req.supports_vision else 0)
        changed_fields.append("supports_vision")

    if "min_role_tier" in fields_set and req.min_role_tier is not None:
        tier = req.min_role_tier.strip().lower()
        if tier not in _VALID_MIN_ROLE_TIERS:
            raise HTTPException(
                status_code=400,
                detail=(
                    "min_role_tier must be one of: "
                    + ", ".join(sorted(_VALID_MIN_ROLE_TIERS))
                    + "."
                ),
            )
        updates.append("min_role_tier = ?")
        params.append(tier)
        changed_fields.append("min_role_tier")

    if "is_enabled" in fields_set and req.is_enabled is not None:
        updates.append("is_enabled = ?")
        params.append(1 if req.is_enabled else 0)
        changed_fields.append("is_enabled")

    now = int(time.time())
    with atomic_txn():
        existing = fetchone(
            "SELECT * FROM gateway_models WHERE alias_id = ?",
            (clean_alias,),
        )
        if existing is None:
            raise HTTPException(
                status_code=404, detail=f"Model alias '{clean_alias}' not found."
            )
        if new_upstream_id is not None:
            upstream = fetchone(
                "SELECT upstream_id FROM gateway_upstreams WHERE upstream_id = ?",
                (new_upstream_id,),
            )
            if upstream is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Upstream '{new_upstream_id}' not found.",
                )
        if updates:
            updates.append("updated_at = ?")
            params.append(now)
            params.append(clean_alias)
            execute_rowcount(
                f"UPDATE gateway_models SET {', '.join(updates)} WHERE alias_id = ?",
                tuple(params),
            )
        updated_row = fetchone(
            "SELECT * FROM gateway_models WHERE alias_id = ?",
            (clean_alias,),
        )

    _log_audit(
        "gateway_model_updated",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={"alias_id": clean_alias, "changed_fields": changed_fields},
    )
    return {"status": "success", "model": _format_model_row(updated_row or {})}


@router.delete("/models/{alias_id}")
async def delete_model(alias_id: str, request: Request) -> Dict[str, Any]:
    """Delete a public model alias mapping."""
    actor = _require_gateway_admin(request)
    clean_alias = _validate_alias_id(alias_id)
    with atomic_txn():
        deleted = execute_rowcount(
            "DELETE FROM gateway_models WHERE alias_id = ?",
            (clean_alias,),
        )
        if deleted == 0:
            raise HTTPException(
                status_code=404, detail=f"Model alias '{clean_alias}' not found."
            )

    _log_audit(
        "gateway_model_deleted",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={"alias_id": clean_alias},
    )
    return {"status": "success", "alias_id": clean_alias, "deleted": True}


# ---------------------------------------------------------------------------
# Admin Gateway: Project Policies
# ---------------------------------------------------------------------------


@router.get("/project-policies/{project_id}")
async def get_project_policy(project_id: str, request: Request) -> Dict[str, Any]:
    """Fetch a project's AI quota, model allowlist, key TTL, and DLP policy."""
    _require_gateway_admin(request)
    clean_pid = _validate_project_id(project_id)
    row = fetchone(
        "SELECT * FROM project_policies WHERE project_id = ?",
        (clean_pid,),
    )
    return {"status": "success", "policy": _format_policy_row(clean_pid, row)}


@router.put("/project-policies/{project_id}")
async def put_project_policy(
    project_id: str, req: ProjectPolicyRequest, request: Request
) -> Dict[str, Any]:
    """Upsert a project's ceiling policy with ReDoS-safe DLP pattern validation."""
    actor = _require_gateway_admin(request)
    clean_pid = _validate_project_id(project_id)
    display_name = (
        _validate_non_empty_text(req.display_name, "display_name", 128)
        if req.display_name is not None and req.display_name.strip()
        else None
    )
    allowed_models = _parse_allowed_models_input(req)
    try:
        validated_patterns = _parse_and_validate_custom_patterns(req)
    except HTTPException as exc:
        _log_audit(
            "gateway_project_policy_rejected",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"project_id": clean_pid, "reason": str(exc.detail)},
        )
        raise

    max_rpm = _validate_optional_positive_int(req.max_rpm_limit, "max_rpm_limit")
    max_tpm = _validate_optional_positive_int(req.max_tpm_limit, "max_tpm_limit")
    max_daily = _validate_optional_positive_int(
        req.max_daily_token_limit, "max_daily_token_limit"
    )
    proj_daily = _validate_optional_positive_int(
        req.project_daily_token_limit, "project_daily_token_limit"
    )
    max_concurrent = _validate_int_range(
        req.max_concurrent_requests, "max_concurrent_requests", 1, 256
    )
    max_concurrent_per_user = _validate_optional_int_range(
        req.max_concurrent_per_user, "max_concurrent_per_user", 1, 32
    )
    max_queued_per_user = _validate_optional_int_range(
        req.max_queued_per_user, "max_queued_per_user", 0, 100
    )
    min_request_interval_ms = _validate_optional_int_range(
        req.min_request_interval_ms, "min_request_interval_ms", 0, 60000
    )
    max_key_ttl = _validate_int_range(
        req.max_key_ttl_days, "max_key_ttl_days", 1, 3650
    )

    models_json = json.dumps(allowed_models)
    patterns_json = json.dumps(validated_patterns)
    now = int(time.time())
    actor_name = str(actor.get("username") or "admin")

    with atomic_txn():
        execute_rowcount(
            """
            INSERT INTO project_policies (
                project_id, display_name, allow_all_models, allowed_models_json,
                max_rpm_limit, max_tpm_limit, max_daily_token_limit,
                project_daily_token_limit, max_concurrent_requests,
                max_concurrent_per_user, max_queued_per_user, min_request_interval_ms,
                max_key_ttl_days, block_secrets, block_db_passwords, block_jwt_tokens,
                custom_dlp_patterns_json, updated_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (project_id) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                allow_all_models = EXCLUDED.allow_all_models,
                allowed_models_json = EXCLUDED.allowed_models_json,
                max_rpm_limit = EXCLUDED.max_rpm_limit,
                max_tpm_limit = EXCLUDED.max_tpm_limit,
                max_daily_token_limit = EXCLUDED.max_daily_token_limit,
                project_daily_token_limit = EXCLUDED.project_daily_token_limit,
                max_concurrent_requests = EXCLUDED.max_concurrent_requests,
                max_concurrent_per_user = EXCLUDED.max_concurrent_per_user,
                max_queued_per_user = EXCLUDED.max_queued_per_user,
                min_request_interval_ms = EXCLUDED.min_request_interval_ms,
                max_key_ttl_days = EXCLUDED.max_key_ttl_days,
                block_secrets = EXCLUDED.block_secrets,
                block_db_passwords = EXCLUDED.block_db_passwords,
                block_jwt_tokens = EXCLUDED.block_jwt_tokens,
                custom_dlp_patterns_json = EXCLUDED.custom_dlp_patterns_json,
                updated_by = EXCLUDED.updated_by,
                updated_at = EXCLUDED.updated_at
            """,
            (
                clean_pid,
                display_name,
                1 if req.allow_all_models else 0,
                models_json,
                max_rpm,
                max_tpm,
                max_daily,
                proj_daily,
                max_concurrent,
                max_concurrent_per_user,
                max_queued_per_user,
                min_request_interval_ms,
                max_key_ttl,
                1 if req.block_secrets else 0,
                1 if req.block_db_passwords else 0,
                1 if req.block_jwt_tokens else 0,
                patterns_json,
                actor_name,
                now,
                now,
            ),
        )
        saved_row = fetchone(
            "SELECT * FROM project_policies WHERE project_id = ?",
            (clean_pid,),
        )

    _log_audit(
        "gateway_project_policy_updated",
        "success",
        actor_username=actor_name,
        request=request,
        details={
            "project_id": clean_pid,
            "allow_all_models": bool(req.allow_all_models),
            "allowed_models_count": len(allowed_models),
            "max_rpm_limit": max_rpm,
            "max_tpm_limit": max_tpm,
            "max_daily_token_limit": max_daily,
            "project_daily_token_limit": proj_daily,
            "max_concurrent_requests": max_concurrent,
            "max_concurrent_per_user": max_concurrent_per_user,
            "max_queued_per_user": max_queued_per_user,
            "min_request_interval_ms": min_request_interval_ms,
            "max_key_ttl_days": max_key_ttl,
            "block_secrets": bool(req.block_secrets),
            "block_db_passwords": bool(req.block_db_passwords),
            "block_jwt_tokens": bool(req.block_jwt_tokens),
            "custom_dlp_patterns_count": len(validated_patterns),
        },
    )
    return {"status": "success", "policy": _format_policy_row(clean_pid, saved_row)}


# ---------------------------------------------------------------------------
# Admin Gateway: Runtime Status, Audit Logs, Purge & Settings
# ---------------------------------------------------------------------------


@router.get("/health")
async def gateway_admin_health(
    request: Request,
    probe: bool = Query(default=False),
) -> JSONResponse:
    """Return full gateway health and per-upstream circuit-breaker states (admin only)."""
    _require_gateway_admin(request)
    upstream_registry.reload_from_db()

    if probe:
        enabled_rows = fetchall(
            "SELECT * FROM gateway_upstreams "
            "WHERE is_enabled = 1 ORDER BY priority ASC, upstream_id ASC"
        )
        now = int(time.time())
        for row in enabled_rows:
            uid = str(row.get("upstream_id") or "").strip()
            if not uid:
                continue
            api_key, ok = _decrypt_upstream_key_strict(row.get("api_key_enc"))
            if not ok:
                err = "api_key_decryption_failed"
                _record_probe_outcome(
                    uid, health_status="unhealthy", probe_error=err, now=now
                )
                upstream_registry.mark_upstream_unhealthy(uid, err)
                continue
            result = await probe_upstream(
                str(row.get("base_url") or ""), api_key=api_key, timeout=5.0
            )
            health_status = "healthy" if result.healthy else "unhealthy"
            probe_error = (
                _scrub_error(result.error, api_key) if not result.healthy else None
            )
            _record_probe_outcome(
                uid, health_status=health_status, probe_error=probe_error, now=now
            )
            if result.healthy:
                upstream_registry.mark_upstream_healthy(uid)
                upstream_registry.record_discovered_models(uid, result.models)
            else:
                upstream_registry.mark_upstream_unhealthy(uid, probe_error)

    summary = upstream_registry.get_gateway_health_summary(include_admin_details=True)
    summary["probed"] = bool(probe)
    return JSONResponse(content=summary, headers=_NO_STORE_HEADERS)


@router.get("/queue-status")
async def queue_status(request: Request) -> Dict[str, Any]:
    """Return live fair-concurrency queue snapshots from ``UpstreamRegistry``."""
    _require_gateway_admin(request)
    upstream_registry.reload_from_db()
    return {"status": "success", "queues": upstream_registry.queue_snapshots()}


@router.get("/live-sessions")
async def get_live_sessions(
    request: Request,
    username: Optional[str] = Query(default=None),
    project_id: Optional[str] = Query(default=None),
) -> JSONResponse:
    """Return live queued/running gateway sessions and anti-spam metrics."""
    _require_gateway_admin(request)
    allowed_projects: Optional[Set[str]] = None
    if project_id is not None and project_id.strip():
        clean_pid = _validate_project_id(project_id)
        allowed_projects = {clean_pid}
    clean_username = (
        username.strip() if (username is not None and username.strip()) else None
    )
    snap = live_sessions.snapshot(
        allowed_projects=allowed_projects,
        username=clean_username,
    )
    return JSONResponse(
        content={"status": "success", **snap},
        headers=_NO_STORE_HEADERS,
    )


@router.post("/live-sessions/user/{username}/cancel")
async def cancel_user_live_sessions(username: str, request: Request) -> JSONResponse:
    """Cancel all queued/running gateway sessions belonging to ``username``."""
    actor = _require_gateway_admin(request)
    clean_username = _validate_non_empty_text(username, "username", 128)
    count = live_sessions.cancel_user(clean_username)
    _log_audit(
        "gateway_user_sessions_cancelled",
        "success",
        actor_username=actor.get("username"),
        target_username=clean_username,
        request=request,
        details={"username": clean_username, "cancelled_count": count},
    )
    return JSONResponse(
        content={
            "status": "success",
            "cancelled_count": count,
            "username": clean_username,
        },
        headers=_NO_STORE_HEADERS,
    )


@router.post("/live-sessions/{request_id}/cancel")
async def cancel_live_session(request_id: str, request: Request) -> JSONResponse:
    """Cancel a single queued/running gateway session by ``request_id``."""
    actor = _require_gateway_admin(request)
    clean_rid = _validate_non_empty_text(request_id, "request_id", 128)
    sessions = live_sessions.snapshot().get("sessions", [])
    match = next((s for s in sessions if s.get("request_id") == clean_rid), None)
    if match is None:
        raise HTTPException(
            status_code=404,
            detail=f"Live session '{clean_rid}' not found.",
        )
    cancelled = live_sessions.cancel_request(clean_rid)
    _log_audit(
        "gateway_session_cancelled",
        "success",
        actor_username=actor.get("username"),
        target_username=match.get("username"),
        request=request,
        details={
            "request_id": clean_rid,
            "project_id": match.get("project_id"),
            "cancelled": bool(cancelled),
        },
    )
    return JSONResponse(
        content={
            "status": "success",
            "cancelled": bool(cancelled),
            "request_id": clean_rid,
        },
        headers=_NO_STORE_HEADERS,
    )


@router.get("/audit-logs")
async def admin_audit_logs(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    username: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    model_alias: Optional[str] = Query(default=None),
    has_dlp: Optional[bool] = Query(default=None),
    since: Optional[str] = Query(default=None),
    until: Optional[str] = Query(default=None),
    from_ts: Optional[str] = Query(default=None),
    to_ts: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=_MAX_AUDIT_LIMIT),
    offset: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    """Paginated global ``gateway_audit_logs`` query for gateway admins."""
    _require_gateway_admin(request)
    eff_since_vals = [
        v for v in (_parse_ts_param(since, "since"), _parse_ts_param(from_ts, "from_ts")) if v is not None
    ]
    eff_until_vals = [
        v for v in (_parse_ts_param(until, "until"), _parse_ts_param(to_ts, "to_ts")) if v is not None
    ]
    since_ts = max(eff_since_vals) if eff_since_vals else None
    until_ts = min(eff_until_vals) if eff_until_vals else None

    logs, total = _query_audit_logs(
        is_global=True,
        scoped_projects=set(),
        project_id=project_id,
        username=username,
        status=status,
        model_alias=model_alias,
        has_dlp=has_dlp,
        dlp_only=False,
        since_ts=since_ts,
        until_ts=until_ts,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "success",
        "logs": logs,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/audit-logs/purge")
async def purge_audit(
    request: Request,
    body: Optional[AuditPurgeRequest] = Body(default=None),
    retention_days: Optional[int] = Query(default=None),
    days: Optional[int] = Query(default=None),
) -> Dict[str, Any]:
    """Purge ``gateway_audit_logs`` older than ``retention_days`` (default configured setting)."""
    actor = _require_gateway_admin(request)
    raw_days: Any = None
    if body is not None:
        if body.retention_days is not None:
            raw_days = body.retention_days
        elif body.days is not None:
            raw_days = body.days
    if raw_days is None:
        if retention_days is not None:
            raw_days = retention_days
        elif days is not None:
            raw_days = days
    if raw_days is None:
        eff_days = int(get_gateway_settings().audit_retention_days)
    else:
        eff_days = _validate_int_range(
            raw_days, "retention_days", _MIN_RETENTION_DAYS, _MAX_RETENTION_DAYS
        )

    cutoff_ts = int(time.time()) - eff_days * 86400
    with atomic_txn():
        deleted = execute_rowcount(
            "DELETE FROM gateway_audit_logs WHERE created_at < ?",
            (cutoff_ts,),
        )

    _log_audit(
        "gateway_audit_purged",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={
            "retention_days": eff_days,
            "cutoff_ts": cutoff_ts,
            "deleted_count": deleted,
        },
    )
    return {
        "status": "success",
        "retention_days": eff_days,
        "cutoff_ts": cutoff_ts,
        "deleted_count": deleted,
        "purged_count": deleted,
    }


@router.get("/settings")
async def get_settings(request: Request) -> Dict[str, Any]:
    """Return effective typed Gateway/ODC runtime settings."""
    _require_gateway_admin(request)
    return {
        "status": "success",
        "settings": _serialize_settings(get_gateway_settings()),
        "locked_fields": get_locked_setting_fields(),
        "smart_context_stats": _compute_smart_context_stats(7),
    }


@router.put("/settings")
async def put_settings(payload: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """Update mutable ``gw.*``/``odc.*`` settings; translates lock errors to HTTPException."""
    actor = _require_gateway_admin(request)
    try:
        updated = update_gateway_settings(payload)
    except GatewaySettingsError as exc:
        _log_audit(
            "gateway_settings_update_denied",
            "denied" if exc.status_code == 403 else "error",
            actor_username=actor.get("username"),
            request=request,
            details={
                "code": exc.code,
                "status_code": exc.status_code,
                "keys": sorted(str(k) for k in payload.keys())
                if isinstance(payload, dict)
                else [],
            },
        )
        raise HTTPException(
            status_code=exc.status_code,
            detail=f"{exc.code}: {exc.detail}",
            headers={"X-Error-Code": exc.code},
        ) from exc

    _log_audit(
        "gateway_settings_updated",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={"keys": sorted(str(k) for k in payload.keys())},
    )
    return {
        "status": "success",
        "settings": updated,
        "locked_fields": get_locked_setting_fields(),
        "smart_context_stats": _compute_smart_context_stats(7),
    }


# ---------------------------------------------------------------------------
# Admin Gateway: Role Catalog & Per-User Custom Permissions
# ---------------------------------------------------------------------------


def _raise_role_policy(
    exc: PolicyViolation,
    *,
    actor: Dict[str, Any],
    request: Request,
    event_type: str,
    target_username: Optional[str] = None,
) -> None:
    _log_audit(
        event_type,
        "denied" if exc.status_code == 403 else "error",
        actor_username=actor.get("username"),
        target_username=target_username,
        request=request,
        details={"code": exc.code, "status_code": exc.status_code, "detail": exc.detail},
    )
    raise HTTPException(
        status_code=exc.status_code,
        detail=f"{exc.code}: {exc.detail}",
        headers={"X-Error-Code": exc.code},
    ) from exc


@router.get("/roles")
async def list_role_definitions(request: Request) -> Dict[str, Any]:
    """Return all DB-seeded/custom role definitions, permissions, and MCP tool catalog."""
    _require_gateway_admin(request)
    return {
        "status": "success",
        "roles": role_catalog.list_roles(),
        "permission_catalog": role_catalog.get_permission_catalog(),
        "permission_groups": role_catalog.get_permission_groups(),
        "mcp_tool_catalog": role_catalog.get_mcp_tool_catalog(),
        "mcp_tool_groups": role_catalog.get_mcp_tool_groups(),
    }


@router.get("/roles/permissions-catalog")
async def get_permissions_catalog(request: Request) -> Dict[str, Any]:
    """Return the canonical granular permission and MCP tool catalogs grouped by domain."""
    _require_gateway_admin(request)
    return {
        "status": "success",
        "permission_catalog": role_catalog.get_permission_catalog(),
        "permission_groups": role_catalog.get_permission_groups(),
        "groups": role_catalog.get_permission_groups(),
        "mcp_tool_catalog": role_catalog.get_mcp_tool_catalog(),
        "mcp_tool_groups": role_catalog.get_mcp_tool_groups(),
    }


@router.post("/roles/reset-defaults")
async def reset_default_role_definitions(request: Request) -> Dict[str, Any]:
    """Reset the 10 system default roles back to ``default_roles_seed.json``."""
    actor = _require_gateway_admin(request)
    reset_count = role_catalog.seed_default_roles(
        force_reset=True,
        actor_username=str(actor.get("username") or "admin"),
    )
    _log_audit(
        "roles_reset_defaults",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={"reset_count": reset_count},
    )
    return {
        "status": "success",
        "reset_count": reset_count,
        "roles": role_catalog.list_roles(),
    }


@router.post("/roles", status_code=201)
async def create_role_definition(
    req: RoleCreateRequest, request: Request
) -> JSONResponse:
    """Create a custom role definition in ``role_definitions``."""
    actor = _require_gateway_admin(request)
    payload = req.model_dump()
    try:
        role = role_catalog.create_role(
            payload,
            actor_username=str(actor.get("username") or "admin"),
        )
    except PolicyViolation as exc:
        _raise_role_policy(exc, actor=actor, request=request, event_type="role_create_denied")

    _log_audit(
        "role_created",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={
            "role_id": role["role_id"],
            "base_role": role["base_role"],
            "creatable_by_pm": role["creatable_by_pm"],
            "capabilities_count": len(role["capabilities"]),
        },
    )
    return JSONResponse(
        content={"status": "success", "role": role},
        status_code=201,
        headers=_NO_STORE_HEADERS,
    )


@router.patch("/roles/{role_id}")
async def update_role_definition(
    role_id: str, req: RoleUpdateRequest, request: Request
) -> Dict[str, Any]:
    """Customize an existing system or custom role definition."""
    actor = _require_gateway_admin(request)
    fields_set = getattr(req, "model_fields_set", set())
    payload = {k: getattr(req, k) for k in fields_set}
    try:
        role = role_catalog.update_role(
            role_id,
            payload,
            actor_username=str(actor.get("username") or "admin"),
        )
    except PolicyViolation as exc:
        _raise_role_policy(exc, actor=actor, request=request, event_type="role_update_denied")

    _log_audit(
        "role_updated",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={"role_id": role["role_id"], "fields": sorted(fields_set)},
    )
    return {"status": "success", "role": role}


@router.delete("/roles/{role_id}")
async def delete_role_definition(role_id: str, request: Request) -> Dict[str, Any]:
    """Delete a custom role definition (system roles are protected)."""
    actor = _require_gateway_admin(request)
    try:
        deleted = role_catalog.delete_role(
            role_id,
            actor_username=str(actor.get("username") or "admin"),
        )
    except PolicyViolation as exc:
        _raise_role_policy(exc, actor=actor, request=request, event_type="role_delete_denied")

    _log_audit(
        "role_deleted",
        "success",
        actor_username=actor.get("username"),
        request=request,
        details={"role_id": role_id.strip().lower(), "deleted": bool(deleted)},
    )
    return {
        "status": "success",
        "deleted": bool(deleted),
        "role_id": role_id.strip().lower(),
    }


@router.get("/users/{username}/permissions")
async def get_admin_user_permissions(username: str, request: Request) -> Dict[str, Any]:
    """Return a user's role default capabilities, effective overrides, and diff."""
    actor = _require_gateway_admin(request)
    try:
        perms = role_catalog.get_user_permissions(username)
    except PolicyViolation as exc:
        _raise_role_policy(
            exc,
            actor=actor,
            request=request,
            event_type="user_permissions_read_denied",
            target_username=username,
        )
    return {"status": "success", **perms}


@router.put("/users/{username}/permissions")
async def put_admin_user_permissions(
    username: str, req: UserPermissionsUpdateRequest, request: Request
) -> Dict[str, Any]:
    """Customize or reset a specific user's effective capabilities and MCP tools."""
    actor = _require_gateway_admin(request)
    try:
        result = role_catalog.set_user_custom_permissions(
            username,
            capabilities=req.capabilities,
            role_preset=req.role_preset,
            reset_to_role_default=bool(req.reset_to_role_default),
            allowed_tools=req.allowed_tools,
            mcp_tools=req.mcp_tools,
            reset_mcp_tools_to_role=bool(req.reset_mcp_tools_to_role),
            actor_username=str(actor.get("username") or "admin"),
            actor_is_admin=True,
            actor_projects=set(),
        )
    except PolicyViolation as exc:
        _raise_role_policy(
            exc,
            actor=actor,
            request=request,
            event_type="user_permissions_customize_denied",
            target_username=username,
        )

    _log_audit(
        "user_permissions_customized",
        "success",
        actor_username=actor.get("username"),
        target_username=result["username"],
        request=request,
        details={
            "role_preset": result["role_preset"],
            "base_role": result["base_role"],
            "reset_to_role_default": bool(req.reset_to_role_default),
            "reset_mcp_tools_to_role": bool(req.reset_mcp_tools_to_role),
            "added_capabilities": result["added_capabilities"],
            "removed_capabilities": result["removed_capabilities"],
            "added_mcp_tools": result["added_mcp_tools"],
            "removed_mcp_tools": result["removed_mcp_tools"],
            "is_customized": result["is_customized"],
        },
    )
    return {"status": "success", **result}


# ---------------------------------------------------------------------------
# Read-Only Audit Router (/audit/*)
# ---------------------------------------------------------------------------


@audit_router.get("/gateway-logs")
async def audit_gateway_logs(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    username: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    model_alias: Optional[str] = Query(default=None),
    has_dlp: Optional[bool] = Query(default=None),
    since: Optional[str] = Query(default=None),
    until: Optional[str] = Query(default=None),
    from_ts: Optional[str] = Query(default=None),
    to_ts: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=_MAX_AUDIT_LIMIT),
    offset: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    """Read-only ``gateway_audit_logs`` strictly scoped to caller's permitted projects."""
    actor = _require_audit_reader(request)
    eff_since_vals = [
        v for v in (_parse_ts_param(since, "since"), _parse_ts_param(from_ts, "from_ts")) if v is not None
    ]
    eff_until_vals = [
        v for v in (_parse_ts_param(until, "until"), _parse_ts_param(to_ts, "to_ts")) if v is not None
    ]
    since_ts = max(eff_since_vals) if eff_since_vals else None
    until_ts = min(eff_until_vals) if eff_until_vals else None

    logs, total = _query_audit_logs(
        is_global=bool(actor["is_global"]),
        scoped_projects=set(actor["scoped_projects"]),
        project_id=project_id,
        username=username,
        status=status,
        model_alias=model_alias,
        has_dlp=has_dlp,
        dlp_only=False,
        since_ts=since_ts,
        until_ts=until_ts,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "success",
        "scope": "global" if actor["is_global"] else "project",
        "logs": logs,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@audit_router.get("/dlp-alerts")
async def audit_dlp_alerts(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    username: Optional[str] = Query(default=None),
    model_alias: Optional[str] = Query(default=None),
    since: Optional[str] = Query(default=None),
    until: Optional[str] = Query(default=None),
    from_ts: Optional[str] = Query(default=None),
    to_ts: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=_MAX_AUDIT_LIMIT),
    offset: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    """Read-only DLP findings and blocked requests, strictly project-scoped."""
    actor = _require_audit_reader(request)
    eff_since_vals = [
        v for v in (_parse_ts_param(since, "since"), _parse_ts_param(from_ts, "from_ts")) if v is not None
    ]
    eff_until_vals = [
        v for v in (_parse_ts_param(until, "until"), _parse_ts_param(to_ts, "to_ts")) if v is not None
    ]
    since_ts = max(eff_since_vals) if eff_since_vals else None
    until_ts = min(eff_until_vals) if eff_until_vals else None

    alerts, total = _query_audit_logs(
        is_global=bool(actor["is_global"]),
        scoped_projects=set(actor["scoped_projects"]),
        project_id=project_id,
        username=username,
        status=None,
        model_alias=model_alias,
        has_dlp=True,
        dlp_only=True,
        since_ts=since_ts,
        until_ts=until_ts,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "success",
        "scope": "global" if actor["is_global"] else "project",
        "alerts": alerts,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def _resolve_matrix_persona_and_preset(
    acct: Dict[str, Any], profile: Optional[Dict[str, Any]]
) -> Tuple[str, str]:
    base_role = (acct.get("role") or "reader").strip().lower()
    explicit_preset = (acct.get("role_preset") or "").strip().lower()
    prof_persona = ((profile or {}).get("primary_persona") or "").strip().lower()
    if prof_persona:
        persona = prof_persona
    elif explicit_preset:
        persona = explicit_preset
    elif base_role == "reader":
        persona = "client"
    elif base_role == "admin":
        persona = "admin"
    else:
        persona = "developer"
    role_preset = explicit_preset or persona
    return persona, role_preset


@audit_router.get("/access-matrix")
async def audit_access_matrix(
    request: Request,
    project_id: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """Read-only access matrix (never exposes password hashes, tokens, or key secrets)."""
    actor = _require_audit_reader(request)
    is_global = bool(actor["is_global"])
    scoped_projects: Set[str] = set(actor["scoped_projects"])

    filter_pid: Optional[str] = None
    if project_id is not None and project_id.strip():
        filter_pid = _validate_project_id(project_id)
        if not is_global and filter_pid not in scoped_projects:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: Not authorized to inspect project '{filter_pid}'.",
            )

    accounts = fetchall(
        """
        SELECT
            username, role, allowed_tools, allowed_projects, email, display_name,
            status, managed_by, role_preset, primary_project_id,
            disabled_at, disabled_by, disabled_reason,
            last_login_at, created_at, updated_at
        FROM mcp_accounts
        ORDER BY username ASC
        """
    )
    profiles = fetchall("SELECT username, primary_persona FROM account_persona_profiles")
    prof_map = {str(p["username"]): p for p in profiles if p.get("username")}

    llm_rows = fetchall(
        """
        SELECT
            username, llm_enabled, allowed_models_json,
            rpm_limit, tpm_limit, daily_token_limit, max_concurrent_requests
        FROM user_llm_policies
        """
    )
    llm_map = {str(r["username"]): r for r in llm_rows if r.get("username")}

    now = int(time.time())
    gw_keys = fetchall(
        """
        SELECT username, project_id
        FROM gateway_keys
        WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > ?)
        """,
        (now,),
    )
    api_keys = fetchall(
        """
        SELECT username, allowed_projects
        FROM auth_api_keys
        WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > ?)
        """,
        (now,),
    )

    # Pre-index account project sets for effective PAT key scoping.
    acct_project_sets: Dict[str, Set[str]] = {
        str(a["username"]): _parse_project_set(a.get("allowed_projects"))
        for a in accounts
        if a.get("username")
    }

    gw_key_counts: Dict[str, int] = {}
    for k in gw_keys:
        uname = str(k.get("username") or "")
        kpid = (k.get("project_id") or "").strip()
        if not uname:
            continue
        if filter_pid is not None and kpid != filter_pid:
            continue
        if not is_global and kpid not in scoped_projects:
            continue
        gw_key_counts[uname] = gw_key_counts.get(uname, 0) + 1

    api_key_counts: Dict[str, int] = {}
    for k in api_keys:
        uname = str(k.get("username") or "")
        if not uname:
            continue
        k_raw = (k.get("allowed_projects") or "*").strip()
        if k_raw == "__none__":
            continue
        k_set = _parse_project_set(k_raw)
        acct_set = acct_project_sets.get(uname, set())
        if "*" in k_set:
            eff_set = acct_set
        elif "*" in acct_set:
            eff_set = k_set
        else:
            eff_set = k_set.intersection(acct_set)
        if filter_pid is not None:
            if "*" not in eff_set and filter_pid not in eff_set:
                continue
        if not is_global:
            if not eff_set or "*" in eff_set or not eff_set.intersection(scoped_projects):
                continue
        api_key_counts[uname] = api_key_counts.get(uname, 0) + 1

    entries: List[Dict[str, Any]] = []
    for acct in accounts:
        uname = str(acct.get("username") or "")
        if not uname:
            continue
        raw_allowed = (acct.get("allowed_projects") or "").strip()
        target_set = _parse_project_set(raw_allowed)

        if not is_global:
            if not target_set or "*" in target_set or "__none__" in target_set:
                continue
            shared = target_set.intersection(scoped_projects)
            if not shared:
                continue
            if filter_pid is not None and filter_pid not in shared:
                continue
            visible_projects = sorted(shared)
            visible_allowed_str = ",".join(visible_projects)
            external_count = len(target_set - scoped_projects)
            raw_primary = (acct.get("primary_project_id") or "").strip() or None
            visible_primary = raw_primary if raw_primary in scoped_projects else None
        else:
            if filter_pid is not None:
                if "*" not in target_set and filter_pid not in target_set:
                    continue
            visible_projects = sorted(target_set)
            visible_allowed_str = raw_allowed or "*"
            external_count = 0
            visible_primary = (acct.get("primary_project_id") or "").strip() or None

        persona, role_preset = _resolve_matrix_persona_and_preset(
            acct, prof_map.get(uname)
        )
        llm_row = llm_map.get(uname)
        if persona in _HARD_DENY_LLM_PRESETS or role_preset in _HARD_DENY_LLM_PRESETS:
            llm_enabled = False
        elif llm_row is not None:
            llm_enabled = bool(llm_row.get("llm_enabled"))
        else:
            llm_enabled = True

        allowed_models: Optional[List[str]] = None
        if llm_row is not None and llm_row.get("allowed_models_json") is not None:
            allowed_models = [
                str(m).strip()
                for m in _safe_json_list(llm_row.get("allowed_models_json"))
                if str(m).strip()
            ]

        gw_cnt = gw_key_counts.get(uname, 0)
        api_cnt = api_key_counts.get(uname, 0)
        entries.append(
            {
                "username": uname,
                "display_name": acct.get("display_name"),
                "email": acct.get("email"),
                "role": acct.get("role"),
                "role_preset": role_preset,
                "primary_persona": persona,
                "managed_by": acct.get("managed_by"),
                "allowed_projects": visible_allowed_str,
                "allowed_project_list": visible_projects,
                "external_project_count": external_count,
                "primary_project_id": visible_primary,
                "status": (acct.get("status") or "active").strip().lower(),
                "llm_enabled": llm_enabled,
                "allowed_models": allowed_models,
                "rpm_limit": llm_row.get("rpm_limit") if llm_row else None,
                "tpm_limit": llm_row.get("tpm_limit") if llm_row else None,
                "daily_token_limit": llm_row.get("daily_token_limit") if llm_row else None,
                "max_concurrent_requests": llm_row.get("max_concurrent_requests")
                if llm_row
                else None,
                "active_gateway_keys": gw_cnt,
                "active_api_keys": api_cnt,
                "active_key_count": gw_cnt + api_cnt,
                "disabled_at": acct.get("disabled_at"),
                "disabled_by": acct.get("disabled_by"),
                "disabled_reason": acct.get("disabled_reason"),
                "last_login_at": acct.get("last_login_at"),
                "created_at": acct.get("created_at"),
                "updated_at": acct.get("updated_at"),
            }
        )

    return {
        "status": "success",
        "scope": "global" if is_global else "project",
        "project_ids": None if is_global else sorted(scoped_projects),
        "accounts": entries,
        "total": len(entries),
    }


def _empty_usage_bucket() -> Dict[str, int]:
    return {
        "request_count": 0,
        "blocked_count": 0,
        "error_count": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }


def _add_usage_row(bucket: Dict[str, int], row: Dict[str, Any]) -> None:
    bucket["request_count"] += int(row.get("request_count") or 0)
    bucket["blocked_count"] += int(row.get("blocked_count") or 0)
    bucket["error_count"] += int(row.get("error_count") or 0)
    bucket["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
    bucket["completion_tokens"] += int(row.get("completion_tokens") or 0)
    bucket["total_tokens"] += int(row.get("total_tokens") or 0)


@audit_router.get("/usage")
async def audit_usage(
    request: Request,
    days: int = Query(default=7, ge=1, le=365),
    project_id: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """Aggregate ``gateway_usage_daily`` over the trailing ``days`` UTC window."""
    actor = _require_audit_reader(request)
    is_global = bool(actor["is_global"])
    scoped_projects: Set[str] = set(actor["scoped_projects"])

    cutoff_date = (datetime.now(timezone.utc).date() - timedelta(days=days - 1)).isoformat()
    clauses: List[str] = ["usage_date >= ?"]
    params: List[Any] = [cutoff_date]

    if project_id is not None and project_id.strip():
        clean_pid = _validate_project_id(project_id)
        if not is_global and clean_pid not in scoped_projects:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: Not authorized to read usage for project '{clean_pid}'.",
            )
        clauses.append("project_id = ?")
        params.append(clean_pid)
    elif not is_global:
        ordered = sorted(scoped_projects)
        placeholders = ",".join("?" for _ in ordered)
        clauses.append(f"project_id IN ({placeholders})")
        params.extend(ordered)

    rows = fetchall(
        f"SELECT * FROM gateway_usage_daily WHERE {' AND '.join(clauses)} "
        "ORDER BY usage_date ASC, project_id ASC, username ASC, model_alias ASC",
        tuple(params),
    )

    accounts = fetchall("SELECT username, role, role_preset FROM mcp_accounts")
    profiles = fetchall("SELECT username, primary_persona FROM account_persona_profiles")
    prof_map = {str(p["username"]): p for p in profiles if p.get("username")}
    role_map: Dict[str, str] = {}
    for acct in accounts:
        uname = str(acct.get("username") or "")
        if not uname:
            continue
        _, preset = _resolve_matrix_persona_and_preset(acct, prof_map.get(uname))
        role_map[uname] = preset

    totals = _empty_usage_bucket()
    by_project: Dict[str, Dict[str, int]] = {}
    by_user: Dict[str, Dict[str, Any]] = {}
    by_role: Dict[str, Dict[str, int]] = {}
    by_model: Dict[str, Dict[str, int]] = {}
    by_date: Dict[str, Dict[str, int]] = {}

    for row in rows:
        pid = str(row.get("project_id") or "")
        uname = str(row.get("username") or "")
        role_preset = role_map.get(uname, "unknown")
        model_alias = str(row.get("model_alias") or "")
        usage_date = str(row.get("usage_date") or "")

        _add_usage_row(totals, row)
        _add_usage_row(by_project.setdefault(pid, _empty_usage_bucket()), row)
        user_entry = by_user.setdefault(
            uname,
            {"username": uname, "role_preset": role_preset, **_empty_usage_bucket()},
        )
        _add_usage_row(user_entry, row)
        _add_usage_row(by_role.setdefault(role_preset, _empty_usage_bucket()), row)
        _add_usage_row(by_model.setdefault(model_alias, _empty_usage_bucket()), row)
        _add_usage_row(by_date.setdefault(usage_date, _empty_usage_bucket()), row)

    return {
        "status": "success",
        "scope": "global" if is_global else "project",
        "days": days,
        "since_date": cutoff_date,
        "totals": totals,
        "by_project": [
            {"project_id": k, **v}
            for k, v in sorted(
                by_project.items(), key=lambda kv: (-kv[1]["total_tokens"], kv[0])
            )
        ],
        "by_user": sorted(
            by_user.values(), key=lambda item: (-item["total_tokens"], item["username"])
        ),
        "by_role": [
            {"role_preset": k, **v}
            for k, v in sorted(
                by_role.items(), key=lambda kv: (-kv[1]["total_tokens"], kv[0])
            )
        ],
        "by_model": [
            {"model_alias": k, **v}
            for k, v in sorted(
                by_model.items(), key=lambda kv: (-kv[1]["total_tokens"], kv[0])
            )
        ],
        "by_date": [
            {"usage_date": k, **v} for k, v in sorted(by_date.items())
        ],
    }


def _safe_pct(numerator: int, denominator: int, *, clamp_100: bool = True) -> float:
    if denominator <= 0 or numerator <= 0:
        return 0.0
    value = (numerator * 100.0) / denominator
    if clamp_100:
        value = min(100.0, value)
    return round(value, 1)


@audit_router.get("/token-savings")
async def audit_token_savings(
    request: Request,
    days: int = Query(default=7, ge=1, le=90),
    project_id: Optional[str] = Query(default=None),
    username: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """Per-project and per-user token savings, cache hit, and quota cap breakdown."""
    actor = _require_audit_reader(request)
    is_global = bool(actor["is_global"])
    scoped_projects: Set[str] = set(actor["scoped_projects"])

    now_ts = int(time.time())
    cutoff_ts = now_ts - (days * 86400)
    today_utc = datetime.now(timezone.utc).date().isoformat()

    clean_pid: Optional[str] = None
    if project_id is not None and project_id.strip():
        clean_pid = _validate_project_id(project_id)
        if not is_global and clean_pid not in scoped_projects:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: Not authorized to read token savings for project '{clean_pid}'.",
            )

    clean_username: Optional[str] = None
    if username is not None and username.strip():
        candidate = username.strip()
        if len(candidate) > 128 or _CONTROL_CHAR_RE.search(candidate):
            raise HTTPException(status_code=400, detail="Invalid username filter.")
        clean_username = candidate

    empty_summary: Dict[str, Any] = {
        "window_days": days,
        "total_requests": 0,
        "distilled_requests": 0,
        "active_projects": 0,
        "active_users": 0,
        "tokens_before_total": 0,
        "tokens_after_total": 0,
        "tokens_saved_total": 0,
        "saved_pct": 0.0,
        "prompt_tokens_total": 0,
        "completion_tokens_total": 0,
        "total_tokens": 0,
        "cached_tokens_total": 0,
        "cache_hit_pct": 0.0,
        "deduped_tools_total": 0,
        "enriched_requests": 0,
    }

    if not is_global and not scoped_projects:
        return {
            "status": "success",
            "scope": "project",
            "days": days,
            "since_ts": cutoff_ts,
            "today_utc": today_utc,
            "project_id": clean_pid,
            "username": clean_username,
            "summary": empty_summary,
            "by_project": [],
            "by_user": [],
            "available_projects": [],
        }

    # Build strict RBAC project clauses (shared between audit logs and daily usage).
    audit_clauses: List[str] = [
        "endpoint = '/v1/chat/completions'",
        "created_at >= ?",
    ]
    audit_params: List[Any] = [cutoff_ts]

    usage_clauses: List[str] = ["usage_date = ?"]
    usage_params: List[Any] = [today_utc]

    if clean_pid is not None:
        if clean_pid == "unassigned":
            audit_clauses.append("COALESCE(NULLIF(project_id, ''), 'unassigned') = ?")
            audit_params.append(clean_pid)
            usage_clauses.append("COALESCE(NULLIF(project_id, ''), 'unassigned') = ?")
            usage_params.append(clean_pid)
        else:
            audit_clauses.append("project_id = ?")
            audit_params.append(clean_pid)
            usage_clauses.append("project_id = ?")
            usage_params.append(clean_pid)
    elif not is_global:
        ordered = sorted(scoped_projects)
        placeholders = ",".join("?" for _ in ordered)
        audit_clauses.append(f"project_id IN ({placeholders})")
        audit_params.extend(ordered)
        usage_clauses.append(f"project_id IN ({placeholders})")
        usage_params.extend(ordered)

    if clean_username is not None:
        like_escaped = (
            clean_username.lower()
            .replace("!", "!!")
            .replace("%", "!%")
            .replace("_", "!_")
        )
        like_pattern = f"%{like_escaped}%"
        audit_clauses.append("LOWER(COALESCE(actor_username, '')) LIKE ? ESCAPE '!'")
        audit_params.append(like_pattern)
        usage_clauses.append("LOWER(COALESCE(username, '')) LIKE ? ESCAPE '!'")
        usage_params.append(like_pattern)

    agg_rows = fetchall(
        f"""
        SELECT
            COALESCE(NULLIF(actor_username, ''), 'unknown') AS username,
            COALESCE(NULLIF(project_id, ''), 'unassigned') AS project_id,
            COUNT(*) AS requests,
            COALESCE(SUM(
                CASE
                    WHEN context_profile IS NOT NULL
                     AND context_profile != 'off'
                     AND (
                         (context_tokens_before IS NOT NULL
                          AND context_tokens_before > 0
                          AND context_tokens_before > COALESCE(context_tokens_after, prompt_tokens, context_tokens_before))
                         OR COALESCE(context_deduped_tools, 0) > 0
                     )
                    THEN 1 ELSE 0
                END
            ), 0) AS distilled_requests,
            COALESCE(SUM(
                CASE
                    WHEN context_tokens_before IS NOT NULL AND context_tokens_before > 0
                    THEN context_tokens_before
                    ELSE CASE WHEN COALESCE(prompt_tokens, 0) > 0 THEN prompt_tokens ELSE 0 END
                END
            ), 0) AS tokens_before,
            COALESCE(SUM(
                CASE
                    WHEN context_tokens_before IS NOT NULL AND context_tokens_before > 0
                    THEN COALESCE(context_tokens_after, prompt_tokens, context_tokens_before)
                    ELSE CASE WHEN COALESCE(prompt_tokens, 0) > 0 THEN prompt_tokens ELSE 0 END
                END
            ), 0) AS tokens_after,
            COALESCE(SUM(
                CASE
                    WHEN context_tokens_before IS NOT NULL
                     AND context_tokens_before > 0
                     AND context_tokens_before > COALESCE(context_tokens_after, prompt_tokens, context_tokens_before)
                    THEN context_tokens_before - COALESCE(context_tokens_after, prompt_tokens, context_tokens_before)
                    ELSE 0
                END
            ), 0) AS tokens_saved,
            COALESCE(SUM(CASE WHEN COALESCE(prompt_tokens, 0) > 0 THEN prompt_tokens ELSE 0 END), 0) AS prompt_tokens,
            COALESCE(SUM(CASE WHEN COALESCE(completion_tokens, 0) > 0 THEN completion_tokens ELSE 0 END), 0) AS completion_tokens,
            COALESCE(SUM(
                CASE
                    WHEN COALESCE(total_tokens, 0) > 0 THEN total_tokens
                    ELSE (
                        (CASE WHEN COALESCE(prompt_tokens, 0) > 0 THEN prompt_tokens ELSE 0 END)
                        + (CASE WHEN COALESCE(completion_tokens, 0) > 0 THEN completion_tokens ELSE 0 END)
                    )
                END
            ), 0) AS total_tokens,
            COALESCE(SUM(
                CASE
                    WHEN COALESCE(cached_tokens, 0) <= 0 THEN 0
                    WHEN COALESCE(prompt_tokens, 0) > 0 AND COALESCE(cached_tokens, 0) > COALESCE(prompt_tokens, 0)
                    THEN prompt_tokens
                    ELSE cached_tokens
                END
            ), 0) AS cached_tokens,
            COALESCE(SUM(CASE WHEN COALESCE(context_deduped_tools, 0) > 0 THEN context_deduped_tools ELSE 0 END), 0) AS deduped_tools,
            COALESCE(SUM(CASE WHEN COALESCE(context_enriched, 0) != 0 THEN 1 ELSE 0 END), 0) AS enriched_requests
        FROM gateway_audit_logs
        WHERE {' AND '.join(audit_clauses)}
        GROUP BY
            COALESCE(NULLIF(actor_username, ''), 'unknown'),
            COALESCE(NULLIF(project_id, ''), 'unassigned')
        """,
        tuple(audit_params),
    )

    if is_global:
        proj_rows = fetchall(
            """
            SELECT DISTINCT COALESCE(NULLIF(project_id, ''), 'unassigned') AS project_id
            FROM gateway_audit_logs
            WHERE endpoint = '/v1/chat/completions'
              AND created_at >= ?
            """,
            (cutoff_ts,),
        )
        available_projects = sorted(
            {str(r["project_id"]) for r in proj_rows if r.get("project_id")}
        )
    else:
        available_projects = sorted(scoped_projects)

    # Enrich users from mcp_accounts, persona profiles, user_llm_policies, role_definitions, and today's usage.
    accounts = fetchall(
        "SELECT username, display_name, role, role_preset, status FROM mcp_accounts"
    )
    acct_map = {str(a["username"]): a for a in accounts if a.get("username")}

    profiles = fetchall("SELECT username, primary_persona FROM account_persona_profiles")
    prof_map = {str(p["username"]): p for p in profiles if p.get("username")}

    llm_rows = fetchall(
        """
        SELECT username, llm_enabled, daily_token_limit, rpm_limit, tpm_limit, max_concurrent_requests
        FROM user_llm_policies
        """
    )
    llm_map = {str(r["username"]): r for r in llm_rows if r.get("username")}

    role_rows = fetchall(
        """
        SELECT role_id, llm_enabled, default_daily_token_limit, default_rpm_limit, default_tpm_limit, default_max_concurrent
        FROM role_definitions
        """
    )
    role_def_map = {
        str(r["role_id"]).strip().lower(): r for r in role_rows if r.get("role_id")
    }

    usage_rows = fetchall(
        f"""
        SELECT
            username,
            COALESCE(NULLIF(project_id, ''), 'unassigned') AS project_id,
            COALESCE(SUM(total_tokens), 0) AS today_tokens
        FROM gateway_usage_daily
        WHERE {' AND '.join(usage_clauses)}
        GROUP BY username, COALESCE(NULLIF(project_id, ''), 'unassigned')
        """,
        tuple(usage_params),
    )
    today_usage_map: Dict[Tuple[str, str], int] = {
        (str(r.get("username") or ""), str(r.get("project_id") or "unassigned")): max(
            0, int(r.get("today_tokens") or 0)
        )
        for r in usage_rows
    }

    total_requests = 0
    distilled_requests_total = 0
    tokens_before_total = 0
    tokens_after_total = 0
    tokens_saved_total = 0
    prompt_tokens_total = 0
    completion_tokens_total = 0
    total_tokens_sum = 0
    cached_tokens_total = 0
    deduped_tools_total = 0
    enriched_requests_total = 0

    project_buckets: Dict[str, Dict[str, Any]] = {}
    project_users: Dict[str, Set[str]] = {}
    distinct_users: Set[str] = set()
    by_user: List[Dict[str, Any]] = []

    for row in agg_rows:
        uname = str(row.get("username") or "unknown")
        pid = str(row.get("project_id") or "unassigned")
        requests_cnt = max(0, int(row.get("requests") or 0))
        distilled_cnt = max(0, int(row.get("distilled_requests") or 0))
        tok_before = max(0, int(row.get("tokens_before") or 0))
        tok_after = max(0, int(row.get("tokens_after") or 0))
        tok_saved = max(0, int(row.get("tokens_saved") or 0))
        prompt_tok = max(0, int(row.get("prompt_tokens") or 0))
        completion_tok = max(0, int(row.get("completion_tokens") or 0))
        tot_tok = max(0, int(row.get("total_tokens") or 0))
        cached_tok = max(0, int(row.get("cached_tokens") or 0))
        if prompt_tok > 0 and cached_tok > prompt_tok:
            cached_tok = prompt_tok
        deduped_cnt = max(0, int(row.get("deduped_tools") or 0))
        enriched_cnt = max(0, int(row.get("enriched_requests") or 0))

        total_requests += requests_cnt
        distilled_requests_total += distilled_cnt
        tokens_before_total += tok_before
        tokens_after_total += tok_after
        tokens_saved_total += tok_saved
        prompt_tokens_total += prompt_tok
        completion_tokens_total += completion_tok
        total_tokens_sum += tot_tok
        cached_tokens_total += cached_tok
        deduped_tools_total += deduped_cnt
        enriched_requests_total += enriched_cnt
        distinct_users.add(uname)

        p_bucket = project_buckets.setdefault(
            pid,
            {
                "project_id": pid,
                "requests": 0,
                "distilled_requests": 0,
                "tokens_before": 0,
                "tokens_after": 0,
                "tokens_saved": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cached_tokens": 0,
                "deduped_tools": 0,
            },
        )
        p_bucket["requests"] += requests_cnt
        p_bucket["distilled_requests"] += distilled_cnt
        p_bucket["tokens_before"] += tok_before
        p_bucket["tokens_after"] += tok_after
        p_bucket["tokens_saved"] += tok_saved
        p_bucket["prompt_tokens"] += prompt_tok
        p_bucket["completion_tokens"] += completion_tok
        p_bucket["cached_tokens"] += cached_tok
        p_bucket["deduped_tools"] += deduped_cnt
        project_users.setdefault(pid, set()).add(uname)

        acct = acct_map.get(uname)
        if acct:
            persona, role_preset = _resolve_matrix_persona_and_preset(
                acct, prof_map.get(uname)
            )
            display_name = acct.get("display_name")
            role = acct.get("role")
            status = (acct.get("status") or "active").strip().lower()
        else:
            persona = "unknown"
            role_preset = "unknown"
            display_name = None
            role = None
            status = "unknown"

        llm_row = llm_map.get(uname)
        role_def = role_def_map.get(role_preset)
        hard_denied = (
            persona in _HARD_DENY_LLM_PRESETS or role_preset in _HARD_DENY_LLM_PRESETS
        )

        if llm_row is not None:
            daily_token_cap = (
                int(llm_row["daily_token_limit"])
                if llm_row.get("daily_token_limit") is not None
                else None
            )
            rpm_cap = (
                int(llm_row["rpm_limit"])
                if llm_row.get("rpm_limit") is not None
                else None
            )
            tpm_cap = (
                int(llm_row["tpm_limit"])
                if llm_row.get("tpm_limit") is not None
                else None
            )
            max_concurrent = (
                int(llm_row["max_concurrent_requests"])
                if llm_row.get("max_concurrent_requests") is not None
                else None
            )
            llm_enabled = False if hard_denied else bool(llm_row.get("llm_enabled"))
        else:
            daily_token_cap = (
                int(role_def["default_daily_token_limit"])
                if role_def and role_def.get("default_daily_token_limit") is not None
                else None
            )
            rpm_cap = (
                int(role_def["default_rpm_limit"])
                if role_def and role_def.get("default_rpm_limit") is not None
                else None
            )
            tpm_cap = (
                int(role_def["default_tpm_limit"])
                if role_def and role_def.get("default_tpm_limit") is not None
                else None
            )
            max_concurrent = (
                int(role_def["default_max_concurrent"])
                if role_def and role_def.get("default_max_concurrent") is not None
                else None
            )
            if hard_denied:
                llm_enabled = False
            elif role_def is not None:
                llm_enabled = bool(role_def.get("llm_enabled"))
            else:
                llm_enabled = True

        today_tokens = today_usage_map.get((uname, pid), 0)
        if daily_token_cap is None:
            cap_used_pct: Optional[float] = None
        elif daily_token_cap <= 0:
            cap_used_pct = 100.0 if today_tokens > 0 else 0.0
        else:
            cap_used_pct = _safe_pct(today_tokens, daily_token_cap, clamp_100=False)

        by_user.append(
            {
                "username": uname,
                "display_name": display_name,
                "role_preset": role_preset,
                "role": role,
                "status": status,
                "project_id": pid,
                "requests": requests_cnt,
                "distilled_requests": distilled_cnt,
                "tokens_before": tok_before,
                "tokens_after": tok_after,
                "tokens_saved": tok_saved,
                "saved_pct": _safe_pct(tok_saved, tok_before),
                "prompt_tokens": prompt_tok,
                "completion_tokens": completion_tok,
                "total_tokens": tot_tok,
                "cached_tokens": cached_tok,
                "cache_hit_pct": _safe_pct(cached_tok, prompt_tok),
                "deduped_tools": deduped_cnt,
                "daily_token_cap": daily_token_cap,
                "today_tokens": today_tokens,
                "cap_used_pct": cap_used_pct,
                "rpm_cap": rpm_cap,
                "tpm_cap": tpm_cap,
                "max_concurrent_requests": max_concurrent,
                "llm_enabled": llm_enabled,
            }
        )

    by_project: List[Dict[str, Any]] = []
    for pid, bucket in project_buckets.items():
        p_cached = bucket["cached_tokens"]
        p_prompt = bucket["prompt_tokens"]
        if p_prompt > 0 and p_cached > p_prompt:
            p_cached = p_prompt
        by_project.append(
            {
                **bucket,
                "active_users": len(project_users.get(pid, set())),
                "saved_pct": _safe_pct(bucket["tokens_saved"], bucket["tokens_before"]),
                "cached_tokens": p_cached,
                "cache_hit_pct": _safe_pct(p_cached, p_prompt),
            }
        )

    by_project.sort(
        key=lambda item: (-item["tokens_before"], -item["requests"], item["project_id"])
    )
    by_user.sort(
        key=lambda item: (
            -item["tokens_before"],
            -item["requests"],
            item["username"],
            item["project_id"],
        )
    )

    if prompt_tokens_total > 0 and cached_tokens_total > prompt_tokens_total:
        cached_tokens_total = prompt_tokens_total

    summary: Dict[str, Any] = {
        "window_days": days,
        "total_requests": total_requests,
        "distilled_requests": distilled_requests_total,
        "active_projects": len(by_project),
        "active_users": len(distinct_users),
        "tokens_before_total": tokens_before_total,
        "tokens_after_total": tokens_after_total,
        "tokens_saved_total": tokens_saved_total,
        "saved_pct": _safe_pct(tokens_saved_total, tokens_before_total),
        "prompt_tokens_total": prompt_tokens_total,
        "completion_tokens_total": completion_tokens_total,
        "total_tokens": total_tokens_sum,
        "cached_tokens_total": cached_tokens_total,
        "cache_hit_pct": _safe_pct(cached_tokens_total, prompt_tokens_total),
        "deduped_tools_total": deduped_tools_total,
        "enriched_requests": enriched_requests_total,
    }

    return {
        "status": "success",
        "scope": "global" if is_global else "project",
        "days": days,
        "since_ts": cutoff_ts,
        "today_utc": today_utc,
        "project_id": clean_pid,
        "username": clean_username,
        "summary": summary,
        "by_project": by_project,
        "by_user": by_user,
        "available_projects": available_projects,
    }


__all__ = [
    "AuditPurgeRequest",
    "ModelPatchRequest",
    "ModelUpsertRequest",
    "ProjectPolicyRequest",
    "RoleCreateRequest",
    "RoleUpdateRequest",
    "UpstreamCreateRequest",
    "UpstreamPatchRequest",
    "UserPermissionsUpdateRequest",
    "_require_audit_reader",
    "_require_gateway_admin",
    "audit_router",
    "router",
]
