# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Typed runtime settings and ODC air-gap locking for GES Gateway."""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from ..core.config import env as core_env
from ..core.db import db
from .db_tx import atomic_txn

logger = logging.getLogger("gateway.config")

_VALID_AUDIT_MODES = frozenset({"metadata_only", "masked_preview"})
_VALID_SMART_CONTEXT_PROFILES = frozenset({"off", "balanced", "weak_local", "custom"})
_SMART_CONTEXT_PROFILE_ALIASES: Dict[str, str] = {"low_vram": "weak_local"}
_TRUTHY_STRS = frozenset({"1", "true", "yes", "on"})
_FALSY_STRS = frozenset({"0", "false", "no", "off"})

_MAX_PREVIEW_CHARS = 16384
_MIN_RETENTION_DAYS = 1
_MAX_RETENTION_DAYS = 3650
_MAX_TTL_SECONDS = 31536000  # 365 days
_MIN_CONCURRENT_PER_USER = 1
_MAX_CONCURRENT_PER_USER = 32
_MIN_QUEUED_PER_USER = 0
_MAX_QUEUED_PER_USER = 100
_MIN_REQUEST_INTERVAL_MS = 0
_MAX_REQUEST_INTERVAL_MS = 60000
_MIN_SMART_CONTEXT_TARGET_TOKENS = 4000
_MAX_SMART_CONTEXT_TARGET_TOKENS = 60000
_DEFAULT_SMART_CONTEXT_TARGET_TOKENS = 12000
_MIN_SMART_CONTEXT_ENRICH_MAX_TOKENS = 250
_MAX_SMART_CONTEXT_ENRICH_MAX_TOKENS = 2500
_DEFAULT_SMART_CONTEXT_ENRICH_MAX_TOKENS = 1500


@dataclass(frozen=True)
class GatewaySettings:
    local_only: bool
    public_base_url: str
    public_gateway_url: str
    allow_registration: bool
    require_rest_auth: bool
    block_secrets: bool
    audit_mode: str  # "metadata_only" | "masked_preview"
    audit_preview_chars: int  # 0..16384
    audit_retention_days: int  # 1..3650
    access_token_ttl_seconds: int
    refresh_token_ttl_seconds: int
    auth_code_ttl_seconds: int
    device_code_ttl_seconds: int
    device_poll_interval_seconds: int
    allow_device_flow: bool
    fallback_email_domain: str
    rate_limit_ip_max: int
    rate_limit_user_max: int
    allowed_upstream_hosts: Tuple[str, ...]
    secret_key_configured: bool
    default_max_concurrent_per_user: int = 2
    default_max_queued_per_user: int = 5
    default_min_request_interval_ms: int = 0
    smart_context_profile: str = "off"
    smart_context_target_tokens: int = _DEFAULT_SMART_CONTEXT_TARGET_TOKENS
    smart_context_auto_enrich: bool = False
    smart_context_enrich_max_tokens: int = _DEFAULT_SMART_CONTEXT_ENRICH_MAX_TOKENS


class GatewaySettingsError(ValueError):
    def __init__(self, status_code: int, code: str, detail: str):
        super().__init__(detail)
        self.status_code = int(status_code)
        self.code = str(code)
        self.detail = str(detail)


GW_SETTING_KEYS: Dict[str, Tuple[str, type]] = {
    "gw.block_secrets": ("block_secrets", bool),
    "gw.audit_mode": ("audit_mode", str),
    "gw.audit_preview_chars": ("audit_preview_chars", int),
    "gw.audit_retention_days": ("audit_retention_days", int),
    "gw.access_token_ttl_seconds": ("access_token_ttl_seconds", int),
    "gw.refresh_token_ttl_seconds": ("refresh_token_ttl_seconds", int),
    "gw.allow_device_flow": ("allow_device_flow", bool),
    "gw.default_max_concurrent_per_user": ("default_max_concurrent_per_user", int),
    "gw.default_max_queued_per_user": ("default_max_queued_per_user", int),
    "gw.default_min_request_interval_ms": ("default_min_request_interval_ms", int),
    "gw.smart_context_profile": ("smart_context_profile", str),
    "gw.smart_context_target_tokens": ("smart_context_target_tokens", int),
    "gw.smart_context_auto_enrich": ("smart_context_auto_enrich", bool),
    "gw.smart_context_enrich_max_tokens": ("smart_context_enrich_max_tokens", int),
    "odc.local_only": ("local_only", bool),
}

_FIELD_TO_SETTING_KEY: Dict[str, str] = {
    field_name: setting_key for setting_key, (field_name, _) in GW_SETTING_KEYS.items()
}

_KEY_TO_ENV_VAR: Dict[str, str] = {
    "odc.local_only": "PB_ODC_LOCAL_ONLY",
    "gw.block_secrets": "PB_GATEWAY_BLOCK_SECRETS",
    "gw.audit_mode": "PB_GATEWAY_AUDIT_MODE",
    "gw.audit_preview_chars": "PB_GATEWAY_AUDIT_PREVIEW_CHARS",
    "gw.audit_retention_days": "PB_AUDIT_RETENTION_DAYS",
    "gw.access_token_ttl_seconds": "PB_OAUTH_ACCESS_TOKEN_TTL_SECONDS",
    "gw.refresh_token_ttl_seconds": "PB_OAUTH_REFRESH_TOKEN_TTL_SECONDS",
    "gw.allow_device_flow": "PB_OAUTH_ALLOW_DEVICE_FLOW",
    "gw.default_max_concurrent_per_user": "PB_GATEWAY_MAX_CONCURRENT_PER_USER",
    "gw.default_max_queued_per_user": "PB_GATEWAY_MAX_QUEUED_PER_USER",
    "gw.default_min_request_interval_ms": "PB_GATEWAY_MIN_REQUEST_INTERVAL_MS",
    "gw.smart_context_profile": "PB_GATEWAY_SMART_CONTEXT_PROFILE",
    "gw.smart_context_target_tokens": "PB_GATEWAY_SMART_CONTEXT_TARGET_TOKENS",
    "gw.smart_context_auto_enrich": "PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH",
    "gw.smart_context_enrich_max_tokens": "PB_GATEWAY_SMART_CONTEXT_ENRICH_MAX_TOKENS",
}


def _parse_bool(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    s = str(raw).strip().lower()
    if s in _TRUTHY_STRS:
        return True
    if s in _FALSY_STRS:
        return False
    return default


def _parse_bool_strict(raw: Any, setting_key: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        s = raw.strip().lower()
        if s in _TRUTHY_STRS:
            return True
        if s in _FALSY_STRS:
            return False
    raise GatewaySettingsError(
        400,
        "invalid_setting",
        f"Setting '{setting_key}' must be a boolean value.",
    )


def _parse_int(raw: Any, default: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    s = str(raw).strip()
    if not s:
        return default
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


def _parse_int_strict(raw: Any, setting_key: str, min_val: int, max_val: int) -> int:
    if isinstance(raw, bool) or raw is None:
        raise GatewaySettingsError(
            400,
            "invalid_setting",
            f"Setting '{setting_key}' must be an integer between {min_val} and {max_val}.",
        )
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        try:
            val = int(s)
        except ValueError as exc:
            raise GatewaySettingsError(
                400,
                "invalid_setting",
                f"Setting '{setting_key}' must be an integer between {min_val} and {max_val}.",
            ) from exc
    else:
        raise GatewaySettingsError(
            400,
            "invalid_setting",
            f"Setting '{setting_key}' must be an integer between {min_val} and {max_val}.",
        )
    if val < min_val or val > max_val:
        raise GatewaySettingsError(
            400,
            "invalid_setting",
            f"Setting '{setting_key}' must be between {min_val} and {max_val}.",
        )
    return val


def _read_db_settings_map() -> Dict[str, str]:
    try:
        db.connect()
        rows = db.fetchall(
            "SELECT setting_key, setting_value FROM auth_settings "
            "WHERE setting_key LIKE 'gw.%' "
            "OR setting_key LIKE 'odc.%' "
            "OR setting_key IN ('allow_registration', 'require_rest_auth')"
        )
        return {
            str(r["setting_key"]): str(r["setting_value"])
            for r in rows
            if r.get("setting_key") is not None
        }
    except Exception as exc:
        logger.debug("Unable to read auth_settings for gateway config: %s", exc)
        return {}


def is_odc_local_only() -> bool:
    """True when PB_ODC_LOCAL_ONLY is truthy OR odc.local_only=1 in auth_settings.

    Never cached so runtime env toggles and DB lock activations take effect immediately.
    Fail-closed OR semantics: neither env=false nor DB=0 can disable an active lock.
    """
    env_val = os.getenv("PB_ODC_LOCAL_ONLY")
    if env_val is not None and _parse_bool(env_val, False):
        return True
    try:
        db.connect()
        row = db.fetchone(
            "SELECT setting_value FROM auth_settings WHERE setting_key = ?",
            ("odc.local_only",),
        )
        if row and _parse_bool(row.get("setting_value"), False):
            return True
    except Exception as exc:
        logger.debug("Unable to query odc.local_only from auth_settings: %s", exc)
    return False


def apply_odc_auth_locks(allow_registration: Any, require_rest_auth: Any) -> Tuple[bool, bool]:
    """Force (False, True) when is_odc_local_only() is active."""
    if is_odc_local_only():
        return (False, True)
    return (
        _parse_bool(allow_registration, True),
        _parse_bool(require_rest_auth, False),
    )


def normalize_smart_context_profile(raw: Any, *, default: str = "off") -> str:
    """Normalize Smart Context profile string ('low_vram' -> 'weak_local'), failing closed to default."""
    if not isinstance(raw, str):
        return default
    cleaned = raw.strip().lower()
    if not cleaned:
        return default
    normalized = _SMART_CONTEXT_PROFILE_ALIASES.get(cleaned, cleaned)
    if normalized in _VALID_SMART_CONTEXT_PROFILES:
        return normalized
    return default


def is_setting_env_locked(key_or_field: str) -> bool:
    """True when the given gw.*/odc.* setting key or GatewaySettings field is pinned by a non-empty env var."""
    setting_key = (
        key_or_field
        if key_or_field in GW_SETTING_KEYS
        else _FIELD_TO_SETTING_KEY.get(key_or_field)
    )
    if not setting_key:
        return False
    env_var = _KEY_TO_ENV_VAR.get(setting_key)
    if not env_var:
        return False
    env_val = os.getenv(env_var)
    return env_val is not None and env_val.strip() != ""


def get_locked_setting_fields() -> List[str]:
    """Return GatewaySettings field names locked by environment variables (plus 'local_only' when active)."""
    locked: set[str] = set()
    for setting_key, (field_name, _) in GW_SETTING_KEYS.items():
        env_var = _KEY_TO_ENV_VAR.get(setting_key)
        if env_var:
            env_val = os.getenv(env_var)
            if env_val is not None and env_val.strip() != "":
                locked.add(field_name)
    if is_odc_local_only():
        locked.add("local_only")
    return sorted(locked)


def _resolve_bool(
    env_var: str, db_key: str, db_map: Dict[str, str], default: bool
) -> bool:
    env_val = os.getenv(env_var)
    if env_val is not None and env_val.strip() != "":
        return _parse_bool(env_val, default)
    if db_key in db_map:
        return _parse_bool(db_map[db_key], default)
    return default


def _resolve_int(
    env_var: str,
    db_key: str,
    db_map: Dict[str, str],
    default: int,
    *,
    min_val: int,
    max_val: int,
) -> int:
    env_val = os.getenv(env_var)
    if env_val is not None and env_val.strip() != "":
        val = _parse_int(env_val, default)
    elif db_key in db_map:
        val = _parse_int(db_map[db_key], default)
    else:
        val = default
    return max(min_val, min(max_val, val))


def _resolve_str(
    env_var: str, db_key: str, db_map: Dict[str, str], default: str
) -> str:
    env_val = os.getenv(env_var)
    if env_val is not None and env_val.strip() != "":
        return env_val.strip()
    if db_key in db_map and db_map[db_key].strip() != "":
        return db_map[db_key].strip()
    return default


def get_gateway_settings() -> GatewaySettings:
    """Resolve typed GatewaySettings with precedence: env > auth_settings > default."""
    db_map = _read_db_settings_map()
    local_only = is_odc_local_only()

    env_public_base = os.getenv("PB_PUBLIC_BASE_URL")
    if env_public_base is not None and env_public_base.strip() != "":
        public_base_url = env_public_base.strip().rstrip("/")
    else:
        public_base_url = (
            str(getattr(core_env, "public_base_url", "") or "").strip().rstrip("/")
            or "http://localhost:8080"
        )

    env_public_gw = os.getenv("PB_PUBLIC_GATEWAY_URL")
    if env_public_gw is not None and env_public_gw.strip() != "":
        public_gateway_url = env_public_gw.strip().rstrip("/")
    elif env_public_base is not None and env_public_base.strip() != "":
        public_gateway_url = f"{public_base_url}/v1"
    else:
        public_gateway_url = (
            str(getattr(core_env, "public_gateway_url", "") or "").strip().rstrip("/")
            or f"{public_base_url}/v1"
        )

    raw_allow_reg = _resolve_bool(
        "PB_ALLOW_REGISTRATION",
        "allow_registration",
        db_map,
        bool(getattr(core_env, "allow_registration", True)),
    )
    raw_require_auth = _resolve_bool(
        "PB_REQUIRE_REST_AUTH",
        "require_rest_auth",
        db_map,
        bool(getattr(core_env, "require_rest_auth", False)),
    )
    if local_only:
        allow_registration, require_rest_auth = False, True
    else:
        allow_registration, require_rest_auth = raw_allow_reg, raw_require_auth

    block_secrets = _resolve_bool(
        "PB_GATEWAY_BLOCK_SECRETS",
        "gw.block_secrets",
        db_map,
        bool(getattr(core_env, "gateway_block_secrets", True)),
    )

    raw_audit_mode = _resolve_str(
        "PB_GATEWAY_AUDIT_MODE",
        "gw.audit_mode",
        db_map,
        str(getattr(core_env, "gateway_audit_mode", "metadata_only") or "metadata_only"),
    ).lower()
    audit_mode = raw_audit_mode if raw_audit_mode in _VALID_AUDIT_MODES else "metadata_only"

    audit_preview_chars = _resolve_int(
        "PB_GATEWAY_AUDIT_PREVIEW_CHARS",
        "gw.audit_preview_chars",
        db_map,
        _parse_int(getattr(core_env, "gateway_audit_preview_chars", 2000), 2000),
        min_val=0,
        max_val=_MAX_PREVIEW_CHARS,
    )

    audit_retention_days = _resolve_int(
        "PB_AUDIT_RETENTION_DAYS",
        "gw.audit_retention_days",
        db_map,
        _parse_int(getattr(core_env, "gateway_audit_retention_days", 30), 30),
        min_val=_MIN_RETENTION_DAYS,
        max_val=_MAX_RETENTION_DAYS,
    )

    access_token_ttl_seconds = _resolve_int(
        "PB_OAUTH_ACCESS_TOKEN_TTL_SECONDS",
        "gw.access_token_ttl_seconds",
        db_map,
        _parse_int(getattr(core_env, "oauth_access_token_ttl_seconds", 28800), 28800),
        min_val=1,
        max_val=_MAX_TTL_SECONDS,
    )

    refresh_token_ttl_seconds = _resolve_int(
        "PB_OAUTH_REFRESH_TOKEN_TTL_SECONDS",
        "gw.refresh_token_ttl_seconds",
        db_map,
        _parse_int(getattr(core_env, "oauth_refresh_token_ttl_seconds", 2592000), 2592000),
        min_val=1,
        max_val=_MAX_TTL_SECONDS,
    )

    env_auth_code_ttl = os.getenv("PB_OAUTH_AUTH_CODE_TTL_SECONDS")
    auth_code_ttl_seconds = max(
        1,
        _parse_int(
            env_auth_code_ttl
            if env_auth_code_ttl is not None and env_auth_code_ttl.strip() != ""
            else getattr(core_env, "oauth_auth_code_ttl_seconds", 60),
            60,
        ),
    )

    env_device_ttl = os.getenv("PB_OAUTH_DEVICE_CODE_TTL_SECONDS")
    device_code_ttl_seconds = max(
        1,
        _parse_int(
            env_device_ttl
            if env_device_ttl is not None and env_device_ttl.strip() != ""
            else getattr(core_env, "oauth_device_code_ttl_seconds", 600),
            600,
        ),
    )

    env_poll_interval = os.getenv("PB_OAUTH_DEVICE_POLL_INTERVAL_SECONDS")
    device_poll_interval_seconds = max(
        1,
        _parse_int(
            env_poll_interval
            if env_poll_interval is not None and env_poll_interval.strip() != ""
            else getattr(core_env, "oauth_device_poll_interval_seconds", 5),
            5,
        ),
    )

    allow_device_flow = _resolve_bool(
        "PB_OAUTH_ALLOW_DEVICE_FLOW",
        "gw.allow_device_flow",
        db_map,
        bool(getattr(core_env, "oauth_allow_device_flow", True)),
    )

    env_email_domain = os.getenv("PB_OAUTH_FALLBACK_EMAIL_DOMAIN")
    if env_email_domain is not None and env_email_domain.strip() != "":
        fallback_email_domain = env_email_domain.strip()
    else:
        fallback_email_domain = (
            str(getattr(core_env, "oauth_fallback_email_domain", "odc.local") or "").strip()
            or "odc.local"
        )

    env_ip_max = os.getenv("PB_OAUTH_RATE_LIMIT_IP_MAX")
    rate_limit_ip_max = max(
        1,
        _parse_int(
            env_ip_max
            if env_ip_max is not None and env_ip_max.strip() != ""
            else getattr(core_env, "oauth_rate_limit_ip_max", 20),
            20,
        ),
    )

    env_user_max = os.getenv("PB_OAUTH_RATE_LIMIT_USER_MAX")
    rate_limit_user_max = max(
        1,
        _parse_int(
            env_user_max
            if env_user_max is not None and env_user_max.strip() != ""
            else getattr(core_env, "oauth_rate_limit_user_max", 10),
            10,
        ),
    )

    env_hosts = os.getenv("PB_ALLOWED_UPSTREAM_HOSTS")
    if env_hosts is not None:
        allowed_upstream_hosts = tuple(
            h.strip().lower() for h in env_hosts.split(",") if h.strip()
        )
    else:
        raw_hosts = getattr(core_env, "gateway_allowed_upstream_hosts", ()) or ()
        allowed_upstream_hosts = tuple(
            str(h).strip().lower() for h in raw_hosts if str(h).strip()
        )

    secret_key_configured = bool(
        (os.getenv("PB_SECRET_KEY") or os.getenv("PB_AUTH_TOKEN") or "").strip()
    )

    default_max_concurrent_per_user = _resolve_int(
        "PB_GATEWAY_MAX_CONCURRENT_PER_USER",
        "gw.default_max_concurrent_per_user",
        db_map,
        2,
        min_val=_MIN_CONCURRENT_PER_USER,
        max_val=_MAX_CONCURRENT_PER_USER,
    )

    default_max_queued_per_user = _resolve_int(
        "PB_GATEWAY_MAX_QUEUED_PER_USER",
        "gw.default_max_queued_per_user",
        db_map,
        5,
        min_val=_MIN_QUEUED_PER_USER,
        max_val=_MAX_QUEUED_PER_USER,
    )

    default_min_request_interval_ms = _resolve_int(
        "PB_GATEWAY_MIN_REQUEST_INTERVAL_MS",
        "gw.default_min_request_interval_ms",
        db_map,
        0,
        min_val=_MIN_REQUEST_INTERVAL_MS,
        max_val=_MAX_REQUEST_INTERVAL_MS,
    )

    raw_smart_context_profile = _resolve_str(
        "PB_GATEWAY_SMART_CONTEXT_PROFILE",
        "gw.smart_context_profile",
        db_map,
        str(getattr(core_env, "gateway_smart_context_profile", "off") or "off"),
    )
    smart_context_profile = normalize_smart_context_profile(
        raw_smart_context_profile, default="off"
    )

    smart_context_target_tokens = _resolve_int(
        "PB_GATEWAY_SMART_CONTEXT_TARGET_TOKENS",
        "gw.smart_context_target_tokens",
        db_map,
        _parse_int(
            getattr(
                core_env,
                "gateway_smart_context_target_tokens",
                _DEFAULT_SMART_CONTEXT_TARGET_TOKENS,
            ),
            _DEFAULT_SMART_CONTEXT_TARGET_TOKENS,
        ),
        min_val=_MIN_SMART_CONTEXT_TARGET_TOKENS,
        max_val=_MAX_SMART_CONTEXT_TARGET_TOKENS,
    )

    smart_context_auto_enrich = _resolve_bool(
        "PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH",
        "gw.smart_context_auto_enrich",
        db_map,
        bool(getattr(core_env, "gateway_smart_context_auto_enrich", False)),
    )

    smart_context_enrich_max_tokens = _resolve_int(
        "PB_GATEWAY_SMART_CONTEXT_ENRICH_MAX_TOKENS",
        "gw.smart_context_enrich_max_tokens",
        db_map,
        _parse_int(
            getattr(
                core_env,
                "gateway_smart_context_enrich_max_tokens",
                _DEFAULT_SMART_CONTEXT_ENRICH_MAX_TOKENS,
            ),
            _DEFAULT_SMART_CONTEXT_ENRICH_MAX_TOKENS,
        ),
        min_val=_MIN_SMART_CONTEXT_ENRICH_MAX_TOKENS,
        max_val=_MAX_SMART_CONTEXT_ENRICH_MAX_TOKENS,
    )

    return GatewaySettings(
        local_only=local_only,
        public_base_url=public_base_url,
        public_gateway_url=public_gateway_url,
        allow_registration=allow_registration,
        require_rest_auth=require_rest_auth,
        block_secrets=block_secrets,
        audit_mode=audit_mode,
        audit_preview_chars=audit_preview_chars,
        audit_retention_days=audit_retention_days,
        access_token_ttl_seconds=access_token_ttl_seconds,
        refresh_token_ttl_seconds=refresh_token_ttl_seconds,
        auth_code_ttl_seconds=auth_code_ttl_seconds,
        device_code_ttl_seconds=device_code_ttl_seconds,
        device_poll_interval_seconds=device_poll_interval_seconds,
        allow_device_flow=allow_device_flow,
        fallback_email_domain=fallback_email_domain,
        rate_limit_ip_max=rate_limit_ip_max,
        rate_limit_user_max=rate_limit_user_max,
        allowed_upstream_hosts=allowed_upstream_hosts,
        secret_key_configured=secret_key_configured,
        default_max_concurrent_per_user=default_max_concurrent_per_user,
        default_max_queued_per_user=default_max_queued_per_user,
        default_min_request_interval_ms=default_min_request_interval_ms,
        smart_context_profile=smart_context_profile,
        smart_context_target_tokens=smart_context_target_tokens,
        smart_context_auto_enrich=smart_context_auto_enrich,
        smart_context_enrich_max_tokens=smart_context_enrich_max_tokens,
    )


def _settings_to_dict(settings: GatewaySettings) -> Dict[str, Any]:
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


def update_gateway_settings(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Persist mutable gw.*/odc.* settings into auth_settings (Admin-only caller).

    Raises GatewaySettingsError(403, "odc_locked", ...) when a payload key is
    pinned by an environment variable or attempts to disable the ODC lock.
    """
    if not isinstance(payload, dict):
        raise GatewaySettingsError(
            400, "invalid_payload", "Settings payload must be a JSON object."
        )

    updates: Dict[str, str] = {}
    for raw_key, raw_val in payload.items():
        if raw_key in GW_SETTING_KEYS:
            setting_key = raw_key
        elif raw_key in _FIELD_TO_SETTING_KEY:
            setting_key = _FIELD_TO_SETTING_KEY[raw_key]
        else:
            raise GatewaySettingsError(
                400,
                "invalid_setting",
                f"Unknown or non-mutable gateway setting: {raw_key}",
            )

        if setting_key in updates:
            raise GatewaySettingsError(
                400,
                "invalid_setting",
                f"Duplicate setting key supplied for '{setting_key}'.",
            )

        env_var = _KEY_TO_ENV_VAR[setting_key]
        env_val = os.getenv(env_var)
        if env_val is not None and env_val.strip() != "":
            raise GatewaySettingsError(
                403,
                "odc_locked",
                f"Setting '{setting_key}' is locked by environment variable {env_var}.",
            )

        if setting_key == "odc.local_only":
            coerced_bool = _parse_bool_strict(raw_val, setting_key)
            if not coerced_bool:
                raise GatewaySettingsError(
                    403,
                    "odc_locked",
                    "Cannot disable ODC local-only air-gap lock via runtime settings API.",
                )
            updates[setting_key] = "1"
        elif setting_key in (
            "gw.block_secrets",
            "gw.allow_device_flow",
            "gw.smart_context_auto_enrich",
        ):
            coerced_bool = _parse_bool_strict(raw_val, setting_key)
            updates[setting_key] = "1" if coerced_bool else "0"
        elif setting_key == "gw.audit_mode":
            if not isinstance(raw_val, str):
                raise GatewaySettingsError(
                    400,
                    "invalid_setting",
                    "Setting 'gw.audit_mode' must be 'metadata_only' or 'masked_preview'.",
                )
            mode = raw_val.strip().lower()
            if mode not in _VALID_AUDIT_MODES:
                raise GatewaySettingsError(
                    400,
                    "invalid_setting",
                    "Setting 'gw.audit_mode' must be 'metadata_only' or 'masked_preview'.",
                )
            updates[setting_key] = mode
        elif setting_key == "gw.audit_preview_chars":
            val = _parse_int_strict(raw_val, setting_key, 0, _MAX_PREVIEW_CHARS)
            updates[setting_key] = str(val)
        elif setting_key == "gw.audit_retention_days":
            val = _parse_int_strict(
                raw_val, setting_key, _MIN_RETENTION_DAYS, _MAX_RETENTION_DAYS
            )
            updates[setting_key] = str(val)
        elif setting_key in ("gw.access_token_ttl_seconds", "gw.refresh_token_ttl_seconds"):
            val = _parse_int_strict(raw_val, setting_key, 1, _MAX_TTL_SECONDS)
            updates[setting_key] = str(val)
        elif setting_key == "gw.default_max_concurrent_per_user":
            val = _parse_int_strict(
                raw_val, setting_key, _MIN_CONCURRENT_PER_USER, _MAX_CONCURRENT_PER_USER
            )
            updates[setting_key] = str(val)
        elif setting_key == "gw.default_max_queued_per_user":
            val = _parse_int_strict(
                raw_val, setting_key, _MIN_QUEUED_PER_USER, _MAX_QUEUED_PER_USER
            )
            updates[setting_key] = str(val)
        elif setting_key == "gw.default_min_request_interval_ms":
            val = _parse_int_strict(
                raw_val, setting_key, _MIN_REQUEST_INTERVAL_MS, _MAX_REQUEST_INTERVAL_MS
            )
            updates[setting_key] = str(val)
        elif setting_key == "gw.smart_context_profile":
            if not isinstance(raw_val, str):
                raise GatewaySettingsError(
                    400,
                    "invalid_setting",
                    "Setting 'gw.smart_context_profile' must be one of: off, balanced, weak_local, custom.",
                )
            raw_clean = raw_val.strip().lower()
            normalized = _SMART_CONTEXT_PROFILE_ALIASES.get(raw_clean, raw_clean)
            if normalized not in _VALID_SMART_CONTEXT_PROFILES:
                raise GatewaySettingsError(
                    400,
                    "invalid_setting",
                    "Setting 'gw.smart_context_profile' must be one of: off, balanced, weak_local, custom.",
                )
            updates[setting_key] = normalized
        elif setting_key == "gw.smart_context_target_tokens":
            val = _parse_int_strict(
                raw_val,
                setting_key,
                _MIN_SMART_CONTEXT_TARGET_TOKENS,
                _MAX_SMART_CONTEXT_TARGET_TOKENS,
            )
            updates[setting_key] = str(val)
        elif setting_key == "gw.smart_context_enrich_max_tokens":
            val = _parse_int_strict(
                raw_val,
                setting_key,
                _MIN_SMART_CONTEXT_ENRICH_MAX_TOKENS,
                _MAX_SMART_CONTEXT_ENRICH_MAX_TOKENS,
            )
            updates[setting_key] = str(val)

    if updates:
        now = int(time.time())
        with atomic_txn():
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS auth_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL,
                    updated_at BIGINT NOT NULL
                )
                """
            )
            for key, val in updates.items():
                db.execute(
                    """
                    INSERT INTO auth_settings (setting_key, setting_value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT (setting_key) DO UPDATE SET
                        setting_value = EXCLUDED.setting_value,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (key, val, now),
                )

    return _settings_to_dict(get_gateway_settings())
