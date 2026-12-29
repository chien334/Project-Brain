# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""OpenAI-compatible local LLM gateway proxy, anti-spoofing, DLP, and audit writer.

Implements Plan §2.11, Spec §3.2, and Invariants INV-08 through INV-12.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import time
import uuid
from dataclasses import dataclass
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

import httpx

from .config import GatewaySettings, get_gateway_settings, is_setting_env_locked
from .context_compactor import (
    CompactionResult,
    compact_chat_payload,
    compaction_headers,
    estimate_tokens,
    get_compact_reserve_output,
    is_auto_compact_enabled,
    resolve_max_context_tokens,
)
from .context_distiller import (
    DistillationResult,
    _compute_saved_pct,
    distill_chat_payload,
    distillation_headers,
    is_enrichment_eligible,
)
from .db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from .dlp import (
    CustomPattern,
    compile_custom_patterns,
    estimate_prompt_tokens,
    mask_object,
    mask_text,
    redact_error_message,
    scan_blocking_secrets,
)
from .oauth_service import resolve_gateway_token
from .offboarding import active_streams
from .presets import ODC_ROLE_PRESETS, effective_model_set
from .quota import QuotaExceeded, preflight, reconcile_tpm, record_usage, utc_today
from .schema import ensure_gateway_schema
from .upstream_pool import (
    QueueFullError,
    QueueTicket,
    QueueTimeoutError,
    SpamBurstError,
    UserQueueFullError,
    live_sessions,
    registry,
)
from .validators import (
    UpstreamURLValidationError,
    revalidate_upstream_before_connect,
    safe_correlation_header,
)

logger = logging.getLogger("gateway.proxy")

STRIPPED_REQUEST_HEADERS: FrozenSet[str] = frozenset(
    {
        "x-user-id",
        "x-user-email",
        "x-team-id",
        "x-auth-user",
        "x-litellm-user-id",
        "x-litellm-team-id",
        "x-forwarded-user",
        "x-pb-user",
        "x-pb-role",
        "authorization",
        "host",
        "content-length",
        "connection",
        "x-pb-project-id",
        "x-pb-smart-context",
        "x-codevista-session",
        "x-codevista-client",
    }
)
STRIPPED_RESPONSE_HEADERS: FrozenSet[str] = frozenset(
    {"server", "x-lmstudio-*", "via", "x-powered-by"}
)

_EXTRA_STRIPPED_REQUEST_HEADERS: FrozenSet[str] = frozenset(
    {
        "cookie",
        "transfer-encoding",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "upgrade",
    }
)
_HARD_DENY_LLM_PRESETS: FrozenSet[str] = frozenset({"auditor", "client"})
_MAX_PREVIEW_CHARS = 16384
_MAX_ERROR_CHARS = 2000
_MAX_UPSTREAM_ERR_BYTES = 65536
_FAILOVER_HTTP_STATUSES: FrozenSet[int] = frozenset({502, 503, 504})
_CHAT_SCAN_FIELDS: Tuple[str, ...] = ("messages", "input", "prompt", "system", "tools")
_CHAT_ALLOWED_FIELDS: FrozenSet[str] = frozenset(
    {
        "model",
        "messages",
        "temperature",
        "top_p",
        "n",
        "stream",
        "stream_options",
        "stop",
        "max_tokens",
        "max_completion_tokens",
        "presence_penalty",
        "frequency_penalty",
        "logit_bias",
        "logprobs",
        "top_logprobs",
        "response_format",
        "seed",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "functions",
        "function_call",
        "reasoning_effort",
        "metadata",
        "user",
    }
)
_EMBEDDINGS_ALLOWED_FIELDS: FrozenSet[str] = frozenset(
    {
        "model",
        "input",
        "encoding_format",
        "dimensions",
        "user",
    }
)


class GatewayAuthError(Exception):
    """Authentication or LLM-access authorization failure at the /v1 gateway."""

    def __init__(
        self, status_code: int, code: str, message: Optional[str] = None
    ) -> None:
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message or code)
        super().__init__(self.message)


class GatewayError(Exception):
    """Structured OpenAI-compatible gateway error."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        error_type: Optional[str] = None,
        retry_after: Optional[int] = None,
        rules: Optional[Sequence[str]] = None,
    ) -> None:
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.error_type = error_type or _default_error_type(self.status_code)
        self.retry_after = int(retry_after) if retry_after is not None else None
        self.rules = list(rules) if rules else None
        super().__init__(self.message)


@dataclass
class GatewayIdentity:
    username: str
    role: str
    persona: str
    project_id: Optional[str]
    key_id: str
    key_alias: str
    key_type: str
    user_policy: Dict[str, Any]
    project_policy: Dict[str, Any]
    session_id: Optional[str] = None
    client_type: Optional[str] = None
    allowed_projects: str = "*"
    device_id: Optional[str] = None
    capabilities: Tuple[str, ...] = ()


def _default_error_type(status_code: int) -> str:
    if status_code == 401:
        return "authentication_error"
    if status_code == 403:
        return "permission_error"
    if status_code == 429:
        return "rate_limit_error"
    if status_code == 501:
        return "not_implemented_error"
    if status_code >= 500:
        return "server_error"
    return "invalid_request_error"


def _lookup_header(headers: Mapping[str, str], name: str) -> Optional[str]:
    target = name.lower()
    for key, val in headers.items():
        if isinstance(key, str) and key.lower() == target:
            return str(val) if val is not None else None
    return None


def _has_forbidden_query_auth(query: Mapping[str, str]) -> bool:
    for key in query.keys():
        if isinstance(key, str) and key.lower() in ("token", "api_key"):
            return True
    return False


def _has_pb_session_cookie(cookie_header: Optional[str]) -> bool:
    if not cookie_header:
        return False
    for part in cookie_header.split(";"):
        name = part.split("=", 1)[0].strip().lower()
        if name == "pb_session":
            return True
    return False


def _parse_bearer_header(auth_header: Optional[str]) -> Optional[str]:
    if not auth_header or not isinstance(auth_header, str):
        return None
    if "\r" in auth_header or "\n" in auth_header:
        return None
    stripped = auth_header.strip()
    parts = stripped.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    if not token:
        return None
    return token


def _is_project_allowed(project_id: Optional[str], allowed_projects_str: Optional[str]) -> bool:
    raw_allowed = (allowed_projects_str or "*").strip()
    if raw_allowed == "__none__":
        return False
    if not project_id:
        return True
    if not raw_allowed or raw_allowed == "*":
        return True
    allowed_items = {item.strip() for item in raw_allowed.split(",") if item.strip()}
    if not allowed_items:
        return False
    if "*" in allowed_items:
        return True
    candidate = project_id.strip()
    project_and_source = candidate.split(":", 1)[0].strip()
    base_project = project_and_source.split("@", 1)[0].strip()
    return (
        candidate in allowed_items
        or project_and_source in allowed_items
        or base_project in allowed_items
    )


def _resolve_role_preset(account_row: Mapping[str, Any]) -> str:
    raw_preset = str(account_row.get("role_preset") or "").strip().lower()
    if raw_preset:
        return raw_preset
    username = str(account_row.get("username") or "").strip()
    if username:
        try:
            prof = fetchone(
                "SELECT primary_persona FROM account_persona_profiles WHERE username = ?",
                (username,),
            )
            if prof and prof.get("primary_persona"):
                cand = str(prof["primary_persona"]).strip().lower()
                if cand:
                    return cand
        except Exception:
            pass
    base_role = str(account_row.get("role") or "reader").strip().lower()
    if base_role == "admin":
        return "admin"
    if base_role == "reader":
        return "client"
    return "developer"


def _resolve_identity_capabilities(
    username: str, role: str, persona: str
) -> Tuple[str, ...]:
    """Resolve effective capability strings for ACL checks (fail-closed for client/portal-only/auditor)."""
    norm_role = (role or "").strip().lower()
    norm_persona = (persona or "").strip().lower()
    if norm_persona == "client" or (
        norm_role == "reader" and norm_persona in ("", "reader")
    ):
        return ("portal:only",)
    if norm_persona == "auditor":
        preset = ODC_ROLE_PRESETS.get("auditor")
        return tuple(preset.capabilities) if preset is not None else ()
    if username:
        try:
            prof = fetchone(
                "SELECT capabilities_json FROM account_persona_profiles WHERE username = ?",
                (username,),
            )
            raw = prof.get("capabilities_json") if prof else None
            if raw:
                parsed = json.loads(str(raw))
                if isinstance(parsed, list) and parsed:
                    caps = tuple(str(c).strip() for c in parsed if str(c).strip())
                    if any(c.lower() == "portal:only" for c in caps):
                        return ("portal:only",)
                    return caps
        except Exception:
            pass
    try:
        from .role_catalog import resolve_role_spec

        spec = resolve_role_spec(norm_persona)
        caps = spec.get("capabilities")
        if isinstance(caps, (list, tuple)) and caps:
            resolved = tuple(str(c).strip() for c in caps if str(c).strip())
            if any(c.lower() == "portal:only" for c in resolved):
                return ("portal:only",)
            return resolved
    except Exception:
        pass
    preset = ODC_ROLE_PRESETS.get(norm_persona)
    if preset is not None:
        return tuple(preset.capabilities)
    if norm_role == "reader":
        return ("portal:only",)
    return ()


def _is_llm_permitted(persona: str, user_policy: Mapping[str, Any]) -> bool:
    if (persona or "").strip().lower() in _HARD_DENY_LLM_PRESETS:
        return False
    if user_policy and "llm_enabled" in user_policy and user_policy.get("llm_enabled") is not None:
        return bool(user_policy.get("llm_enabled"))
    preset = ODC_ROLE_PRESETS.get((persona or "").strip().lower())
    if preset is not None:
        return bool(preset.llm_enabled)
    return True


def _resolve_default_project_id(key_row: Mapping[str, Any]) -> Optional[str]:
    primary = key_row.get("primary_project_id")
    if primary and str(primary).strip():
        return str(primary).strip()
    raw_allowed = str(key_row.get("allowed_projects") or "").strip()
    if raw_allowed and raw_allowed not in ("*", "__none__"):
        for item in raw_allowed.split(","):
            cand = item.strip()
            if cand and cand not in ("*", "__none__"):
                return cand
    return None


def _load_user_policy(username: str) -> Dict[str, Any]:
    row = fetchone(
        "SELECT * FROM user_llm_policies WHERE username = ?",
        (username,),
    )
    return dict(row) if row is not None else {}


def _load_project_policy(project_id: Optional[str]) -> Dict[str, Any]:
    if not project_id:
        return {"allow_all_models": 1}
    row = fetchone(
        "SELECT * FROM project_policies WHERE project_id = ?",
        (project_id,),
    )
    if row is not None:
        return dict(row)
    # Match oauth_service._resolve_models_for_user(): absent row defaults to allow_all_models=1.
    return {"allow_all_models": 1}


def _tier_rank(name: Optional[str], *, default: int) -> int:
    preset = ODC_ROLE_PRESETS.get((name or "").strip().lower())
    if preset is not None:
        return int(preset.min_tier_rank)
    return default


def _is_stripped_response_header(name: str) -> bool:
    low = name.lower()
    for rule in STRIPPED_RESPONSE_HEADERS:
        if rule.endswith("*"):
            if low.startswith(rule[:-1]):
                return True
        elif low == rule:
            return True
    return False


def _filter_response_headers(headers: Mapping[str, str]) -> Dict[str, str]:
    return {
        k: v
        for k, v in headers.items()
        if isinstance(k, str) and not _is_stripped_response_header(k)
    }


def _sanitize_request_headers(
    client_headers: Optional[Mapping[str, str]] = None,
    upstream_api_key: Optional[str] = None,
    *,
    accept: Optional[str] = None,
) -> Dict[str, str]:
    """Construct clean outbound headers, stripping all spoofable client headers."""
    clean: Dict[str, str] = {}
    if client_headers:
        for key, val in client_headers.items():
            if not isinstance(key, str):
                continue
            low = key.lower()
            if (
                low in STRIPPED_REQUEST_HEADERS
                or low in _EXTRA_STRIPPED_REQUEST_HEADERS
                or low.startswith("x-litellm-")
                or low.startswith("x-pb-")
                or low.startswith("x-codevista-")
                or low.startswith("x-forwarded-")
            ):
                continue
            if low in ("content-type", "accept"):
                clean[key] = str(val)
    clean["Content-Type"] = "application/json"
    if accept:
        clean["Accept"] = accept
    if upstream_api_key:
        clean["Authorization"] = f"Bearer {upstream_api_key}"
    return clean


def _scrub_upstream_text(
    message: str,
    *,
    base_url: str = "",
    upstream_api_key: Optional[str] = None,
    upstream_model_name: str = "",
    model_alias: str = "",
) -> str:
    cleaned = str(message or "")
    if upstream_api_key:
        cleaned = cleaned.replace(str(upstream_api_key), "[REDACTED]")
    if base_url:
        cleaned = cleaned.replace(base_url, "[UPSTREAM]")
        try:
            host = httpx.URL(base_url).host
            if host:
                cleaned = cleaned.replace(host, "[UPSTREAM]")
        except Exception:
            pass
    if upstream_model_name and model_alias and upstream_model_name != model_alias:
        cleaned = cleaned.replace(upstream_model_name, model_alias)
    cleaned = redact_error_message(cleaned)
    return cleaned[:_MAX_ERROR_CHARS]


def _extract_upstream_error_message(raw_body: bytes, status_code: int) -> str:
    if not raw_body:
        return f"Upstream request failed with status {status_code}."
    try:
        parsed = json.loads(raw_body.decode("utf-8", errors="replace"))
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            if isinstance(err, str) and err:
                return err
            if parsed.get("message"):
                return str(parsed["message"])
            if parsed.get("detail"):
                return str(parsed["detail"])
    except Exception:
        pass
    return f"Upstream request failed with status {status_code}."


def authenticate_gateway_request(
    headers: Mapping[str, str], query: Mapping[str, str]
) -> GatewayIdentity:
    """Authenticate ``/v1/*`` strictly via ``Authorization: Bearer <token>``.

    Rejects any ``?token=``, ``?api_key=``, or ``pb_session`` cookie with
    ``GatewayAuthError(401, "invalid_token")``, and rejects ``auditor``,
    ``client``, or ``llm_enabled=0`` accounts with ``403``.
    """
    if _has_forbidden_query_auth(query or {}):
        raise GatewayAuthError(
            401,
            "invalid_token",
            "Query parameter authentication is not allowed; use Authorization: Bearer header.",
        )
    if _has_pb_session_cookie(_lookup_header(headers or {}, "cookie")):
        raise GatewayAuthError(
            401,
            "invalid_token",
            "Session cookie authentication is not allowed on gateway endpoints.",
        )

    raw_token = _parse_bearer_header(_lookup_header(headers or {}, "authorization"))
    if not raw_token:
        raise GatewayAuthError(
            401, "invalid_token", "Missing or invalid Authorization Bearer token."
        )

    ensure_gateway_schema()
    key_row = resolve_gateway_token(raw_token)
    if key_row is None:
        raise GatewayAuthError(
            401, "invalid_token", "Invalid, expired, or revoked gateway token."
        )

    username = str(key_row.get("username") or "").strip()
    role = str(key_row.get("role") or "reader").strip().lower()
    persona = _resolve_role_preset(key_row)
    allowed_projects = str(key_row.get("allowed_projects") or "*").strip() or "*"

    user_policy = _load_user_policy(username)
    if not _is_llm_permitted(persona, user_policy):
        raise GatewayAuthError(
            403,
            "llm_forbidden",
            "Role is not permitted to invoke LLM inference.",
        )

    req_project_raw = _lookup_header(headers or {}, "x-pb-project-id")
    req_project = req_project_raw.strip() if isinstance(req_project_raw, str) else ""
    bound_project_raw = key_row.get("project_id")
    bound_project = (
        str(bound_project_raw).strip()
        if bound_project_raw is not None and str(bound_project_raw).strip()
        else None
    )

    if allowed_projects == "__none__":
        raise GatewayAuthError(
            403, "project_mismatch", "Account has no permitted projects."
        )

    if bound_project is not None:
        if req_project and req_project != bound_project:
            raise GatewayAuthError(
                403,
                "project_mismatch",
                "X-PB-Project-Id does not match the project bound to this key.",
            )
        if not _is_project_allowed(bound_project, allowed_projects):
            raise GatewayAuthError(
                403,
                "project_mismatch",
                "Key project is no longer permitted for this account.",
            )
        effective_project_id: Optional[str] = bound_project
    elif req_project:
        if not _is_project_allowed(req_project, allowed_projects):
            raise GatewayAuthError(
                403,
                "project_mismatch",
                "Account is not permitted for the requested project.",
            )
        effective_project_id = req_project
    else:
        effective_project_id = _resolve_default_project_id(key_row)

    project_policy = _load_project_policy(effective_project_id)
    session_id = safe_correlation_header(
        _lookup_header(headers or {}, "x-codevista-session")
    )
    client_type = safe_correlation_header(
        _lookup_header(headers or {}, "x-codevista-client")
    ) or safe_correlation_header(key_row.get("client_type"))
    device_id = safe_correlation_header(key_row.get("device_id"))

    capabilities = _resolve_identity_capabilities(username, role, persona)
    return GatewayIdentity(
        username=username,
        role=role,
        persona=persona,
        project_id=effective_project_id,
        key_id=str(key_row.get("key_id") or ""),
        key_alias=str(key_row.get("key_alias") or ""),
        key_type=str(key_row.get("key_type") or "gateway_key"),
        user_policy=user_policy,
        project_policy=project_policy,
        session_id=session_id,
        client_type=client_type,
        allowed_projects=allowed_projects,
        device_id=device_id,
        capabilities=capabilities,
    )


def _allowed_model_rows(identity: GatewayIdentity) -> List[Dict[str, Any]]:
    if not _is_llm_permitted(identity.persona, identity.user_policy):
        return []
    ensure_gateway_schema()
    rows = fetchall(
        "SELECT * FROM gateway_models WHERE is_enabled = 1 ORDER BY alias_id ASC"
    )
    user_rank = _tier_rank(identity.persona, default=2)
    tier_rows: List[Dict[str, Any]] = []
    tier_aliases: List[str] = []
    for row in rows:
        alias = row.get("alias_id")
        if not alias:
            continue
        min_rank = _tier_rank(row.get("min_role_tier") or "trainee", default=0)
        if user_rank >= min_rank:
            tier_rows.append(dict(row))
            tier_aliases.append(str(alias))

    allowed_set = set(
        effective_model_set(
            identity.project_policy or {}, identity.user_policy or {}, tier_aliases
        )
    )
    return [row for row in tier_rows if str(row["alias_id"]) in allowed_set]


def list_models(identity: GatewayIdentity) -> Dict[str, Any]:
    """Return OpenAI-compatible list of enabled, permitted model aliases only."""
    now = int(time.time())
    data: List[Dict[str, Any]] = []
    for row in _allowed_model_rows(identity):
        data.append(
            {
                "id": str(row["alias_id"]),
                "object": "model",
                "created": int(row.get("created_at") or now),
                "owned_by": "projectbrain-odc",
                "name": str(row.get("display_name") or row["alias_id"]),
                "family": row.get("family"),
                "context_length": row.get("context_length"),
                "max_input_tokens": row.get("max_input_tokens"),
                "tools": bool(row.get("supports_tools", 1)),
                "vision": bool(row.get("supports_vision", 0)),
            }
        )
    return {"object": "list", "data": data}


def _assert_llm_enabled(identity: GatewayIdentity) -> None:
    if not _is_llm_permitted(identity.persona, identity.user_policy):
        raise GatewayError(
            403,
            "llm_forbidden",
            "Role is not permitted to invoke LLM inference.",
            error_type="permission_error",
        )


def _resolve_allowed_model(
    identity: GatewayIdentity,
    requested_model: Any,
    *,
    expected_type: str,
) -> Dict[str, Any]:
    if not isinstance(requested_model, str) or not requested_model.strip():
        raise GatewayError(
            400,
            "invalid_model",
            "Field 'model' is required and must be a non-empty string.",
            error_type="invalid_request_error",
        )
    alias = requested_model.strip()
    matched: Optional[Dict[str, Any]] = None
    for row in _allowed_model_rows(identity):
        if str(row["alias_id"]) == alias:
            matched = row
            break
    if matched is None:
        raise GatewayError(
            404,
            "model_not_found",
            "Model not found or not permitted",
            error_type="invalid_request_error",
        )
    model_type = str(matched.get("model_type") or "chat").strip().lower()
    if expected_type == "embedding" and model_type != "embedding":
        raise GatewayError(
            400,
            "invalid_model_type",
            f"Model '{alias}' does not support embeddings.",
            error_type="invalid_request_error",
        )
    if expected_type == "chat" and model_type == "embedding":
        raise GatewayError(
            400,
            "invalid_model_type",
            f"Model '{alias}' is an embedding model and cannot be used for chat completions.",
            error_type="invalid_request_error",
        )
    return matched


def _to_opt_int(value: Any, *, min_val: int) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        iv = int(value)
    except (TypeError, ValueError):
        return None
    if iv < min_val:
        return None
    return iv


def _resolve_user_queue_limits(
    identity: GatewayIdentity,
    upstream_row: Mapping[str, Any],
    settings: GatewaySettings,
) -> Dict[str, int]:
    """Resolve effective per-user concurrency, queue depth, and cooldown limits."""
    u_pol = identity.user_policy or {}
    p_pol = identity.project_policy or {}
    up_row = upstream_row or {}

    upstream_global_max = _to_opt_int(up_row.get("max_concurrent_requests"), min_val=1) or 2

    conc_candidates = [
        v
        for v in (
            _to_opt_int(u_pol.get("max_concurrent_requests"), min_val=1),
            _to_opt_int(p_pol.get("max_concurrent_per_user"), min_val=1),
            _to_opt_int(up_row.get("max_concurrent_per_user"), min_val=1),
            _to_opt_int(settings.default_max_concurrent_per_user, min_val=1),
        )
        if v is not None
    ]
    eff_concurrent = min(conc_candidates) if conc_candidates else 2
    eff_concurrent = max(1, min(eff_concurrent, upstream_global_max))

    queued_candidates = [
        v
        for v in (
            _to_opt_int(u_pol.get("max_queued_requests"), min_val=0),
            _to_opt_int(p_pol.get("max_queued_per_user"), min_val=0),
            _to_opt_int(up_row.get("max_queued_per_user"), min_val=0),
            _to_opt_int(settings.default_max_queued_per_user, min_val=0),
        )
        if v is not None
    ]
    eff_queued = min(queued_candidates) if queued_candidates else 5

    interval_candidates = [
        v
        for v in (
            _to_opt_int(u_pol.get("min_request_interval_ms"), min_val=0),
            _to_opt_int(p_pol.get("min_request_interval_ms"), min_val=0),
            _to_opt_int(up_row.get("min_request_interval_ms"), min_val=0),
            _to_opt_int(settings.default_min_request_interval_ms, min_val=0),
        )
        if v is not None
    ]
    eff_interval = max(interval_candidates) if interval_candidates else 0

    return {
        "max_concurrent_per_user": eff_concurrent,
        "max_queued_per_user": eff_queued,
        "min_request_interval_ms": eff_interval,
    }


def _resolve_upstream(upstream_id: str) -> Tuple[Dict[str, Any], str]:
    uid = str(upstream_id or "").strip()
    upstream_row = registry.get(uid)
    if upstream_row is None:
        registry.reload_from_db()
        upstream_row = registry.get(uid)
    if upstream_row is None or not bool(upstream_row.get("is_enabled", 1)):
        raise GatewayError(
            503,
            "upstream_unavailable",
            "Configured LLM upstream is unavailable.",
            error_type="server_error",
        )
    raw_base_url = str(upstream_row.get("base_url") or "")
    try:
        validated_base_url = revalidate_upstream_before_connect(raw_base_url)
    except UpstreamURLValidationError as exc:
        logger.warning(
            "Upstream '%s' rejected on connect revalidation: %s", uid, exc.code
        )
        raise GatewayError(
            502,
            "upstream_blocked",
            "Upstream endpoint failed internal network security validation.",
            error_type="server_error",
        ) from exc
    return upstream_row, validated_base_url


def _pick_and_resolve_failover_target(
    primary_upstream_id: str, *, model_type: str = "chat"
) -> Optional[Tuple[str, Dict[str, Any], str, Optional[str]]]:
    """Return the first healthy, SSRF-validated backup upstream candidate, or None.

    Never bypasses ``_resolve_upstream`` / ``revalidate_upstream_before_connect``.
    """
    try:
        candidates = registry.list_failover_candidates(
            primary_upstream_id, model_type=model_type
        )
    except Exception as exc:
        logger.warning(
            "Failed to enumerate failover candidates for '%s': %s",
            primary_upstream_id,
            type(exc).__name__,
        )
        return None

    for cand in candidates:
        if cand.get("in_cooldown"):
            continue
        if str(cand.get("health_status") or "unknown").lower() == "unhealthy":
            continue
        backup_id = str(cand.get("upstream_id") or "").strip()
        if not backup_id or backup_id == str(primary_upstream_id or "").strip():
            continue
        try:
            backup_row, backup_base_url = _resolve_upstream(backup_id)
        except GatewayError as exc:
            if exc.code == "upstream_blocked":
                registry.mark_upstream_unhealthy(backup_id, "upstream_blocked")
            logger.warning(
                "Skipping failover backup '%s' (primary='%s'): %s",
                backup_id,
                primary_upstream_id,
                exc.code,
            )
            continue
        raw_model = cand.get("model_name")
        backup_model = (
            str(raw_model).strip()
            if isinstance(raw_model, str) and raw_model.strip()
            else None
        )
        return backup_id, backup_row, backup_base_url, backup_model
    return None


def _resolve_effective_upstream(
    primary_upstream_id: str,
    primary_model_name: str,
    *,
    model_type: str,
) -> Tuple[str, Dict[str, Any], str, str, Optional[str]]:
    """Resolve primary upstream, or pre-select one healthy backup if unavailable/in cooldown.

    Returns ``(upstream_id, upstream_row, base_url, model_name, failover_from)``.
    Security blocks (``upstream_blocked``) fail closed and never trigger failover.
    """
    primary_id = str(primary_upstream_id or "").strip()
    primary_in_cooldown = registry.is_upstream_in_cooldown(primary_id)

    if primary_in_cooldown:
        backup = _pick_and_resolve_failover_target(primary_id, model_type=model_type)
        if backup is not None:
            b_id, b_row, b_url, b_model = backup
            logger.info(
                "Primary upstream '%s' in cooldown; pre-routing to backup '%s'",
                primary_id,
                b_id,
            )
            return b_id, b_row, b_url, b_model or primary_model_name, primary_id

    try:
        upstream_row, base_url = _resolve_upstream(primary_id)
        return primary_id, upstream_row, base_url, primary_model_name, None
    except GatewayError as exc:
        if exc.code != "upstream_unavailable":
            raise
        backup = _pick_and_resolve_failover_target(primary_id, model_type=model_type)
        if backup is None:
            raise
        b_id, b_row, b_url, b_model = backup
        logger.info(
            "Primary upstream '%s' unavailable; routing to backup '%s'",
            primary_id,
            b_id,
        )
        return b_id, b_row, b_url, b_model or primary_model_name, primary_id


def _attach_failover_header(
    response_headers: Optional[Dict[str, str]],
    failover_from: Optional[str],
    active_upstream_id: str,
) -> None:
    if failover_from and response_headers is not None:
        response_headers["X-PB-Upstream-Failover"] = (
            f"{failover_from}->{active_upstream_id}"
        )


def _compile_project_dlp(project_policy: Mapping[str, Any]) -> List[CustomPattern]:
    raw = project_policy.get("custom_dlp_patterns_json")
    if not raw:
        return []
    try:
        return compile_custom_patterns(raw)
    except ValueError as exc:
        logger.warning("Invalid custom_dlp_patterns_json in project policy: %s", exc)
        raise GatewayError(
            500,
            "dlp_config_error",
            "Project DLP policy configuration error.",
            error_type="server_error",
        ) from exc


def _revalidate_upstream_post_queue(upstream_id: str, raw_base_url: str) -> str:
    """Re-run DNS & internal IP validation immediately after acquiring a queue slot."""
    try:
        return revalidate_upstream_before_connect(raw_base_url)
    except UpstreamURLValidationError as exc:
        logger.warning(
            "Upstream '%s' rejected on post-queue connect revalidation: %s",
            upstream_id,
            exc.code,
        )
        raise GatewayError(
            502,
            "upstream_blocked",
            "Upstream endpoint failed internal network security validation.",
            error_type="server_error",
        ) from exc


def _build_outbound_payload(
    payload: Mapping[str, Any],
    *,
    endpoint: str,
    upstream_model_name: str,
    key_alias: str,
    stream: Optional[bool] = None,
) -> Dict[str, Any]:
    """Construct an OpenAI-compatible outbound payload using a strict field allowlist."""
    allowed = (
        _EMBEDDINGS_ALLOWED_FIELDS
        if endpoint == "/v1/embeddings"
        else _CHAT_ALLOWED_FIELDS
    )
    outbound: Dict[str, Any] = {k: v for k, v in payload.items() if k in allowed}
    outbound["model"] = upstream_model_name
    outbound["user"] = key_alias
    if endpoint != "/v1/embeddings" and stream is not None:
        outbound["stream"] = bool(stream)
        if stream:
            raw_stream_opts = outbound.get("stream_options")
            if raw_stream_opts is None:
                outbound["stream_options"] = {"include_usage": True}
            elif (
                isinstance(raw_stream_opts, dict)
                and "include_usage" not in raw_stream_opts
            ):
                opts_copy = dict(raw_stream_opts)
                opts_copy["include_usage"] = True
                outbound["stream_options"] = opts_copy
    return outbound


def _build_scan_payload(payload: Mapping[str, Any], *, endpoint: str) -> Dict[str, Any]:
    if endpoint == "/v1/embeddings":
        return {"input": payload.get("input")}
    return {k: payload[k] for k in _CHAT_SCAN_FIELDS if k in payload}


def _safe_write_audit(row: Dict[str, Any], *, settings: GatewaySettings) -> None:
    try:
        write_audit(row, settings=settings)
    except Exception as exc:
        logger.warning("Failed to persist gateway audit log: %s", type(exc).__name__)


def _safe_record_usage(
    usage_date: str,
    username: str,
    project_id: str,
    model_alias: str,
    *,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    status: str,
) -> None:
    try:
        record_usage(
            usage_date,
            username,
            project_id,
            model_alias,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            status=status,
        )
    except Exception as exc:
        logger.warning("Failed to record gateway usage: %s", type(exc).__name__)


def _run_dlp_preflight(
    identity: GatewayIdentity,
    payload: Mapping[str, Any],
    *,
    endpoint: str,
    trace_id: str,
    client_ip: Optional[str],
    model_alias: str,
    upstream_id: str,
    settings: GatewaySettings,
    started: float,
    scan_payload: Optional[Mapping[str, Any]] = None,
) -> Tuple[List[CustomPattern], List[str]]:
    custom_patterns = _compile_project_dlp(identity.project_policy or {})
    scan_target = (
        dict(scan_payload)
        if scan_payload is not None
        else _build_scan_payload(payload, endpoint=endpoint)
    )
    _, detected_rules = mask_object(scan_target, custom=custom_patterns)
    blocking_rules = scan_blocking_secrets(
        scan_target,
        custom=custom_patterns,
        block_db_passwords=bool(identity.project_policy.get("block_db_passwords")),
        block_jwt_tokens=bool(identity.project_policy.get("block_jwt_tokens")),
    )
    block_enabled = bool(settings.block_secrets) or bool(
        identity.project_policy.get("block_secrets", 0)
    )
    if block_enabled and blocking_rules:
        msg = (
            "Request blocked by ODC gateway DLP secret policy "
            f"(detected: {', '.join(blocking_rules)})."
        )
        all_rules = sorted(set(detected_rules) | set(blocking_rules))
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        _safe_record_usage(
            utc_today(),
            identity.username,
            identity.project_id or "",
            model_alias,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            status="blocked",
        )
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": model_alias,
                "upstream_id": upstream_id,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "latency_ms": latency_ms,
                "queue_wait_ms": 0,
                "status": "blocked",
                "http_status": 400,
                "dlp_findings_count": len(all_rules),
                "dlp_rules": all_rules,
                "input_json": scan_target,
                "output_json": None,
                "error_message": msg,
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        raise GatewayError(
            400,
            "secret_blocked",
            msg,
            error_type="invalid_request_error",
            rules=blocking_rules,
        )
    return custom_patterns, detected_rules


def _preflight_quota(
    identity: GatewayIdentity,
    *,
    estimated_tokens: int,
    endpoint: str,
    trace_id: str,
    client_ip: Optional[str],
    model_alias: str,
    upstream_id: str,
    settings: GatewaySettings,
    started: float,
    dlp_rules: Sequence[str],
    custom_patterns: Sequence[CustomPattern],
) -> None:
    project_key = identity.project_id or ""
    try:
        preflight(
            identity.username,
            project_key,
            identity.user_policy or {},
            identity.project_policy or {},
            estimated_tokens,
        )
    except QuotaExceeded as exc:
        msg = f"Quota exceeded ({exc.code}). Retry after {exc.retry_after}s."
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        _safe_record_usage(
            utc_today(),
            identity.username,
            project_key,
            model_alias,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            status="rate_limited",
        )
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": model_alias,
                "upstream_id": upstream_id,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "latency_ms": latency_ms,
                "queue_wait_ms": 0,
                "status": "rate_limited",
                "http_status": 429,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": list(dlp_rules),
                "input_json": None,
                "output_json": None,
                "error_message": msg,
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        raise GatewayError(
            429,
            exc.code,
            msg,
            error_type="rate_limit_error",
            retry_after=exc.retry_after,
        ) from exc


def _extract_usage_counts(
    usage_obj: Any, fallback_prompt: int, fallback_completion: int
) -> Tuple[int, int, int]:
    if isinstance(usage_obj, dict):
        raw_p = usage_obj.get("prompt_tokens")
        raw_c = usage_obj.get("completion_tokens")
        raw_t = usage_obj.get("total_tokens")
        try:
            p = max(0, int(raw_p)) if raw_p is not None else max(0, fallback_prompt)
            c = max(0, int(raw_c)) if raw_c is not None else max(0, fallback_completion)
            t = max(0, int(raw_t)) if raw_t is not None else (p + c)
            return p, c, t
        except (TypeError, ValueError):
            pass
    p = max(0, int(fallback_prompt))
    c = max(0, int(fallback_completion))
    return p, c, p + c


def _extract_cached_tokens(payload_obj: Any, usage_obj: Any = None) -> int:
    """Extract cached prompt token count across OpenAI and local LM Server formats.

    Checks in priority order:
    1. ``usage.prompt_tokens_details.cached_tokens`` (OpenAI / LM Studio / vLLM / MLX)
    2. ``usage.cached_tokens`` (llama.cpp / OpenAI-compat)
    3. ``usage.prompt_cache_hit_tokens`` (DeepSeek / SGLang)
    4. ``timings.cache_n`` (llama.cpp / LM Studio native timings)

    Clamped to ``0 <= cached_tokens <= prompt_tokens`` when ``prompt_tokens > 0``.
    """
    payload = payload_obj if isinstance(payload_obj, Mapping) else {}
    usage = usage_obj if isinstance(usage_obj, Mapping) else payload.get("usage")
    usage_map = usage if isinstance(usage, Mapping) else {}
    details = usage_map.get("prompt_tokens_details")
    details_map = details if isinstance(details, Mapping) else {}
    timings = payload.get("timings")
    timings_map = timings if isinstance(timings, Mapping) else {}

    candidates = (
        details_map.get("cached_tokens"),
        usage_map.get("cached_tokens"),
        usage_map.get("prompt_cache_hit_tokens"),
        timings_map.get("cache_n"),
    )
    cached = 0
    for raw in candidates:
        parsed = _to_opt_int(raw, min_val=0)
        if parsed is not None and parsed > 0:
            cached = parsed
            break

    prompt_tokens = _to_opt_int(usage_map.get("prompt_tokens"), min_val=0)
    if prompt_tokens is not None and prompt_tokens > 0 and cached > prompt_tokens:
        cached = prompt_tokens
    return cached


def _cache_hit_pct(cached_tokens: int, prompt_tokens: int) -> float:
    """Return KV / prompt cache hit percentage rounded to 1 decimal place."""
    if prompt_tokens <= 0 or cached_tokens <= 0:
        return 0.0
    return round(min(100.0, (cached_tokens / prompt_tokens) * 100.0), 1)


def _extract_delta_text_len(obj: Mapping[str, Any]) -> Tuple[int, str]:
    choices = obj.get("choices")
    if not isinstance(choices, list):
        return 0, ""
    pieces: List[str] = []
    for ch in choices:
        if not isinstance(ch, dict):
            continue
        delta = ch.get("delta")
        if isinstance(delta, dict):
            content = delta.get("content")
            if isinstance(content, str):
                pieces.append(content)
            reasoning = delta.get("reasoning_content")
            if isinstance(reasoning, str):
                pieces.append(reasoning)
            tool_calls = delta.get("tool_calls")
            if tool_calls:
                pieces.append(json.dumps(tool_calls, default=str))
        msg = ch.get("message")
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, str):
                pieces.append(content)
            reasoning = msg.get("reasoning_content")
            if isinstance(reasoning, str):
                pieces.append(reasoning)
    joined = "".join(pieces)
    return len(joined), joined


def _map_upstream_http_error(
    status_code: int,
    raw_body: bytes,
    *,
    base_url: str,
    upstream_api_key: Optional[str],
    upstream_model_name: str,
    model_alias: str,
) -> GatewayError:
    raw_msg = _extract_upstream_error_message(raw_body, status_code)
    safe_msg = _scrub_upstream_text(
        raw_msg,
        base_url=base_url,
        upstream_api_key=upstream_api_key,
        upstream_model_name=upstream_model_name,
        model_alias=model_alias,
    )
    if status_code == 429:
        return GatewayError(
            429,
            "upstream_rate_limited",
            safe_msg,
            error_type="rate_limit_error",
            retry_after=5,
        )
    if status_code in (400, 422):
        return GatewayError(
            400,
            "upstream_bad_request",
            safe_msg,
            error_type="invalid_request_error",
        )
    return GatewayError(
        502,
        "upstream_error",
        safe_msg or "Upstream inference error.",
        error_type="server_error",
    )


def _format_audit_preview(
    value: Any,
    *,
    max_chars: int,
    custom_patterns: Sequence[CustomPattern],
) -> Tuple[Optional[str], List[str]]:
    if value is None or max_chars <= 0:
        return None, []
    if isinstance(value, str):
        parsed: Any = None
        is_json = False
        try:
            parsed = json.loads(value)
            is_json = True
        except ValueError:
            is_json = False
        if is_json:
            masked_obj, rules = mask_object(parsed, custom=custom_patterns)
            serialized = json.dumps(masked_obj, ensure_ascii=False, separators=(",", ":"), default=str)
        else:
            serialized, rules = mask_text(value, custom=custom_patterns)
    else:
        masked_obj, rules = mask_object(value, custom=custom_patterns)
        serialized = json.dumps(masked_obj, ensure_ascii=False, separators=(",", ":"), default=str)
    return serialized[:max_chars], list(rules)


def _parse_rules_input(row: Mapping[str, Any]) -> Set[str]:
    rules: Set[str] = set()
    raw_list = row.get("dlp_rules")
    if isinstance(raw_list, (list, tuple, set, frozenset)):
        rules.update(str(r) for r in raw_list if r)
    raw_json = row.get("dlp_rules_json")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                rules.update(str(r) for r in parsed if r)
        except ValueError:
            pass
    elif isinstance(raw_json, (list, tuple, set, frozenset)):
        rules.update(str(r) for r in raw_json if r)
    return rules


def write_audit(row: Dict[str, Any], *, settings: GatewaySettings) -> None:
    """Persist a privacy-first ``gateway_audit_logs`` record.

    Enforces ``input_json = NULL`` and ``output_json = NULL`` whenever
    ``settings.audit_mode != "masked_preview"``. In ``masked_preview`` mode,
    payloads are masked via DLP BEFORE truncating to ``audit_preview_chars``.
    """
    ensure_gateway_schema()
    audit_id = str(row.get("id") or f"gwa_{uuid.uuid4().hex}")
    trace_id = str(row.get("trace_id") or f"tr_{uuid.uuid4().hex[:24]}")
    custom_patterns = row.get("custom_dlp_patterns") or ()
    rules_set = _parse_rules_input(row)

    input_json: Optional[str] = None
    output_json: Optional[str] = None
    if settings.audit_mode == "masked_preview":
        max_chars = max(0, min(_MAX_PREVIEW_CHARS, int(settings.audit_preview_chars)))
        input_json, in_rules = _format_audit_preview(
            row.get("input_json"), max_chars=max_chars, custom_patterns=custom_patterns
        )
        output_json, out_rules = _format_audit_preview(
            row.get("output_json"), max_chars=max_chars, custom_patterns=custom_patterns
        )
        rules_set.update(in_rules)
        rules_set.update(out_rules)

    raw_error = row.get("error_message")
    error_message: Optional[str] = None
    if raw_error is not None and str(raw_error) != "":
        error_message = redact_error_message(str(raw_error))[:_MAX_ERROR_CHARS]

    sorted_rules = sorted(rules_set)
    findings_count = max(
        0,
        int(row.get("dlp_findings_count") or 0),
        len(sorted_rules),
    )
    created_at = (
        int(row["created_at"])
        if row.get("created_at") is not None
        else int(time.time())
    )
    http_status = (
        int(row["http_status"]) if row.get("http_status") is not None else None
    )
    context_profile = (
        str(row["context_profile"]) if row.get("context_profile") is not None else None
    )
    context_tokens_before = (
        max(0, int(row["context_tokens_before"]))
        if row.get("context_tokens_before") is not None
        else None
    )
    context_tokens_after = (
        max(0, int(row["context_tokens_after"]))
        if row.get("context_tokens_after") is not None
        else None
    )
    context_deduped_tools = max(0, int(row.get("context_deduped_tools") or 0))
    context_enriched = 1 if row.get("context_enriched") else 0
    prompt_tokens = max(0, int(row.get("prompt_tokens") or 0))
    cached_tokens = max(0, int(row.get("cached_tokens") or 0))
    if prompt_tokens > 0 and cached_tokens > prompt_tokens:
        cached_tokens = prompt_tokens

    with atomic_txn():
        execute_rowcount(
            """
            INSERT INTO gateway_audit_logs (
                id, trace_id, actor_username, role_preset, project_id,
                key_alias, session_id, client_type, client_ip, endpoint,
                model_alias, upstream_id, prompt_tokens, completion_tokens,
                total_tokens, latency_ms, queue_wait_ms, status, http_status,
                dlp_findings_count, dlp_rules_json, input_json, output_json,
                error_message, context_profile, context_tokens_before,
                context_tokens_after, context_deduped_tools, context_enriched,
                cached_tokens, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                trace_id,
                row.get("actor_username"),
                row.get("role_preset"),
                row.get("project_id"),
                row.get("key_alias"),
                row.get("session_id"),
                row.get("client_type"),
                row.get("client_ip"),
                str(row.get("endpoint") or "/v1/chat/completions"),
                row.get("model_alias"),
                row.get("upstream_id"),
                prompt_tokens,
                max(0, int(row.get("completion_tokens") or 0)),
                max(0, int(row.get("total_tokens") or 0)),
                max(0, int(row.get("latency_ms") or 0)),
                max(0, int(row.get("queue_wait_ms") or 0)),
                str(row.get("status") or "ok"),
                http_status,
                findings_count,
                json.dumps(sorted_rules),
                input_json,
                output_json,
                error_message,
                context_profile,
                context_tokens_before,
                context_tokens_after,
                context_deduped_tools,
                context_enriched,
                cached_tokens,
                created_at,
            ),
        )


def purge_audit_logs(retention_days: int, now: Optional[int] = None) -> int:
    """Delete ``gateway_audit_logs`` rows older than ``retention_days``."""
    ensure_gateway_schema()
    days = max(1, min(3650, int(retention_days)))
    ts = int(time.time()) if now is None else int(now)
    cutoff = ts - (days * 86400)
    with atomic_txn():
        return execute_rowcount(
            "DELETE FROM gateway_audit_logs WHERE created_at < ?",
            (cutoff,),
        )


async def retention_purge_loop(interval_seconds: int = 21600) -> None:
    """Periodic background task purging expired ``gateway_audit_logs`` rows."""
    interval = max(60, int(interval_seconds))
    while True:
        try:
            await asyncio.sleep(interval)
            settings = get_gateway_settings()
            deleted = await asyncio.to_thread(
                purge_audit_logs, settings.audit_retention_days
            )
            if deleted:
                logger.info("Purged %d expired gateway_audit_logs rows.", deleted)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Gateway audit retention purge failed: %s", exc)


async def handle_embeddings(
    identity: GatewayIdentity,
    payload: Dict[str, Any],
    client_ip: Optional[str] = None,
    response_headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Handle ``POST /v1/embeddings`` with alias validation, DLP, quota, and queue."""
    if not isinstance(payload, dict):
        raise GatewayError(400, "invalid_request", "Request body must be a JSON object.")
    _assert_llm_enabled(identity)
    settings = get_gateway_settings()
    started = time.monotonic()
    trace_id = f"tr_{uuid.uuid4().hex[:24]}"
    endpoint = "/v1/embeddings"
    project_key = identity.project_id or ""
    tpm_key = (identity.username, project_key)

    model_row = _resolve_allowed_model(
        identity, payload.get("model"), expected_type="embedding"
    )
    alias_id = str(model_row["alias_id"])
    primary_upstream_id = str(model_row["upstream_id"])
    primary_model_name = str(model_row["upstream_model_name"])
    (
        upstream_id,
        upstream_row,
        base_url,
        upstream_model_name,
        failover_from,
    ) = _resolve_effective_upstream(
        primary_upstream_id,
        primary_model_name,
        model_type="embedding",
    )
    upstream_api_key = upstream_row.get("api_key")
    req_timeout = max(5.0, float(upstream_row.get("request_timeout_seconds") or 180))

    outbound = _build_outbound_payload(
        payload,
        endpoint=endpoint,
        upstream_model_name=upstream_model_name,
        key_alias=identity.key_alias,
    )
    custom_patterns, dlp_rules = _run_dlp_preflight(
        identity,
        payload,
        endpoint=endpoint,
        trace_id=trace_id,
        client_ip=client_ip,
        model_alias=alias_id,
        upstream_id=upstream_id,
        settings=settings,
        started=started,
        scan_payload=outbound,
    )

    est_tokens = estimate_prompt_tokens(outbound.get("input"))
    _preflight_quota(
        identity,
        estimated_tokens=est_tokens,
        endpoint=endpoint,
        trace_id=trace_id,
        client_ip=client_ip,
        model_alias=alias_id,
        upstream_id=upstream_id,
        settings=settings,
        started=started,
        dlp_rules=dlp_rules,
        custom_patterns=custom_patterns,
    )

    queue = registry.queue_for(upstream_id, upstream_row)
    user_limits = _resolve_user_queue_limits(identity, upstream_row, settings)
    cancel_event = asyncio.Event()
    ticket: Optional[QueueTicket] = None
    stream_id: Optional[str] = None
    reconciled = False
    session_status = "ok"
    usage_date = utc_today()
    cur_task = asyncio.current_task()
    if cur_task is not None:
        stream_id = active_streams.register(identity.username, cur_task)
    live_sessions.register_queued(
        trace_id,
        username=identity.username,
        role=identity.persona,
        project_id=identity.project_id,
        client_type=identity.client_type,
        device_id=identity.device_id,
        key_alias=identity.key_alias,
        model_alias=alias_id,
        upstream_id=upstream_id,
        stream=False,
        client_ip=client_ip,
        cancel_event=cancel_event,
        task=cur_task,
        limits=user_limits,
    )

    try:
        while True:
            try:
                ticket = await queue.acquire(
                    identity.username,
                    cancel_event=cancel_event,
                    max_concurrent_per_user=user_limits["max_concurrent_per_user"],
                    max_queued_per_user=user_limits["max_queued_per_user"],
                    min_request_interval_ms=user_limits["min_request_interval_ms"],
                )
                live_sessions.mark_running(trace_id, task=cur_task)
            except (UserQueueFullError, SpamBurstError) as exc:
                session_status = "rate_limited"
                live_sessions.record_spam_rejection(
                    identity.username, identity.project_id, exc.code
                )
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_full",
                )
                _safe_write_audit(
                    {
                        "trace_id": trace_id,
                        "actor_username": identity.username,
                        "role_preset": identity.persona,
                        "project_id": identity.project_id,
                        "key_alias": identity.key_alias,
                        "session_id": identity.session_id,
                        "client_type": identity.client_type,
                        "client_ip": client_ip,
                        "endpoint": endpoint,
                        "model_alias": alias_id,
                        "upstream_id": upstream_id,
                        "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "queue_wait_ms": 0,
                        "status": "rate_limited",
                        "http_status": 429,
                        "dlp_findings_count": len(dlp_rules),
                        "dlp_rules": dlp_rules,
                        "error_message": str(exc),
                        "custom_dlp_patterns": custom_patterns,
                    },
                    settings=settings,
                )
                raise GatewayError(
                    429,
                    exc.code,
                    str(exc),
                    error_type="rate_limit_error",
                    retry_after=exc.retry_after,
                ) from exc
            except QueueFullError as exc:
                session_status = "rate_limited"
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_full",
                )
                _safe_write_audit(
                    {
                        "trace_id": trace_id,
                        "actor_username": identity.username,
                        "role_preset": identity.persona,
                        "project_id": identity.project_id,
                        "key_alias": identity.key_alias,
                        "session_id": identity.session_id,
                        "client_type": identity.client_type,
                        "client_ip": client_ip,
                        "endpoint": endpoint,
                        "model_alias": alias_id,
                        "upstream_id": upstream_id,
                        "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "queue_wait_ms": 0,
                        "status": "rate_limited",
                        "http_status": 429,
                        "dlp_findings_count": len(dlp_rules),
                        "dlp_rules": dlp_rules,
                        "error_message": "Upstream concurrency queue is full.",
                        "custom_dlp_patterns": custom_patterns,
                    },
                    settings=settings,
                )
                raise GatewayError(
                    429,
                    "queue_full",
                    "Upstream concurrency queue is full. Please retry shortly.",
                    error_type="rate_limit_error",
                    retry_after=5,
                ) from exc
            except QueueTimeoutError as exc:
                session_status = "error"
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_timeout",
                )
                _safe_write_audit(
                    {
                        "trace_id": trace_id,
                        "actor_username": identity.username,
                        "role_preset": identity.persona,
                        "project_id": identity.project_id,
                        "key_alias": identity.key_alias,
                        "session_id": identity.session_id,
                        "client_type": identity.client_type,
                        "client_ip": client_ip,
                        "endpoint": endpoint,
                        "model_alias": alias_id,
                        "upstream_id": upstream_id,
                        "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "queue_wait_ms": 0,
                        "status": "error",
                        "http_status": 504,
                        "dlp_findings_count": len(dlp_rules),
                        "dlp_rules": dlp_rules,
                        "error_message": "Timed out waiting in upstream concurrency queue.",
                        "custom_dlp_patterns": custom_patterns,
                    },
                    settings=settings,
                )
                raise GatewayError(
                    504,
                    "queue_timeout",
                    "Timed out waiting for an available inference slot.",
                    error_type="server_error",
                ) from exc

            base_url = _revalidate_upstream_post_queue(
                upstream_id, str(upstream_row.get("base_url") or "")
            )
            target_url = f"{base_url.rstrip('/')}/embeddings"
            out_headers = _sanitize_request_headers(upstream_api_key=upstream_api_key)
            attempt_outbound = dict(outbound)
            attempt_outbound["model"] = upstream_model_name

            try:
                async with httpx.AsyncClient(
                    follow_redirects=False, trust_env=False, timeout=req_timeout
                ) as client:
                    response = await client.post(
                        target_url, json=attempt_outbound, headers=out_headers
                    )
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                is_timeout = isinstance(exc, httpx.TimeoutException)
                safe_msg = (
                    "Upstream request timed out."
                    if is_timeout
                    else _scrub_upstream_text(
                        str(exc),
                        base_url=base_url,
                        upstream_api_key=upstream_api_key,
                        upstream_model_name=upstream_model_name,
                        model_alias=alias_id,
                    )
                )
                registry.mark_upstream_unhealthy(upstream_id, safe_msg)
                if failover_from is None:
                    backup = _pick_and_resolve_failover_target(
                        upstream_id, model_type="embedding"
                    )
                    if backup is not None:
                        old_id = upstream_id
                        if ticket is not None:
                            queue.release(ticket)
                            ticket = None
                        b_id, b_row, b_url, b_model = backup
                        failover_from = old_id
                        upstream_id = b_id
                        upstream_row = b_row
                        base_url = b_url
                        upstream_model_name = b_model or primary_model_name
                        upstream_api_key = b_row.get("api_key")
                        req_timeout = max(
                            5.0, float(b_row.get("request_timeout_seconds") or 180)
                        )
                        queue = registry.queue_for(upstream_id, upstream_row)
                        user_limits = _resolve_user_queue_limits(
                            identity, upstream_row, settings
                        )
                        logger.info(
                            "Embeddings failover %s -> %s after %s",
                            old_id,
                            b_id,
                            type(exc).__name__,
                        )
                        continue
                raise

            _ = _filter_response_headers(response.headers)

            if response.status_code < 200 or response.status_code >= 300:
                err = _map_upstream_http_error(
                    response.status_code,
                    response.content[:_MAX_UPSTREAM_ERR_BYTES],
                    base_url=base_url,
                    upstream_api_key=upstream_api_key,
                    upstream_model_name=upstream_model_name,
                    model_alias=alias_id,
                )
                if response.status_code in _FAILOVER_HTTP_STATUSES:
                    registry.mark_upstream_unhealthy(upstream_id, err.message)
                    if failover_from is None:
                        backup = _pick_and_resolve_failover_target(
                            upstream_id, model_type="embedding"
                        )
                        if backup is not None:
                            old_id = upstream_id
                            if ticket is not None:
                                queue.release(ticket)
                                ticket = None
                            b_id, b_row, b_url, b_model = backup
                            failover_from = old_id
                            upstream_id = b_id
                            upstream_row = b_row
                            base_url = b_url
                            upstream_model_name = b_model or primary_model_name
                            upstream_api_key = b_row.get("api_key")
                            req_timeout = max(
                                5.0, float(b_row.get("request_timeout_seconds") or 180)
                            )
                            queue = registry.queue_for(upstream_id, upstream_row)
                            user_limits = _resolve_user_queue_limits(
                                identity, upstream_row, settings
                            )
                            logger.info(
                                "Embeddings failover %s -> %s after HTTP %d",
                                old_id,
                                b_id,
                                response.status_code,
                            )
                            continue
                session_status = "error"
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="error",
                )
                _safe_write_audit(
                    {
                        "trace_id": trace_id,
                        "actor_username": identity.username,
                        "role_preset": identity.persona,
                        "project_id": identity.project_id,
                        "key_alias": identity.key_alias,
                        "session_id": identity.session_id,
                        "client_type": identity.client_type,
                        "client_ip": client_ip,
                        "endpoint": endpoint,
                        "model_alias": alias_id,
                        "upstream_id": upstream_id,
                        "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "queue_wait_ms": ticket.waited_ms,
                        "status": "error",
                        "http_status": err.status_code,
                        "dlp_findings_count": len(dlp_rules),
                        "dlp_rules": dlp_rules,
                        "error_message": err.message,
                        "custom_dlp_patterns": custom_patterns,
                    },
                    settings=settings,
                )
                raise err

            break

        try:
            resp_data = response.json()
        except ValueError as exc:
            session_status = "error"
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
            raise GatewayError(
                502, "upstream_error", "Upstream returned invalid JSON."
            ) from exc

        if not isinstance(resp_data, dict):
            session_status = "error"
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
            raise GatewayError(
                502, "upstream_error", "Upstream returned unexpected response shape."
            )

        registry.mark_upstream_healthy(upstream_id)
        _attach_failover_header(response_headers, failover_from, upstream_id)

        resp_data["model"] = alias_id
        p_tok, c_tok, t_tok = _extract_usage_counts(
            resp_data.get("usage"), est_tokens, 0
        )
        reconcile_tpm(tpm_key, est_tokens, t_tok)
        reconciled = True
        _safe_record_usage(
            usage_date,
            identity.username,
            project_key,
            alias_id,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=t_tok,
            status="ok",
        )
        raw_items = resp_data.get("data")
        vec_count = len(raw_items) if isinstance(raw_items, list) else 0
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": alias_id,
                "upstream_id": upstream_id,
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": t_tok,
                "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                "queue_wait_ms": ticket.waited_ms,
                "status": "ok",
                "http_status": 200,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": dlp_rules,
                # Never persist raw float embedding vectors in audit logs (spec §3.2).
                "input_json": None,
                "output_json": {"model": alias_id, "vector_count": vec_count},
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        return resp_data
    except asyncio.CancelledError:
        session_status = "cancelled"
        if not reconciled:
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": alias_id,
                "upstream_id": upstream_id,
                "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                "queue_wait_ms": ticket.waited_ms if ticket else 0,
                "status": "cancelled",
                "http_status": 499,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": dlp_rules,
                "error_message": "Request cancelled.",
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        raise
    except httpx.TimeoutException as exc:
        session_status = "error"
        if not reconciled:
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
        _safe_record_usage(
            usage_date,
            identity.username,
            project_key,
            alias_id,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            status="upstream_timeout",
        )
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": alias_id,
                "upstream_id": upstream_id,
                "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                "queue_wait_ms": ticket.waited_ms if ticket else 0,
                "status": "error",
                "http_status": 504,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": dlp_rules,
                "error_message": "Upstream request timed out.",
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        raise GatewayError(504, "upstream_timeout", "Upstream request timed out.") from exc
    except httpx.RequestError as exc:
        session_status = "error"
        safe_msg = _scrub_upstream_text(
            str(exc),
            base_url=base_url,
            upstream_api_key=upstream_api_key,
            upstream_model_name=upstream_model_name,
            model_alias=alias_id,
        )
        if not reconciled:
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
        _safe_record_usage(
            usage_date,
            identity.username,
            project_key,
            alias_id,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            status="upstream_error",
        )
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": alias_id,
                "upstream_id": upstream_id,
                "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                "queue_wait_ms": ticket.waited_ms if ticket else 0,
                "status": "error",
                "http_status": 502,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": dlp_rules,
                "error_message": safe_msg,
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        raise GatewayError(502, "upstream_error", "Upstream inference request failed.") from exc
    finally:
        if not reconciled:
            reconcile_tpm(tpm_key, est_tokens, 0)
        if ticket is not None:
            queue.release(ticket)
        live_sessions.finish(trace_id, status=session_status)
        if stream_id is not None:
            active_streams.unregister(stream_id)


def _effective_identity_capabilities(identity: GatewayIdentity) -> Tuple[str, ...]:
    if identity.capabilities:
        return tuple(identity.capabilities)
    return _resolve_identity_capabilities(
        identity.username, identity.role, identity.persona
    )


def _extract_symbol_search_terms(query: str, max_terms: int = 6) -> List[str]:
    terms: List[str] = []
    seen: Set[str] = set()
    cur: List[str] = []
    for ch in str(query or ""):
        if ch.isalnum() or ch in ("_", "."):
            cur.append(ch)
        elif cur:
            tok = "".join(cur).strip(".").lower()
            cur = []
            if len(tok) >= 3 and tok not in seen:
                seen.add(tok)
                terms.append(tok)
                if len(terms) >= max_terms:
                    return terms
    if cur:
        tok = "".join(cur).strip(".").lower()
        if len(tok) >= 3 and tok not in seen:
            terms.append(tok)
    return terms[:max_terms]


def _is_code_symbol_node(hit: Mapping[str, Any]) -> bool:
    """Return True strictly for non-document code symbol nodes (SEC-03)."""
    meta = hit.get("metadata") if isinstance(hit.get("metadata"), Mapping) else {}
    file_type = str(hit.get("file_type") or meta.get("file_type") or "").strip().lower()
    source_type = str(hit.get("source_type") or meta.get("source_type") or "").strip().lower()
    kind = str(hit.get("kind") or meta.get("kind") or "").strip().lower()
    if file_type in ("document", "doc", "markdown", "md", "prd", "spec", "note", "memory"):
        return False
    if source_type in ("document", "doc", "docs", "markdown", "md", "memory", "wiki", "upload"):
        return False
    if kind in ("document", "doc", "doc_section", "section", "heading"):
        return False
    if hit.get("doc_key") or meta.get("doc_key") or meta.get("doc_scope"):
        return False
    if str(hit.get("source_id") or "").strip().lower() == "__shared__":
        return False
    node_id = str(hit.get("id") or "").strip().lower()
    if node_id.startswith(("doc_", "doc:", "mem_", "memory:")):
        return False
    src_file = str(hit.get("source_file") or "").strip().lower().replace("\\", "/")
    if src_file.startswith(("doc:", "docs:", "__doc__/", "memory:", "wiki:")):
        return False
    if src_file.endswith((".md", ".markdown", ".mdx")):
        return False
    return True


def _build_kb_enrichment_fn(
    identity: GatewayIdentity,
    custom_patterns: Sequence[CustomPattern],
    capabilities: Tuple[str, ...],
) -> Callable[[str, int], Tuple[str, int]]:
    """Build ACL-enforced, DLP-masked Project-Brain KB + CodeGraph snippet adapter."""

    cap_set = {
        str(c or "").strip().lower()
        for c in (capabilities or ())
        if str(c or "").strip()
    }
    norm_role = str(identity.role or "").strip().lower()
    approved_only = (
        norm_role != "admin"
        and "doc:read_approved" in cap_set
        and "doc:read" not in cap_set
        and "doc:write" not in cap_set
    )

    def _enrich(query: str, max_tokens: int) -> Tuple[str, int]:
        eligible, _ = is_enrichment_eligible(
            project_id=identity.project_id,
            role=identity.role,
            persona=identity.persona,
            capabilities=capabilities,
            authenticated=True,
        )
        if not eligible or not identity.project_id or max_tokens <= 0:
            return "", 0

        from ..graphify_engine.doc_scope_engine import discover_relevant_documents

        lines: List[str] = []
        used_tokens = 0
        proj_id = str(identity.project_id)

        try:
            doc_res = discover_relevant_documents(
                proj_id,
                query,
                username=identity.username,
                role=identity.role,
                persona=identity.persona,
                approved_only=approved_only,
                top_k=5,
            )
            candidates = doc_res.get("candidates") if isinstance(doc_res, Mapping) else None
            if isinstance(candidates, list):
                for cand in candidates:
                    if not isinstance(cand, Mapping):
                        continue
                    doc_key = str(cand.get("doc_key") or "").strip()
                    title = str(cand.get("title") or doc_key).strip()
                    snippet = str(cand.get("matched_snippet") or "").strip()
                    if not doc_key and not snippet:
                        continue
                    entry = (
                        f"- [{doc_key}] {title}: {snippet}"
                        if snippet
                        else f"- [{doc_key}] {title}"
                    )
                    entry_tok = estimate_tokens(entry)
                    if lines and used_tokens + entry_tok > max_tokens:
                        break
                    lines.append(entry)
                    used_tokens += entry_tok
        except Exception as exc:
            logger.debug("Smart context doc discovery failed (fail-open): %s", exc)

        remaining = max_tokens - used_tokens
        if remaining >= 60:
            terms = _extract_symbol_search_terms(query)
            if terms:
                try:
                    from ..graphify_engine.store import get_graph_store

                    gstore = get_graph_store(project_id=proj_id)
                    hits = gstore.search_nodes(proj_id, terms, limit=15)
                    injected_symbols = 0
                    for hit in hits or ():
                        if not isinstance(hit, Mapping):
                            continue
                        if not _is_code_symbol_node(hit):
                            continue
                        label = str(hit.get("label") or "").strip()
                        kind = str(hit.get("kind") or "symbol").strip()
                        src_file = str(hit.get("source_file") or "").strip()
                        if not label:
                            continue
                        entry = (
                            f"- [symbol:{kind}] {label} ({src_file})"
                            if src_file
                            else f"- [symbol:{kind}] {label}"
                        )
                        entry_tok = estimate_tokens(entry)
                        if lines and used_tokens + entry_tok > max_tokens:
                            break
                        lines.append(entry)
                        used_tokens += entry_tok
                        injected_symbols += 1
                        if injected_symbols >= 5:
                            break
                except Exception as exc:
                    logger.debug(
                        "Smart context CodeGraph lookup skipped (fail-open): %s", exc
                    )

        if not lines:
            return "", 0
        raw_block = "\n".join(lines)
        masked_block, _ = mask_text(raw_block, custom=custom_patterns)
        masked_block = masked_block.strip()
        if not masked_block:
            return "", 0
        return masked_block, estimate_tokens(masked_block)

    return _enrich


def _distillation_audit_fields(
    result: Optional[DistillationResult],
) -> Dict[str, Any]:
    if result is None:
        return {}
    return {
        "context_profile": result.profile,
        "context_tokens_before": max(0, int(result.before_tokens)),
        "context_tokens_after": max(0, int(result.after_tokens)),
        "context_deduped_tools": max(0, int(result.deduped_tools)),
        "context_enriched": 1 if result.enriched else 0,
    }


def _apply_context_distillation(
    outbound: Dict[str, Any],
    *,
    identity: GatewayIdentity,
    settings: GatewaySettings,
    custom_patterns: Sequence[CustomPattern],
    smart_context_header: Optional[str],
    alias_id: str,
    upstream_id: str,
    trace_id: str,
    response_headers: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], DistillationResult]:
    """Run Smart Context Distillation strictly post-DLP and pre-compaction."""
    capabilities = _effective_identity_capabilities(identity)
    env_auto_enrich_pinned_false = (
        is_setting_env_locked("smart_context_auto_enrich")
        and not bool(settings.smart_context_auto_enrich)
    )
    enrich_fn = _build_kb_enrichment_fn(identity, custom_patterns, capabilities)
    distilled_outbound, result = distill_chat_payload(
        outbound,
        profile=settings.smart_context_profile,
        target_input_tokens=settings.smart_context_target_tokens,
        auto_enrich_kb=bool(settings.smart_context_auto_enrich),
        enrich_max_tokens=settings.smart_context_enrich_max_tokens,
        enrich_fn=enrich_fn,
        request_header=smart_context_header,
        env_auto_enrich_pinned_false=env_auto_enrich_pinned_false,
        project_id=identity.project_id,
        username=identity.username,
        role=identity.role,
        persona=identity.persona,
        capabilities=capabilities,
        authenticated=True,
        custom_dlp_patterns=custom_patterns,
    )
    if response_headers is not None:
        response_headers.update(distillation_headers(result))
    if result.distilled or result.enriched:
        logger.info(
            "Context distilled trace_id=%s model=%s upstream=%s profile=%s "
            "before_tokens=%d after_tokens=%d saved_pct=%.1f deduped_tools=%d "
            "pruned_messages=%d enriched=%s enriched_tokens=%d",
            trace_id,
            alias_id,
            upstream_id,
            result.profile,
            result.before_tokens,
            result.after_tokens,
            result.saved_pct,
            result.deduped_tools,
            result.pruned_messages,
            result.enriched,
            result.enriched_tokens,
        )
    return distilled_outbound, result


def _apply_context_compaction(
    outbound: Dict[str, Any],
    *,
    model_row: Mapping[str, Any],
    upstream_base_url: str,
    settings: GatewaySettings,
    alias_id: str,
    upstream_id: str,
    trace_id: str,
    response_headers: Optional[Dict[str, str]] = None,
    prior_distill_result: Optional[DistillationResult] = None,
) -> Tuple[Dict[str, Any], Optional[CompactionResult]]:
    """Compact an outbound chat payload post-DLP to fit local context limits."""
    if not is_auto_compact_enabled():
        return outbound, None
    max_ctx = resolve_max_context_tokens(
        model_row.get("context_length"),
        upstream_base_url=upstream_base_url,
        local_only=bool(settings.local_only),
    )
    reserve_out = get_compact_reserve_output()
    compacted_outbound, result = compact_chat_payload(
        outbound,
        max_context_tokens=max_ctx,
        reserve_output_tokens=reserve_out,
    )
    if result.compacted:
        hdrs = compaction_headers(result)
        if response_headers is not None and hdrs:
            if (
                prior_distill_result is not None
                and "X-PB-Context-Tokens-Before" in response_headers
            ):
                orig_before = max(0, int(prior_distill_result.before_tokens))
                final_after = max(0, int(result.after_tokens))
                saved_pct = _compute_saved_pct(orig_before, final_after)
                hdrs["X-PB-Context-Tokens-Before"] = str(orig_before)
                hdrs["X-PB-Context-Tokens-After"] = str(final_after)
                hdrs["X-PB-Context-Saved-Pct"] = f"{saved_pct:.1f}"
            response_headers.update(hdrs)
        logger.info(
            "Context compacted trace_id=%s model=%s upstream=%s stage=%d "
            "before_tokens=%d after_tokens=%d trimmed_tools=%d folded_turns=%d "
            "clamped_max_tokens=%s max_ctx=%d",
            trace_id,
            alias_id,
            upstream_id,
            result.stage,
            result.before_tokens,
            result.after_tokens,
            result.trimmed_tools,
            result.folded_turns,
            result.clamped_max_tokens,
            max_ctx,
        )
    return compacted_outbound, result


async def _handle_chat_json_impl(
    identity: GatewayIdentity,
    payload: Dict[str, Any],
    *,
    client_ip: Optional[str] = None,
    timeout_override: Optional[float] = None,
    response_headers: Optional[Dict[str, str]] = None,
    smart_context_header: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise GatewayError(400, "invalid_request", "Request body must be a JSON object.")
    _assert_llm_enabled(identity)
    settings = get_gateway_settings()
    started = time.monotonic()
    trace_id = f"tr_{uuid.uuid4().hex[:24]}"
    endpoint = "/v1/chat/completions"
    project_key = identity.project_id or ""
    tpm_key = (identity.username, project_key)

    model_row = _resolve_allowed_model(
        identity, payload.get("model"), expected_type="chat"
    )
    alias_id = str(model_row["alias_id"])
    primary_upstream_id = str(model_row["upstream_id"])
    primary_model_name = str(model_row["upstream_model_name"])
    (
        upstream_id,
        upstream_row,
        base_url,
        upstream_model_name,
        failover_from,
    ) = _resolve_effective_upstream(
        primary_upstream_id,
        primary_model_name,
        model_type="chat",
    )
    upstream_api_key = upstream_row.get("api_key")
    req_timeout = (
        max(1.0, float(timeout_override))
        if timeout_override is not None
        else max(5.0, float(upstream_row.get("request_timeout_seconds") or 180))
    )

    outbound = _build_outbound_payload(
        payload,
        endpoint=endpoint,
        upstream_model_name=upstream_model_name,
        key_alias=identity.key_alias,
        stream=False,
    )
    custom_patterns, dlp_rules = _run_dlp_preflight(
        identity,
        payload,
        endpoint=endpoint,
        trace_id=trace_id,
        client_ip=client_ip,
        model_alias=alias_id,
        upstream_id=upstream_id,
        settings=settings,
        started=started,
        scan_payload=outbound,
    )

    outbound, distill_result = _apply_context_distillation(
        outbound,
        identity=identity,
        settings=settings,
        custom_patterns=custom_patterns,
        smart_context_header=smart_context_header,
        alias_id=alias_id,
        upstream_id=upstream_id,
        trace_id=trace_id,
        response_headers=response_headers,
    )
    distill_audit = _distillation_audit_fields(distill_result)

    outbound, compact_result = _apply_context_compaction(
        outbound,
        model_row=model_row,
        upstream_base_url=base_url,
        settings=settings,
        alias_id=alias_id,
        upstream_id=upstream_id,
        trace_id=trace_id,
        response_headers=response_headers,
        prior_distill_result=distill_result,
    )
    if compact_result is not None and compact_result.compacted and distill_audit:
        distill_audit["context_tokens_after"] = max(0, int(compact_result.after_tokens))

    scan_input = _build_scan_payload(outbound, endpoint=endpoint)
    est_tokens = estimate_prompt_tokens(outbound)
    _preflight_quota(
        identity,
        estimated_tokens=est_tokens,
        endpoint=endpoint,
        trace_id=trace_id,
        client_ip=client_ip,
        model_alias=alias_id,
        upstream_id=upstream_id,
        settings=settings,
        started=started,
        dlp_rules=dlp_rules,
        custom_patterns=custom_patterns,
    )

    queue = registry.queue_for(upstream_id, upstream_row)
    user_limits = _resolve_user_queue_limits(identity, upstream_row, settings)
    cancel_event = asyncio.Event()
    ticket: Optional[QueueTicket] = None
    stream_id: Optional[str] = None
    reconciled = False
    session_status = "ok"
    usage_date = utc_today()
    cur_task = asyncio.current_task()
    if cur_task is not None:
        stream_id = active_streams.register(identity.username, cur_task)
    live_sessions.register_queued(
        trace_id,
        username=identity.username,
        role=identity.persona,
        project_id=identity.project_id,
        client_type=identity.client_type,
        device_id=identity.device_id,
        key_alias=identity.key_alias,
        model_alias=alias_id,
        upstream_id=upstream_id,
        stream=False,
        client_ip=client_ip,
        cancel_event=cancel_event,
        task=cur_task,
        limits=user_limits,
    )

    try:
        while True:
            try:
                ticket = await queue.acquire(
                    identity.username,
                    cancel_event=cancel_event,
                    max_concurrent_per_user=user_limits["max_concurrent_per_user"],
                    max_queued_per_user=user_limits["max_queued_per_user"],
                    min_request_interval_ms=user_limits["min_request_interval_ms"],
                )
                live_sessions.mark_running(trace_id, task=cur_task)
            except (UserQueueFullError, SpamBurstError) as exc:
                session_status = "rate_limited"
                live_sessions.record_spam_rejection(
                    identity.username, identity.project_id, exc.code
                )
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_full",
                )
                _safe_write_audit(
                    {
                        "trace_id": trace_id,
                        "actor_username": identity.username,
                        "role_preset": identity.persona,
                        "project_id": identity.project_id,
                        "key_alias": identity.key_alias,
                        "session_id": identity.session_id,
                        "client_type": identity.client_type,
                        "client_ip": client_ip,
                        "endpoint": endpoint,
                        "model_alias": alias_id,
                        "upstream_id": upstream_id,
                        "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "queue_wait_ms": 0,
                        "status": "rate_limited",
                        "http_status": 429,
                        "dlp_findings_count": len(dlp_rules),
                        "dlp_rules": dlp_rules,
                        "error_message": str(exc),
                        "custom_dlp_patterns": custom_patterns,
                    },
                    settings=settings,
                )
                raise GatewayError(
                    429,
                    exc.code,
                    str(exc),
                    error_type="rate_limit_error",
                    retry_after=exc.retry_after,
                ) from exc
            except QueueFullError as exc:
                session_status = "rate_limited"
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_full",
                )
                _safe_write_audit(
                    {
                        "trace_id": trace_id,
                        "actor_username": identity.username,
                        "role_preset": identity.persona,
                        "project_id": identity.project_id,
                        "key_alias": identity.key_alias,
                        "session_id": identity.session_id,
                        "client_type": identity.client_type,
                        "client_ip": client_ip,
                        "endpoint": endpoint,
                        "model_alias": alias_id,
                        "upstream_id": upstream_id,
                        "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "queue_wait_ms": 0,
                        "status": "rate_limited",
                        "http_status": 429,
                        "dlp_findings_count": len(dlp_rules),
                        "dlp_rules": dlp_rules,
                        "error_message": "Upstream concurrency queue is full.",
                        "custom_dlp_patterns": custom_patterns,
                    },
                    settings=settings,
                )
                raise GatewayError(
                    429,
                    "queue_full",
                    "Upstream concurrency queue is full. Please retry shortly.",
                    error_type="rate_limit_error",
                    retry_after=5,
                ) from exc
            except QueueTimeoutError as exc:
                session_status = "error"
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_timeout",
                )
                _safe_write_audit(
                    {
                        "trace_id": trace_id,
                        "actor_username": identity.username,
                        "role_preset": identity.persona,
                        "project_id": identity.project_id,
                        "key_alias": identity.key_alias,
                        "session_id": identity.session_id,
                        "client_type": identity.client_type,
                        "client_ip": client_ip,
                        "endpoint": endpoint,
                        "model_alias": alias_id,
                        "upstream_id": upstream_id,
                        "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "queue_wait_ms": 0,
                        "status": "error",
                        "http_status": 504,
                        "dlp_findings_count": len(dlp_rules),
                        "dlp_rules": dlp_rules,
                        "error_message": "Timed out waiting in upstream concurrency queue.",
                        "custom_dlp_patterns": custom_patterns,
                    },
                    settings=settings,
                )
                raise GatewayError(
                    504,
                    "queue_timeout",
                    "Timed out waiting for an available inference slot.",
                    error_type="server_error",
                ) from exc

            base_url = _revalidate_upstream_post_queue(
                upstream_id, str(upstream_row.get("base_url") or "")
            )
            target_url = f"{base_url.rstrip('/')}/chat/completions"
            out_headers = _sanitize_request_headers(upstream_api_key=upstream_api_key)
            attempt_outbound = dict(outbound)
            attempt_outbound["model"] = upstream_model_name

            try:
                async with httpx.AsyncClient(
                    follow_redirects=False, trust_env=False, timeout=req_timeout
                ) as client:
                    response = await client.post(
                        target_url, json=attempt_outbound, headers=out_headers
                    )
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                is_timeout = isinstance(exc, httpx.TimeoutException)
                safe_msg = (
                    "Upstream request timed out."
                    if is_timeout
                    else _scrub_upstream_text(
                        str(exc),
                        base_url=base_url,
                        upstream_api_key=upstream_api_key,
                        upstream_model_name=upstream_model_name,
                        model_alias=alias_id,
                    )
                )
                registry.mark_upstream_unhealthy(upstream_id, safe_msg)
                if failover_from is None:
                    backup = _pick_and_resolve_failover_target(
                        upstream_id, model_type="chat"
                    )
                    if backup is not None:
                        old_id = upstream_id
                        if ticket is not None:
                            queue.release(ticket)
                            ticket = None
                        b_id, b_row, b_url, b_model = backup
                        failover_from = old_id
                        upstream_id = b_id
                        upstream_row = b_row
                        base_url = b_url
                        upstream_model_name = b_model or primary_model_name
                        upstream_api_key = b_row.get("api_key")
                        req_timeout = (
                            max(1.0, float(timeout_override))
                            if timeout_override is not None
                            else max(
                                5.0,
                                float(b_row.get("request_timeout_seconds") or 180),
                            )
                        )
                        queue = registry.queue_for(upstream_id, upstream_row)
                        user_limits = _resolve_user_queue_limits(
                            identity, upstream_row, settings
                        )
                        logger.info(
                            "Chat JSON failover %s -> %s after %s",
                            old_id,
                            b_id,
                            type(exc).__name__,
                        )
                        continue
                raise

            _ = _filter_response_headers(response.headers)

            if response.status_code < 200 or response.status_code >= 300:
                err = _map_upstream_http_error(
                    response.status_code,
                    response.content[:_MAX_UPSTREAM_ERR_BYTES],
                    base_url=base_url,
                    upstream_api_key=upstream_api_key,
                    upstream_model_name=upstream_model_name,
                    model_alias=alias_id,
                )
                if response.status_code in _FAILOVER_HTTP_STATUSES:
                    registry.mark_upstream_unhealthy(upstream_id, err.message)
                    if failover_from is None:
                        backup = _pick_and_resolve_failover_target(
                            upstream_id, model_type="chat"
                        )
                        if backup is not None:
                            old_id = upstream_id
                            if ticket is not None:
                                queue.release(ticket)
                                ticket = None
                            b_id, b_row, b_url, b_model = backup
                            failover_from = old_id
                            upstream_id = b_id
                            upstream_row = b_row
                            base_url = b_url
                            upstream_model_name = b_model or primary_model_name
                            upstream_api_key = b_row.get("api_key")
                            req_timeout = (
                                max(1.0, float(timeout_override))
                                if timeout_override is not None
                                else max(
                                    5.0,
                                    float(b_row.get("request_timeout_seconds") or 180),
                                )
                            )
                            queue = registry.queue_for(upstream_id, upstream_row)
                            user_limits = _resolve_user_queue_limits(
                                identity, upstream_row, settings
                            )
                            logger.info(
                                "Chat JSON failover %s -> %s after HTTP %d",
                                old_id,
                                b_id,
                                response.status_code,
                            )
                            continue
                session_status = "error"
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="error",
                )
                _safe_write_audit(
                    {
                        "trace_id": trace_id,
                        "actor_username": identity.username,
                        "role_preset": identity.persona,
                        "project_id": identity.project_id,
                        "key_alias": identity.key_alias,
                        "session_id": identity.session_id,
                        "client_type": identity.client_type,
                        "client_ip": client_ip,
                        "endpoint": endpoint,
                        "model_alias": alias_id,
                        "upstream_id": upstream_id,
                        "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "queue_wait_ms": ticket.waited_ms,
                        "status": "error",
                        "http_status": err.status_code,
                        "dlp_findings_count": len(dlp_rules),
                        "dlp_rules": dlp_rules,
                        "error_message": err.message,
                        "custom_dlp_patterns": custom_patterns,
                    },
                    settings=settings,
                )
                raise err

            break

        try:
            resp_data = response.json()
        except ValueError as exc:
            session_status = "error"
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
            raise GatewayError(
                502, "upstream_error", "Upstream returned invalid JSON."
            ) from exc

        if not isinstance(resp_data, dict):
            session_status = "error"
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
            raise GatewayError(
                502, "upstream_error", "Upstream returned unexpected response shape."
            )

        registry.mark_upstream_healthy(upstream_id)
        _attach_failover_header(response_headers, failover_from, upstream_id)

        resp_data["model"] = alias_id
        out_chars, _ = _extract_delta_text_len(resp_data)
        fallback_comp = math.ceil(out_chars / 4) if out_chars > 0 else 0
        p_tok, c_tok, t_tok = _extract_usage_counts(
            resp_data.get("usage"), est_tokens, fallback_comp
        )
        cached_tok = _extract_cached_tokens(resp_data, resp_data.get("usage"))
        if p_tok > 0 and cached_tok > p_tok:
            cached_tok = p_tok
        if response_headers is not None and (p_tok > 0 or cached_tok > 0):
            response_headers["X-PB-Context-Cached-Tokens"] = str(cached_tok)
            response_headers["X-PB-Context-Cache-Hit-Pct"] = (
                f"{_cache_hit_pct(cached_tok, p_tok):.1f}"
            )
        reconcile_tpm(tpm_key, est_tokens, t_tok)
        reconciled = True
        _safe_record_usage(
            usage_date,
            identity.username,
            project_key,
            alias_id,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=t_tok,
            status="ok",
        )
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": alias_id,
                "upstream_id": upstream_id,
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": t_tok,
                "cached_tokens": cached_tok,
                "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                "queue_wait_ms": ticket.waited_ms,
                "status": "ok",
                "http_status": 200,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": dlp_rules,
                "input_json": scan_input,
                "output_json": resp_data,
                "custom_dlp_patterns": custom_patterns,
                **distill_audit,
            },
            settings=settings,
        )
        return resp_data
    except asyncio.CancelledError:
        session_status = "cancelled"
        if not reconciled:
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": alias_id,
                "upstream_id": upstream_id,
                "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                "queue_wait_ms": ticket.waited_ms if ticket else 0,
                "status": "cancelled",
                "http_status": 499,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": dlp_rules,
                "error_message": "Request cancelled.",
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        raise
    except httpx.TimeoutException as exc:
        session_status = "error"
        if not reconciled:
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
        _safe_record_usage(
            usage_date,
            identity.username,
            project_key,
            alias_id,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            status="upstream_timeout",
        )
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": alias_id,
                "upstream_id": upstream_id,
                "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                "queue_wait_ms": ticket.waited_ms if ticket else 0,
                "status": "error",
                "http_status": 504,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": dlp_rules,
                "error_message": "Upstream request timed out.",
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        raise GatewayError(504, "upstream_timeout", "Upstream request timed out.") from exc
    except httpx.RequestError as exc:
        session_status = "error"
        safe_msg = _scrub_upstream_text(
            str(exc),
            base_url=base_url,
            upstream_api_key=upstream_api_key,
            upstream_model_name=upstream_model_name,
            model_alias=alias_id,
        )
        if not reconciled:
            reconcile_tpm(tpm_key, est_tokens, 0)
            reconciled = True
        _safe_record_usage(
            usage_date,
            identity.username,
            project_key,
            alias_id,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            status="upstream_error",
        )
        _safe_write_audit(
            {
                "trace_id": trace_id,
                "actor_username": identity.username,
                "role_preset": identity.persona,
                "project_id": identity.project_id,
                "key_alias": identity.key_alias,
                "session_id": identity.session_id,
                "client_type": identity.client_type,
                "client_ip": client_ip,
                "endpoint": endpoint,
                "model_alias": alias_id,
                "upstream_id": upstream_id,
                "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                "queue_wait_ms": ticket.waited_ms if ticket else 0,
                "status": "error",
                "http_status": 502,
                "dlp_findings_count": len(dlp_rules),
                "dlp_rules": dlp_rules,
                "error_message": safe_msg,
                "custom_dlp_patterns": custom_patterns,
            },
            settings=settings,
        )
        raise GatewayError(502, "upstream_error", "Upstream inference request failed.") from exc
    finally:
        if not reconciled:
            reconcile_tpm(tpm_key, est_tokens, 0)
        if ticket is not None:
            queue.release(ticket)
        live_sessions.finish(trace_id, status=session_status)
        if stream_id is not None:
            active_streams.unregister(stream_id)


async def handle_chat_completions_json(
    identity: GatewayIdentity,
    payload: Dict[str, Any],
    client_ip: Optional[str] = None,
    response_headers: Optional[Dict[str, str]] = None,
    smart_context_header: Optional[str] = None,
) -> Dict[str, Any]:
    """Handle non-streaming ``POST /v1/chat/completions`` JSON responses."""
    return await _handle_chat_json_impl(
        identity,
        payload,
        client_ip=client_ip,
        response_headers=response_headers,
        smart_context_header=smart_context_header,
    )


async def _watch_disconnect(
    receive: Callable[[], Awaitable[Dict[str, Any]]],
    cancel_event: asyncio.Event,
) -> None:
    try:
        while not cancel_event.is_set():
            msg = await receive()
            if isinstance(msg, dict) and msg.get("type") == "http.disconnect":
                cancel_event.set()
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        cancel_event.set()


async def _next_line_or_cancel(
    lines_iter: AsyncIterator[str],
    cancel_event: asyncio.Event,
) -> Tuple[bool, Optional[str]]:
    if cancel_event.is_set():
        return True, None

    async def _pull() -> Optional[str]:
        try:
            return await lines_iter.__anext__()
        except StopAsyncIteration:
            return None

    pull_task = asyncio.create_task(_pull())
    cancel_task = asyncio.create_task(cancel_event.wait())
    try:
        done, pending = await asyncio.wait(
            {pull_task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if cancel_task in done and cancel_event.is_set():
            if pull_task in done:
                with contextlib.suppress(Exception):
                    pull_task.result()
            return True, None
        return False, pull_task.result()
    except asyncio.CancelledError:
        for task in (pull_task, cancel_task):
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        raise


async def stream_chat_completions(
    identity: GatewayIdentity,
    payload: Dict[str, Any],
    receive: Callable[[], Awaitable[Dict[str, Any]]],
    client_ip: Optional[str] = None,
    response_headers: Optional[Dict[str, str]] = None,
    smart_context_header: Optional[str] = None,
) -> AsyncIterator[bytes]:
    """Stream SSE chunks from upstream with model alias rewriting & cancellation.

    All auth/model/DLP/quota/queue checks and upstream handshake run BEFORE the
    first byte is yielded, allowing the ASGI middleware to return accurate HTTP
    error envelopes prior to committing a ``200 text/event-stream`` response.
    """
    if not isinstance(payload, dict):
        raise GatewayError(400, "invalid_request", "Request body must be a JSON object.")
    _assert_llm_enabled(identity)
    settings = get_gateway_settings()
    started = time.monotonic()
    trace_id = f"tr_{uuid.uuid4().hex[:24]}"
    endpoint = "/v1/chat/completions"
    project_key = identity.project_id or ""
    tpm_key = (identity.username, project_key)

    model_row = _resolve_allowed_model(
        identity, payload.get("model"), expected_type="chat"
    )
    alias_id = str(model_row["alias_id"])
    primary_upstream_id = str(model_row["upstream_id"])
    primary_model_name = str(model_row["upstream_model_name"])
    (
        upstream_id,
        upstream_row,
        base_url,
        upstream_model_name,
        failover_from,
    ) = _resolve_effective_upstream(
        primary_upstream_id,
        primary_model_name,
        model_type="chat",
    )
    upstream_api_key = upstream_row.get("api_key")
    req_timeout = max(5.0, float(upstream_row.get("request_timeout_seconds") or 180))

    outbound = _build_outbound_payload(
        payload,
        endpoint=endpoint,
        upstream_model_name=upstream_model_name,
        key_alias=identity.key_alias,
        stream=True,
    )
    custom_patterns, dlp_rules = _run_dlp_preflight(
        identity,
        payload,
        endpoint=endpoint,
        trace_id=trace_id,
        client_ip=client_ip,
        model_alias=alias_id,
        upstream_id=upstream_id,
        settings=settings,
        started=started,
        scan_payload=outbound,
    )

    outbound, distill_result = _apply_context_distillation(
        outbound,
        identity=identity,
        settings=settings,
        custom_patterns=custom_patterns,
        smart_context_header=smart_context_header,
        alias_id=alias_id,
        upstream_id=upstream_id,
        trace_id=trace_id,
        response_headers=response_headers,
    )
    distill_audit = _distillation_audit_fields(distill_result)

    outbound, compact_result = _apply_context_compaction(
        outbound,
        model_row=model_row,
        upstream_base_url=base_url,
        settings=settings,
        alias_id=alias_id,
        upstream_id=upstream_id,
        trace_id=trace_id,
        response_headers=response_headers,
        prior_distill_result=distill_result,
    )
    if compact_result is not None and compact_result.compacted and distill_audit:
        distill_audit["context_tokens_after"] = max(0, int(compact_result.after_tokens))

    scan_input = _build_scan_payload(outbound, endpoint=endpoint)
    est_tokens = estimate_prompt_tokens(outbound)
    _preflight_quota(
        identity,
        estimated_tokens=est_tokens,
        endpoint=endpoint,
        trace_id=trace_id,
        client_ip=client_ip,
        model_alias=alias_id,
        upstream_id=upstream_id,
        settings=settings,
        started=started,
        dlp_rules=dlp_rules,
        custom_patterns=custom_patterns,
    )

    queue = registry.queue_for(upstream_id, upstream_row)
    user_limits = _resolve_user_queue_limits(identity, upstream_row, settings)
    cancel_event = asyncio.Event()
    disconnect_task: Optional[asyncio.Task[None]] = asyncio.create_task(
        _watch_disconnect(receive, cancel_event)
    )
    ticket: Optional[QueueTicket] = None
    stream_id: Optional[str] = None
    client: Optional[httpx.AsyncClient] = None
    stream_cm: Any = None
    response: Optional[httpx.Response] = None

    cur_task = asyncio.current_task()
    if cur_task is not None:
        stream_id = active_streams.register(identity.username, cur_task)
    live_sessions.register_queued(
        trace_id,
        username=identity.username,
        role=identity.persona,
        project_id=identity.project_id,
        client_type=identity.client_type,
        device_id=identity.device_id,
        key_alias=identity.key_alias,
        model_alias=alias_id,
        upstream_id=upstream_id,
        stream=True,
        client_ip=client_ip,
        cancel_event=cancel_event,
        task=cur_task,
        limits=user_limits,
    )

    usage_date = utc_today()
    reconciled = False
    usage_recorded = False
    audit_written = False
    yielded_any = False
    marked_healthy = False
    saw_done = False
    final_status = "ok"
    final_http = 200
    final_error: Optional[str] = None
    stream_chars = 0
    captured_usage: Optional[Dict[str, Any]] = None
    captured_timings: Optional[Dict[str, Any]] = None
    preview_limit = (
        max(0, min(_MAX_PREVIEW_CHARS, int(settings.audit_preview_chars)))
        if settings.audit_mode == "masked_preview"
        else 0
    )
    preview_parts: List[str] = []
    preview_len = 0

    def _record_stream_healthy() -> None:
        nonlocal marked_healthy
        if not marked_healthy:
            marked_healthy = True
            registry.mark_upstream_healthy(upstream_id)
            _attach_failover_header(response_headers, failover_from, upstream_id)

    try:
        while True:
            try:
                ticket = await queue.acquire(
                    identity.username,
                    cancel_event=cancel_event,
                    max_concurrent_per_user=user_limits["max_concurrent_per_user"],
                    max_queued_per_user=user_limits["max_queued_per_user"],
                    min_request_interval_ms=user_limits["min_request_interval_ms"],
                )
                live_sessions.mark_running(trace_id, task=cur_task)
            except (UserQueueFullError, SpamBurstError) as exc:
                final_status, final_http, final_error = (
                    "rate_limited",
                    429,
                    str(exc),
                )
                live_sessions.record_spam_rejection(
                    identity.username, identity.project_id, exc.code
                )
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_full",
                )
                usage_recorded = True
                raise GatewayError(
                    429,
                    exc.code,
                    str(exc),
                    error_type="rate_limit_error",
                    retry_after=exc.retry_after,
                ) from exc
            except QueueFullError as exc:
                final_status, final_http, final_error = (
                    "rate_limited",
                    429,
                    "Upstream concurrency queue is full.",
                )
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_full",
                )
                usage_recorded = True
                raise GatewayError(
                    429,
                    "queue_full",
                    "Upstream concurrency queue is full. Please retry shortly.",
                    error_type="rate_limit_error",
                    retry_after=5,
                ) from exc
            except QueueTimeoutError as exc:
                final_status, final_http, final_error = (
                    "error",
                    504,
                    "Timed out waiting in upstream concurrency queue.",
                )
                reconcile_tpm(tpm_key, est_tokens, 0)
                reconciled = True
                _safe_record_usage(
                    usage_date,
                    identity.username,
                    project_key,
                    alias_id,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    status="queue_timeout",
                )
                usage_recorded = True
                raise GatewayError(
                    504,
                    "queue_timeout",
                    "Timed out waiting for an available inference slot.",
                    error_type="server_error",
                ) from exc

            try:
                base_url = _revalidate_upstream_post_queue(
                    upstream_id, str(upstream_row.get("base_url") or "")
                )
            except GatewayError as exc:
                final_status, final_http, final_error = (
                    "error",
                    exc.status_code,
                    exc.message,
                )
                raise

            target_url = f"{base_url.rstrip('/')}/chat/completions"
            out_headers = _sanitize_request_headers(
                upstream_api_key=upstream_api_key, accept="text/event-stream"
            )
            attempt_outbound = dict(outbound)
            attempt_outbound["model"] = upstream_model_name

            try:
                client = httpx.AsyncClient(
                    follow_redirects=False, trust_env=False, timeout=req_timeout
                )
                stream_cm = client.stream(
                    "POST", target_url, json=attempt_outbound, headers=out_headers
                )
                response = await stream_cm.__aenter__()
                _ = _filter_response_headers(response.headers)

                if response.status_code < 200 or response.status_code >= 300:
                    raw_err = await response.aread()
                    err = _map_upstream_http_error(
                        response.status_code,
                        raw_err[:_MAX_UPSTREAM_ERR_BYTES],
                        base_url=base_url,
                        upstream_api_key=upstream_api_key,
                        upstream_model_name=upstream_model_name,
                        model_alias=alias_id,
                    )
                    if response.status_code in _FAILOVER_HTTP_STATUSES:
                        registry.mark_upstream_unhealthy(upstream_id, err.message)
                        if not yielded_any and failover_from is None:
                            backup = _pick_and_resolve_failover_target(
                                upstream_id, model_type="chat"
                            )
                            if backup is not None:
                                old_id = upstream_id
                                orig_status = response.status_code
                                if stream_cm is not None:
                                    with contextlib.suppress(Exception):
                                        await stream_cm.__aexit__(None, None, None)
                                    stream_cm = None
                                if client is not None:
                                    with contextlib.suppress(Exception):
                                        await client.aclose()
                                    client = None
                                response = None
                                if ticket is not None:
                                    queue.release(ticket)
                                    ticket = None
                                b_id, b_row, b_url, b_model = backup
                                failover_from = old_id
                                upstream_id = b_id
                                upstream_row = b_row
                                base_url = b_url
                                upstream_model_name = b_model or primary_model_name
                                upstream_api_key = b_row.get("api_key")
                                req_timeout = max(
                                    5.0,
                                    float(b_row.get("request_timeout_seconds") or 180),
                                )
                                queue = registry.queue_for(upstream_id, upstream_row)
                                user_limits = _resolve_user_queue_limits(
                                    identity, upstream_row, settings
                                )
                                logger.info(
                                    "Stream chat failover %s -> %s after HTTP %d",
                                    old_id,
                                    b_id,
                                    orig_status,
                                )
                                continue
                    final_status, final_http, final_error = (
                        "error",
                        err.status_code,
                        err.message,
                    )
                    reconcile_tpm(tpm_key, est_tokens, 0)
                    reconciled = True
                    _safe_record_usage(
                        usage_date,
                        identity.username,
                        project_key,
                        alias_id,
                        prompt_tokens=0,
                        completion_tokens=0,
                        total_tokens=0,
                        status="error",
                    )
                    usage_recorded = True
                    raise err

                content_type = (response.headers.get("content-type") or "").lower()
                if content_type.startswith("application/json"):
                    raw_json = await response.aread()
                    try:
                        resp_data = json.loads(
                            raw_json.decode("utf-8", errors="replace")
                        )
                    except ValueError as exc:
                        final_status, final_http, final_error = (
                            "error",
                            502,
                            "Upstream returned invalid JSON.",
                        )
                        raise GatewayError(
                            502, "upstream_error", "Upstream returned invalid JSON."
                        ) from exc
                    if isinstance(resp_data, dict):
                        resp_data["model"] = alias_id
                        captured_usage = (
                            resp_data.get("usage")
                            if isinstance(resp_data.get("usage"), dict)
                            else None
                        )
                        captured_timings = (
                            resp_data.get("timings")
                            if isinstance(resp_data.get("timings"), dict)
                            else None
                        )
                        delta_len, delta_text = _extract_delta_text_len(resp_data)
                        stream_chars += delta_len
                        if preview_limit > 0 and delta_text:
                            preview_parts.append(delta_text[:preview_limit])
                            preview_len += len(preview_parts[-1])
                        _record_stream_healthy()
                        yielded_any = True
                        saw_done = True
                        yield (
                            f"data: {json.dumps(resp_data, ensure_ascii=False)}\n\n".encode(
                                "utf-8"
                            )
                        )
                        yield b"data: [DONE]\n\n"
                else:
                    lines_iter = response.aiter_lines()
                    while True:
                        is_cancelled, line = await _next_line_or_cancel(
                            lines_iter, cancel_event
                        )
                        if is_cancelled:
                            final_status, final_http, final_error = (
                                "cancelled",
                                499,
                                "Client disconnected during stream.",
                            )
                            break
                        if line is None:
                            break
                        if not line or line.startswith(":"):
                            continue
                        if line.startswith("data:"):
                            raw_data = line[5:].strip()
                            if raw_data == "[DONE]":
                                _record_stream_healthy()
                                saw_done = True
                                yielded_any = True
                                yield b"data: [DONE]\n\n"
                                break
                            try:
                                chunk_obj = json.loads(raw_data)
                            except ValueError:
                                safe_raw = _scrub_upstream_text(
                                    raw_data,
                                    base_url=base_url,
                                    upstream_api_key=upstream_api_key,
                                    upstream_model_name=upstream_model_name,
                                    model_alias=alias_id,
                                )
                                _record_stream_healthy()
                                yielded_any = True
                                yield f"data: {safe_raw}\n\n".encode("utf-8")
                                continue
                            if isinstance(chunk_obj, dict):
                                chunk_obj["model"] = alias_id
                                if isinstance(chunk_obj.get("usage"), dict):
                                    captured_usage = chunk_obj["usage"]
                                if isinstance(chunk_obj.get("timings"), dict):
                                    captured_timings = chunk_obj["timings"]
                                delta_len, delta_text = _extract_delta_text_len(chunk_obj)
                                stream_chars += delta_len
                                if (
                                    preview_limit > 0
                                    and delta_text
                                    and preview_len < preview_limit
                                ):
                                    piece = delta_text[
                                        : max(0, preview_limit - preview_len)
                                    ]
                                    preview_parts.append(piece)
                                    preview_len += len(piece)
                                _record_stream_healthy()
                                yielded_any = True
                                yield (
                                    f"data: {json.dumps(chunk_obj, ensure_ascii=False)}\n\n".encode(
                                        "utf-8"
                                    )
                                )
                            else:
                                _record_stream_healthy()
                                yielded_any = True
                                yield (
                                    f"data: {json.dumps(chunk_obj, ensure_ascii=False)}\n\n".encode(
                                        "utf-8"
                                    )
                                )
                    if final_status == "ok" and not saw_done and not cancel_event.is_set():
                        _record_stream_healthy()
                        yielded_any = True
                        yield b"data: [DONE]\n\n"
                break
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                if not yielded_any:
                    is_timeout = isinstance(exc, httpx.TimeoutException)
                    safe_msg = (
                        "Upstream request timed out."
                        if is_timeout
                        else _scrub_upstream_text(
                            str(exc),
                            base_url=base_url,
                            upstream_api_key=upstream_api_key,
                            upstream_model_name=upstream_model_name,
                            model_alias=alias_id,
                        )
                    )
                    registry.mark_upstream_unhealthy(upstream_id, safe_msg)
                    if failover_from is None:
                        backup = _pick_and_resolve_failover_target(
                            upstream_id, model_type="chat"
                        )
                        if backup is not None:
                            old_id = upstream_id
                            if stream_cm is not None:
                                with contextlib.suppress(Exception):
                                    await stream_cm.__aexit__(None, None, None)
                                stream_cm = None
                            if client is not None:
                                with contextlib.suppress(Exception):
                                    await client.aclose()
                                client = None
                            response = None
                            if ticket is not None:
                                queue.release(ticket)
                                ticket = None
                            b_id, b_row, b_url, b_model = backup
                            failover_from = old_id
                            upstream_id = b_id
                            upstream_row = b_row
                            base_url = b_url
                            upstream_model_name = b_model or primary_model_name
                            upstream_api_key = b_row.get("api_key")
                            req_timeout = max(
                                5.0,
                                float(b_row.get("request_timeout_seconds") or 180),
                            )
                            queue = registry.queue_for(upstream_id, upstream_row)
                            user_limits = _resolve_user_queue_limits(
                                identity, upstream_row, settings
                            )
                            logger.info(
                                "Stream chat failover %s -> %s after %s",
                                old_id,
                                b_id,
                                type(exc).__name__,
                            )
                            continue
                raise
    except asyncio.CancelledError:
        final_status, final_http, final_error = (
            "cancelled",
            499,
            "Stream cancelled.",
        )
        raise
    except GeneratorExit:
        if final_status == "ok" and not saw_done:
            final_status, final_http, final_error = (
                "cancelled",
                499,
                "Client closed stream.",
            )
        raise
    except GatewayError:
        raise
    except httpx.TimeoutException as exc:
        final_status, final_http, final_error = (
            "error",
            504,
            "Upstream request timed out.",
        )
        if not yielded_any:
            raise GatewayError(
                504, "upstream_timeout", "Upstream request timed out."
            ) from exc
        err_payload = {
            "error": {
                "message": "Upstream request timed out.",
                "type": "server_error",
                "code": "upstream_timeout",
            }
        }
        yield f"data: {json.dumps(err_payload)}\n\ndata: [DONE]\n\n".encode("utf-8")
    except httpx.RequestError as exc:
        safe_msg = _scrub_upstream_text(
            str(exc),
            base_url=base_url,
            upstream_api_key=upstream_api_key,
            upstream_model_name=upstream_model_name,
            model_alias=alias_id,
        )
        final_status, final_http, final_error = "error", 502, safe_msg
        if not yielded_any:
            raise GatewayError(
                502, "upstream_error", "Upstream inference request failed."
            ) from exc
        err_payload = {
            "error": {
                "message": "Upstream inference stream interrupted.",
                "type": "server_error",
                "code": "upstream_error",
            }
        }
        yield f"data: {json.dumps(err_payload)}\n\ndata: [DONE]\n\n".encode("utf-8")
    finally:
        if disconnect_task is not None:
            if not disconnect_task.done():
                disconnect_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await disconnect_task
        if stream_cm is not None:
            with contextlib.suppress(Exception):
                await stream_cm.__aexit__(None, None, None)
        if client is not None:
            with contextlib.suppress(Exception):
                await client.aclose()
        if ticket is not None:
            queue.release(ticket)
        live_sessions.finish(trace_id, status=final_status)
        if stream_id is not None:
            active_streams.unregister(stream_id)

        if not reconciled:
            fallback_comp = math.ceil(stream_chars / 4) if stream_chars > 0 else 0
            if final_status == "error" and not yielded_any:
                p_tok, c_tok, t_tok, cached_tok = 0, 0, 0, 0
            elif final_status == "cancelled" and not yielded_any:
                p_tok, c_tok, t_tok, cached_tok = 0, 0, 0, 0
            else:
                p_tok, c_tok, t_tok = _extract_usage_counts(
                    captured_usage, est_tokens, fallback_comp
                )
                cached_tok = _extract_cached_tokens(
                    {"timings": captured_timings} if captured_timings else None,
                    captured_usage,
                )
                if p_tok > 0 and cached_tok > p_tok:
                    cached_tok = p_tok
            reconcile_tpm(tpm_key, est_tokens, t_tok)
            reconciled = True
        else:
            p_tok, c_tok, t_tok, cached_tok = 0, 0, 0, 0

        if not usage_recorded:
            _safe_record_usage(
                usage_date,
                identity.username,
                project_key,
                alias_id,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                total_tokens=t_tok,
                status=final_status,
            )

        if not audit_written:
            output_preview = "".join(preview_parts) if preview_parts else None
            _safe_write_audit(
                {
                    "trace_id": trace_id,
                    "actor_username": identity.username,
                    "role_preset": identity.persona,
                    "project_id": identity.project_id,
                    "key_alias": identity.key_alias,
                    "session_id": identity.session_id,
                    "client_type": identity.client_type,
                    "client_ip": client_ip,
                    "endpoint": endpoint,
                    "model_alias": alias_id,
                    "upstream_id": upstream_id,
                    "prompt_tokens": p_tok,
                    "completion_tokens": c_tok,
                    "total_tokens": t_tok,
                    "cached_tokens": cached_tok,
                    "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                    "queue_wait_ms": ticket.waited_ms if ticket else 0,
                    "status": final_status,
                    "http_status": final_http,
                    "dlp_findings_count": len(dlp_rules),
                    "dlp_rules": dlp_rules,
                    "input_json": scan_input,
                    "output_json": output_preview,
                    "error_message": final_error,
                    "custom_dlp_patterns": custom_patterns,
                    **distill_audit,
                },
                settings=settings,
            )


async def _noop_receive() -> Dict[str, Any]:
    await asyncio.Event().wait()
    return {"type": "http.disconnect"}


async def invoke_internal_chat(
    messages: List[Dict[str, Any]],
    model_alias: str,
    *,
    username: str,
    project_id: Optional[str] = None,
    stream: bool = False,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Dispatch internal Project-Brain LLM calls through the shared gateway pool."""
    ensure_gateway_schema()
    clean_user = (username or "system").strip() or "system"
    account = fetchone(
        "SELECT username, role, role_preset, allowed_projects, primary_project_id, status "
        "FROM mcp_accounts WHERE username = ?",
        (clean_user,),
    )
    if account is not None:
        if (account.get("status") or "active").strip().lower() != "active":
            raise GatewayAuthError(401, "invalid_token", "Account is not active.")
        role = str(account.get("role") or "collaborator").strip().lower()
        persona = _resolve_role_preset(account)
        allowed_projects = str(account.get("allowed_projects") or "*").strip() or "*"
    else:
        role = "collaborator"
        persona = "developer"
        allowed_projects = "*"

    eff_project_id = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    user_policy = _load_user_policy(clean_user)
    project_policy = _load_project_policy(eff_project_id)
    identity = GatewayIdentity(
        username=clean_user,
        role=role,
        persona=persona,
        project_id=eff_project_id,
        key_id="internal",
        key_alias=f"internal:{clean_user}",
        key_type="internal",
        user_policy=user_policy,
        project_policy=project_policy,
        client_type="internal",
        allowed_projects=allowed_projects,
        capabilities=_resolve_identity_capabilities(clean_user, role, persona),
    )
    payload: Dict[str, Any] = {
        "model": model_alias,
        "messages": list(messages),
        "stream": bool(stream),
    }
    if not stream:
        return await _handle_chat_json_impl(
            identity, payload, client_ip="127.0.0.1", timeout_override=timeout
        )

    # Assemble streamed SSE chunks into an OpenAI chat completion dict.
    content_parts: List[str] = []
    reasoning_parts: List[str] = []
    finish_reason: Optional[str] = None
    usage_obj: Optional[Dict[str, Any]] = None
    resp_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created_ts = int(time.time())
    gen = stream_chat_completions(
        identity, payload, _noop_receive, client_ip="127.0.0.1"
    )
    try:
        async for raw_chunk in gen:
            text = raw_chunk.decode("utf-8", errors="replace")
            for line in text.splitlines():
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except ValueError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("id"):
                    resp_id = str(chunk["id"])
                if chunk.get("created") is not None:
                    created_ts = int(chunk["created"])
                if isinstance(chunk.get("usage"), dict):
                    usage_obj = chunk["usage"]
                choices = chunk.get("choices")
                if isinstance(choices, list) and choices:
                    ch0 = choices[0]
                    if isinstance(ch0, dict):
                        if ch0.get("finish_reason") is not None:
                            finish_reason = str(ch0["finish_reason"])
                        delta = ch0.get("delta")
                        if isinstance(delta, dict):
                            if isinstance(delta.get("content"), str):
                                content_parts.append(delta["content"])
                            if isinstance(delta.get("reasoning_content"), str):
                                reasoning_parts.append(delta["reasoning_content"])
                        msg = ch0.get("message")
                        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                            content_parts.append(msg["content"])
    finally:
        await gen.aclose()

    message: Dict[str, Any] = {
        "role": "assistant",
        "content": "".join(content_parts),
    }
    if reasoning_parts:
        message["reasoning_content"] = "".join(reasoning_parts)
    result: Dict[str, Any] = {
        "id": resp_id,
        "object": "chat.completion",
        "created": created_ts,
        "model": model_alias,
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": finish_reason or "stop",
            }
        ],
    }
    if usage_obj is not None:
        result["usage"] = usage_obj
    return result


__all__ = [
    "GatewayAuthError",
    "GatewayError",
    "GatewayIdentity",
    "STRIPPED_REQUEST_HEADERS",
    "STRIPPED_RESPONSE_HEADERS",
    "authenticate_gateway_request",
    "handle_chat_completions_json",
    "handle_embeddings",
    "invoke_internal_chat",
    "list_models",
    "purge_audit_logs",
    "retention_purge_loop",
    "stream_chat_completions",
    "write_audit",
]
