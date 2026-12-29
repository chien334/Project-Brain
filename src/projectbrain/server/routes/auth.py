# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
import contextvars
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple, Union

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel

from ...core.config import env
from ...core.db import db
from ...core.tenant_manager import is_multi_db_enabled
from ...gateway.config import apply_odc_auth_locks, is_odc_local_only
from ...gateway.project_memberships import (
    _expand_effective_read_caps,
    build_effective_memberships_map,
    ensure_project_memberships_schema,
    resolve_project_auth_context,
)
from ...gateway.presets import (
    AUDITOR_ALLOWED_CAPABILITIES,
    COLLABORATOR_FORBIDDEN_CAPABILITIES,
    ODC_ROLE_PRESETS,
    PM_ASSIGNABLE_PRESETS,
    TRAINEE_ALLOWED_CAPABILITIES,
    PolicyViolation,
    _PRESET_ALIASES,
    validate_pm_target_scope,
)
from ...graphify_engine.v31_contracts import NoOpAuditHook, get_audit_hook
from ..security_guards import SlidingWindowRateLimiter

logger = logging.getLogger("auth")

router = APIRouter(tags=["auth"])

_PBKDF2_ITERATIONS = 310_000
_MIN_PASSWORD_LENGTH = 8
_ROLE_RANK = {"reader": 1, "collaborator": 2, "admin": 3}
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,48}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DEFAULT_SEED_TOKEN = "pb_tok_admin"

PERSONA_CAPABILITIES: Dict[str, Tuple[str, ...]] = {
    "developer": (
        "doc:write",
        "doc:comment",
        "code:sync",
        "kb:build",
        "qa:run",
        "export:download",
        "learning:submit_feedback",
    ),
    "pm": ODC_ROLE_PRESETS["pm"].capabilities,
    "ba": (
        "doc:write",
        "doc:approve",
        "doc:baseline",
        "doc:comment",
        "docs:import_server",
        "docs:manage_folders",
        "req:write",
        "rtm:export",
        "copilot:publish",
        "learning:approve",
        "learning:submit_feedback",
        "export:download",
    ),
    "qc": (
        "doc:write",
        "doc:comment",
        "docs:import_server",
        "docs:manage_folders",
        "qa:etl",
        "qa:oracle",
        "qa:rca",
        "qa:run",
        "uat:write",
        "uat:signoff",
        "tracker:push",
        "export:download",
        "learning:submit_feedback",
    ),
    "tech_lead": (
        "doc:write",
        "doc:approve",
        "doc:baseline",
        "doc:comment",
        "docs:import_server",
        "docs:manage_folders",
        "adr:approve",
        "contract:approve",
        "release:waive",
        "learning:approve",
        "learning:submit_feedback",
        "code:sync",
        "export:download",
    ),
    "trainee": ODC_ROLE_PRESETS["trainee"].capabilities,
    "auditor": ODC_ROLE_PRESETS["auditor"].capabilities,
    "client": (
        "portal:only",
        "doc:read_approved",
        "doc:comment",
        "learning:submit_feedback",
        "uat:client_signoff",
        "export:download",
    ),
    "admin": ODC_ROLE_PRESETS["admin"].capabilities,
}

PERSONA_DEFAULT_ROUTES: Dict[str, str] = {
    "developer": "/app/overview",
    "pm": "/app/pm/release-gate",
    "ba": "/app/ba/requirements",
    "qc": "/app/qa/workbench",
    "tech_lead": "/app/docs?view=approvals",
    "trainee": ODC_ROLE_PRESETS["trainee"].default_route,
    "auditor": ODC_ROLE_PRESETS["auditor"].default_route,
    "client": "/app/portal",
    "admin": "/app/overview",
}

_CLIENT_ALLOWED_CAPABILITIES: frozenset[str] = frozenset(PERSONA_CAPABILITIES["client"])
_TRAINEE_ALLOWED_CAPABILITIES: frozenset[str] = TRAINEE_ALLOWED_CAPABILITIES
_AUDITOR_ALLOWED_CAPABILITIES: frozenset[str] = AUDITOR_ALLOWED_CAPABILITIES
_READER_INTERNAL_CAPABILITIES: frozenset[str] = frozenset(
    {"doc:read_approved", "export:download"}
)


def _normalize_persona_alias(persona: str) -> str:
    """Normalize persona alias inputs (e.g. ``tester`` -> ``qc``) via ``_PRESET_ALIASES``."""
    key = (persona or "").strip().lower()
    canonical = _PRESET_ALIASES.get(key, key)
    return canonical if canonical in PERSONA_CAPABILITIES else key

_auth_rate_limiter = SlidingWindowRateLimiter()
_RESET_CONFIRM_RATE_LIMIT = 5
_RESET_CONFIRM_WINDOW_SECONDS = 900.0
_RESET_CONFIRM_MAX_KEYS = 10_000
_reset_confirm_rate_lock = threading.Lock()
_reset_confirm_rate_buckets: Dict[str, List[float]] = {}


def reset_password_recovery_rate_limits() -> None:
    """Clear password-recovery confirmation rate-limit buckets (for test isolation)."""
    with _reset_confirm_rate_lock:
        _reset_confirm_rate_buckets.clear()


def _check_reset_confirm_rate_limit(client_ip: str, identifier: str) -> Tuple[bool, int]:
    """Sliding-window rate limit keyed by client IP + lowercased identifier (5 per 900s)."""
    now = time.monotonic()
    cutoff = now - _RESET_CONFIRM_WINDOW_SECONDS
    key = f"{(client_ip or 'unknown').strip().lower()}|{(identifier or '').strip().lower()}"
    with _reset_confirm_rate_lock:
        if len(_reset_confirm_rate_buckets) >= _RESET_CONFIRM_MAX_KEYS and key not in _reset_confirm_rate_buckets:
            stale_keys = [
                k
                for k, ts_list in _reset_confirm_rate_buckets.items()
                if not ts_list or ts_list[-1] <= cutoff
            ]
            for k in stale_keys:
                _reset_confirm_rate_buckets.pop(k, None)
            if len(_reset_confirm_rate_buckets) >= _RESET_CONFIRM_MAX_KEYS:
                oldest_key = next(iter(_reset_confirm_rate_buckets))
                _reset_confirm_rate_buckets.pop(oldest_key, None)

        timestamps = [t for t in _reset_confirm_rate_buckets.get(key, []) if t > cutoff]
        if len(timestamps) >= _RESET_CONFIRM_RATE_LIMIT:
            retry_after = max(1, int(_RESET_CONFIRM_WINDOW_SECONDS - (now - timestamps[0])) + 1)
            _reset_confirm_rate_buckets[key] = timestamps
            return False, retry_after
        timestamps.append(now)
        _reset_confirm_rate_buckets[key] = timestamps
        return True, 0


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

request_username_ctx: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "pb_request_username", default=None
)
request_role_ctx: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "pb_request_role", default=None
)
request_persona_ctx: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "pb_request_persona", default=None
)
request_capabilities_ctx: contextvars.ContextVar[Optional[Tuple[str, ...]]] = contextvars.ContextVar(
    "pb_request_capabilities", default=None
)
request_allowed_projects_ctx: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "pb_request_allowed_projects", default=None
)
request_auth_method_ctx: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "pb_request_auth_method", default=None
)
request_has_default_token_ctx: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pb_request_has_default_token", default=False
)


def get_current_request_auth_context() -> Dict[str, Any]:
    """Return current request IAM context propagated via ContextVars."""
    caps = request_capabilities_ctx.get()
    return {
        "username": request_username_ctx.get(),
        "role": request_role_ctx.get(),
        "primary_persona": request_persona_ctx.get(),
        "capabilities": list(caps) if caps is not None else [],
        "allowed_projects": request_allowed_projects_ctx.get(),
        "auth_method": request_auth_method_ctx.get(),
        "has_default_token": bool(request_has_default_token_ctx.get()),
    }

_MCP_ACCOUNT_EXTRA_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("email", "TEXT"),
    ("display_name", "TEXT"),
    ("password_hash", "TEXT"),
    ("status", "TEXT DEFAULT 'active'"),
    ("allowed_projects", "TEXT DEFAULT '*'"),
    ("failed_login_count", "INTEGER DEFAULT 0"),
    ("locked_until", "BIGINT DEFAULT 0"),
    ("last_login_at", "BIGINT"),
    ("updated_at", "BIGINT"),
    ("managed_by", "TEXT"),
    ("role_preset", "TEXT"),
    ("primary_project_id", "TEXT"),
    ("disabled_at", "BIGINT"),
    ("disabled_by", "TEXT"),
    ("disabled_reason", "TEXT"),
)

_schema_lock = threading.Lock()
_ensured_conn: Any = None
_ensured_db_url: Optional[str] = None


def _parse_bool(raw: Any, default: bool = False) -> bool:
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


def _parse_int(raw: Any, default: int) -> int:
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _mask_token(token: str) -> str:
    """Mask middle characters of API token for list views."""
    if not token:
        return ""
    if len(token) <= 8:
        return "********"
    return token[:4] + "*" * (len(token) - 8) + token[-4:]


def _hash_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest for bearer/session/PAT token storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _hash_password(password: str) -> str:
    """Hash password with PBKDF2-HMAC-SHA256 (310,000 iterations)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        _PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def _verify_password(password: str, stored_hash: Optional[str]) -> bool:
    """Verify password in constant time against PBKDF2-HMAC-SHA256 hash."""
    if not password or not stored_hash:
        return False
    try:
        parts = stored_hash.split("$")
        if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
            return False
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected_hex = parts[3]
        if iterations <= 0 or not salt or not expected_hex:
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            iterations,
        ).hex()
        return hmac.compare_digest(dk, expected_hex)
    except (ValueError, TypeError):
        return False


def _validate_password(password: Optional[str]) -> str:
    if not isinstance(password, str) or len(password) < _MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {_MIN_PASSWORD_LENGTH} characters long.",
        )
    return password


def _normalize_email(email: Optional[str]) -> Optional[str]:
    if email is None:
        return None
    cleaned = email.strip()
    if not cleaned:
        return None
    if not _EMAIL_RE.match(cleaned):
        raise HTTPException(status_code=400, detail="Invalid email address format.")
    return cleaned


def _ensure_email_unique(email: Optional[str], exclude_username: Optional[str] = None) -> None:
    if not email:
        return
    if exclude_username:
        existing = db.fetchone(
            "SELECT username FROM mcp_accounts WHERE LOWER(email) = LOWER(?) AND username != ?",
            (email, exclude_username),
        )
    else:
        existing = db.fetchone(
            "SELECT username FROM mcp_accounts WHERE LOWER(email) = LOWER(?)",
            (email,),
        )
    if existing:
        raise HTTPException(status_code=409, detail="Email address is already in use.")


def _lower_role(role_a: Optional[str], role_b: Optional[str]) -> str:
    ra = (role_a or "reader").strip().lower()
    rb = (role_b or "reader").strip().lower()
    if ra not in _ROLE_RANK:
        ra = "reader"
    if rb not in _ROLE_RANK:
        rb = "reader"
    return ra if _ROLE_RANK[ra] <= _ROLE_RANK[rb] else rb


def _intersect_scopes(scope_a: Optional[str], scope_b: Optional[str]) -> str:
    """Intersect two comma-separated scope strings ('*' = wildcard, '__none__' = empty)."""
    a = (scope_a or "*").strip() or "*"
    b = (scope_b or "*").strip() or "*"
    if a == "*":
        return b
    if b == "*":
        return a
    if a == "__none__" or b == "__none__":
        return "__none__"
    list_a = [item.strip() for item in a.split(",") if item.strip()]
    set_b = {item.strip() for item in b.split(",") if item.strip()}
    if "*" in list_a:
        return b
    if "*" in set_b:
        return a
    seen = set()
    intersected: List[str] = []
    for item in list_a:
        if item in set_b and item not in seen:
            seen.add(item)
            intersected.append(item)
    return ",".join(intersected) if intersected else "__none__"


def is_project_allowed(project_id: Optional[str], allowed_projects_str: Optional[str]) -> bool:
    """Check if project_id (or its base project / project@source before ':branch') is permitted."""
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


def _is_trusted_proxy(peer_ip: Optional[str], raw_trusted: str) -> bool:
    if not peer_ip or not raw_trusted:
        return False
    entries = [item.strip() for item in raw_trusted.split(",") if item.strip()]
    if not entries:
        return False
    clean_peer = peer_ip.split("%", 1)[0].strip()
    try:
        peer_addr = ipaddress.ip_address(clean_peer)
    except ValueError:
        return clean_peer in entries
    for entry in entries:
        if entry == clean_peer:
            return True
        try:
            if "/" in entry:
                if peer_addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif peer_addr == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def _client_ip(request: Optional[Request]) -> Optional[str]:
    if not request:
        return None
    peer_host = str(request.client.host)[:64] if (request.client and request.client.host) else None
    trusted_proxies = (os.getenv("PB_TRUSTED_PROXIES") or "").strip()
    if peer_host and trusted_proxies and _is_trusted_proxy(peer_host, trusted_proxies):
        xff = request.headers.get("X-Forwarded-For", "").strip()
        if xff:
            hops = [h.strip() for h in xff.split(",") if h.strip()]
            # Walk right-to-left skipping trusted proxy hops so client-injected leftmost IPs are not trusted.
            for hop in reversed(hops):
                if not _is_trusted_proxy(hop, trusted_proxies):
                    return hop[:64]
            if hops:
                return hops[0][:64]
    return peer_host


def _user_agent(request: Optional[Request]) -> Optional[str]:
    if not request:
        return None
    ua = request.headers.get("User-Agent", "").strip()
    return ua[:512] if ua else None


def _execute_rowcount(sql: str, params: tuple = ()) -> int:
    res = db.execute(sql, params)
    if db.is_postgres:
        return int(getattr(db, "_last_rowcount", 0) or 0)
    return int(getattr(res, "rowcount", 0) or 0)


def ensure_auth_schema() -> None:
    """Idempotently ensure full IAM tables and mcp_accounts columns exist on active DB."""
    global _ensured_conn, _ensured_db_url
    db.connect()
    current_url = getattr(env, "database_url", None)
    if db.conn is _ensured_conn and current_url == _ensured_db_url:
        return

    with _schema_lock:
        db.connect()
        current_url = getattr(env, "database_url", None)
        if db.conn is _ensured_conn and current_url == _ensured_db_url:
            return

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS mcp_accounts (
                username TEXT PRIMARY KEY,
                token TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL,
                allowed_tools TEXT,
                created_at INTEGER NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_sessions (
                session_id TEXT PRIMARY KEY,
                token_hash TEXT UNIQUE NOT NULL,
                username TEXT NOT NULL,
                ip_address TEXT,
                user_agent TEXT,
                created_at BIGINT NOT NULL,
                expires_at BIGINT NOT NULL,
                last_seen_at BIGINT NOT NULL,
                revoked_at BIGINT
            )
            """
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_username ON auth_sessions(username)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires ON auth_sessions(expires_at)")

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_api_keys (
                key_id TEXT PRIMARY KEY,
                key_prefix TEXT NOT NULL,
                token_hash TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                username TEXT NOT NULL,
                role_scope TEXT NOT NULL,
                allowed_tools TEXT DEFAULT '*',
                allowed_projects TEXT DEFAULT '*',
                expires_at BIGINT,
                last_used_at BIGINT,
                created_at BIGINT NOT NULL,
                revoked_at BIGINT
            )
            """
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_auth_api_keys_username ON auth_api_keys(username)")

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_audit_logs (
                id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                actor_username TEXT,
                target_username TEXT,
                ip_address TEXT,
                user_agent TEXT,
                status TEXT NOT NULL,
                details TEXT,
                created_at BIGINT NOT NULL
            )
            """
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_auth_audit_logs_created ON auth_audit_logs(created_at)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_auth_audit_logs_event ON auth_audit_logs(event_type)")

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL,
                updated_at BIGINT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS account_persona_profiles (
                username TEXT PRIMARY KEY,
                primary_persona TEXT NOT NULL DEFAULT 'developer',
                allowed_personas_json TEXT NOT NULL DEFAULT '["developer"]',
                capabilities_json TEXT NOT NULL DEFAULT '[]',
                default_route TEXT DEFAULT '/app/overview',
                ui_preferences_json TEXT DEFAULT '{}',
                updated_at BIGINT NOT NULL
            )
            """
        )

        if db.is_postgres:
            for col_name, col_def in _MCP_ACCOUNT_EXTRA_COLUMNS:
                db.execute(f"ALTER TABLE mcp_accounts ADD COLUMN IF NOT EXISTS {col_name} {col_def}")
        else:
            cols_rows = db.fetchall("PRAGMA table_info(mcp_accounts)")
            existing_cols = {r.get("name") for r in cols_rows if r.get("name")}
            for col_name, col_def in _MCP_ACCOUNT_EXTRA_COLUMNS:
                if col_name not in existing_cols:
                    db.execute(f"ALTER TABLE mcp_accounts ADD COLUMN {col_name} {col_def}")

        db.commit()
        ensure_project_memberships_schema()
        _ensured_conn = db.conn
        _ensured_db_url = current_url


def _log_audit(
    event_type: str,
    status: str,
    *,
    actor_username: Optional[str] = None,
    target_username: Optional[str] = None,
    request: Optional[Request] = None,
    details: Optional[Any] = None,
) -> None:
    try:
        ensure_auth_schema()
        audit_id = f"aud_{secrets.token_hex(12)}"
        now = int(time.time())
        if isinstance(details, (dict, list)):
            details_str = json.dumps(details)
        elif details is not None:
            details_str = str(details)
        else:
            details_str = None

        db.execute(
            """
            INSERT INTO auth_audit_logs (
                id, event_type, actor_username, target_username,
                ip_address, user_agent, status, details, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                event_type,
                actor_username,
                target_username,
                _client_ip(request),
                _user_agent(request),
                status,
                details_str,
                now,
            ),
        )
        db.commit()
    except Exception as exc:
        logger.debug(f"[AUTH] Audit logging skipped for {event_type}: {exc}")


def _read_db_auth_settings() -> Dict[str, str]:
    ensure_auth_schema()
    rows = db.fetchall("SELECT setting_key, setting_value FROM auth_settings")
    return {
        str(r["setting_key"]): str(r["setting_value"])
        for r in rows
        if r.get("setting_key") is not None
    }


def _is_rest_auth_required() -> bool:
    """Resolve runtime PB_REQUIRE_REST_AUTH (env overrides take precedence for test isolation)."""
    if is_odc_local_only():
        return True
    env_val = os.getenv("PB_REQUIRE_REST_AUTH")
    if env_val is not None:
        return _parse_bool(env_val, False)
    try:
        db_map = _read_db_auth_settings()
        if "require_rest_auth" in db_map:
            return _parse_bool(db_map["require_rest_auth"], False)
    except Exception:
        pass
    return bool(getattr(env, "require_rest_auth", False))


def _get_auth_settings() -> Dict[str, Any]:
    db_map = _read_db_auth_settings()

    if "allow_registration" in db_map:
        allow_reg = _parse_bool(db_map["allow_registration"], True)
    elif os.getenv("PB_ALLOW_REGISTRATION") is not None:
        allow_reg = _parse_bool(os.getenv("PB_ALLOW_REGISTRATION"), True)
    else:
        allow_reg = bool(getattr(env, "allow_registration", True))

    if "default_signup_role" in db_map:
        raw_role = db_map["default_signup_role"].strip().lower()
    elif os.getenv("PB_DEFAULT_SIGNUP_ROLE") is not None:
        raw_role = (os.getenv("PB_DEFAULT_SIGNUP_ROLE") or "collaborator").strip().lower()
    else:
        raw_role = str(getattr(env, "default_signup_role", "collaborator")).strip().lower()
    default_role = raw_role if raw_role in ("collaborator", "reader") else "collaborator"

    if "session_ttl_hours" in db_map:
        ttl_hours = max(1, _parse_int(db_map["session_ttl_hours"], 24))
    elif os.getenv("PB_SESSION_TTL_HOURS") is not None:
        ttl_hours = max(1, _parse_int(os.getenv("PB_SESSION_TTL_HOURS"), 24))
    else:
        ttl_hours = max(1, _parse_int(getattr(env, "session_ttl_hours", 24), 24))

    require_rest = _is_rest_auth_required()
    allow_reg, require_rest = apply_odc_auth_locks(allow_reg, require_rest)

    return {
        "allow_registration": allow_reg,
        "default_signup_role": default_role,
        "session_ttl_hours": ttl_hours,
        "require_rest_auth": require_rest,
    }


def sync_auth_settings_on_startup() -> None:
    """Apply persisted auth_settings overrides into os.environ and runtime config on startup."""
    try:
        db_map = _read_db_auth_settings()
        if is_odc_local_only():
            os.environ["PB_REQUIRE_REST_AUTH"] = "true"
            env.require_rest_auth = True
            os.environ["PB_ALLOW_REGISTRATION"] = "false"
            env.allow_registration = False
        else:
            if "require_rest_auth" in db_map:
                val = _parse_bool(db_map["require_rest_auth"], False)
                os.environ["PB_REQUIRE_REST_AUTH"] = "true" if val else "false"
                env.require_rest_auth = val
            if "allow_registration" in db_map:
                val = _parse_bool(db_map["allow_registration"], True)
                os.environ["PB_ALLOW_REGISTRATION"] = "true" if val else "false"
                env.allow_registration = val
        if "default_signup_role" in db_map:
            role_val = db_map["default_signup_role"].strip().lower()
            if role_val in ("collaborator", "reader"):
                os.environ["PB_DEFAULT_SIGNUP_ROLE"] = role_val
                env.default_signup_role = role_val
        if "session_ttl_hours" in db_map:
            ttl_val = max(1, _parse_int(db_map["session_ttl_hours"], 24))
            os.environ["PB_SESSION_TTL_HOURS"] = str(ttl_val)
            env.session_ttl_hours = ttl_val
    except Exception as exc:
        logger.debug(f"[AUTH] Failed to sync auth settings on startup: {exc}")


def init_default_admin() -> None:
    """Seed default admin account if mcp_accounts is empty."""
    ensure_auth_schema()
    try:
        row = db.fetchone("SELECT COUNT(*) AS cnt FROM mcp_accounts")
        count = int((row or {}).get("cnt") or 0)
        if count == 0:
            ts = int(time.time())
            db.execute(
                """
                INSERT INTO mcp_accounts (
                    username, token, role, allowed_tools, allowed_projects,
                    status, failed_login_count, locked_until, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'active', 0, 0, ?, ?)
                ON CONFLICT (username) DO NOTHING
                """,
                ("admin", "pb_tok_admin", "admin", "*", "*", ts, ts),
            )
            db.commit()
    except Exception as exc:
        logger.warning(f"[AUTH] Failed to initialize default admin account: {exc}")


def init_auth_system() -> None:
    """Initialize auth schema, default admin account, and persisted settings."""
    _auth_rate_limiter.reset()
    reset_password_recovery_rate_limits()
    ensure_auth_schema()
    init_default_admin()
    sync_auth_settings_on_startup()


# Automatically initialize schema & default admin when route module loads
try:
    init_auth_system()
except Exception:
    pass


def extract_bearer_token(
    request: Optional[Request], *, allow_query: bool = False
) -> Optional[str]:
    """Extract token from Authorization Bearer header, pb_session cookie, or (when opted in) query params."""
    if not request:
        return None
    auth_header = request.headers.get("Authorization", "")
    token = None
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    if not token and allow_query:
        token = request.query_params.get("token") or request.query_params.get("api_key")
        if token:
            token = token.strip()
    if not token:
        cookie_tok = request.cookies.get("pb_session")
        if cookie_tok:
            token = cookie_tok.strip()
    return token or None


def _safe_json_list(raw: Any) -> List[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except Exception:
        pass
    return []


def _safe_json_dict(raw: Any) -> Dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, dict):
            return dict(parsed)
    except Exception:
        pass
    return {}


def _clamp_persona_capabilities(
    raw_caps: List[str],
    *,
    primary_persona: str,
    effective_role: str,
    ensure_unprofiled_client_defaults: bool = False,
) -> List[str]:
    """Enforce strict `portal:only` client boundary and base/PAT role ceilings."""
    if primary_persona == "client":
        filtered = [c for c in raw_caps if c in _CLIENT_ALLOWED_CAPABILITIES]
        if "portal:only" not in filtered:
            filtered.insert(0, "portal:only")
        if effective_role == "reader" and ensure_unprofiled_client_defaults:
            for required_cap in ("doc:comment", "uat:client_signoff"):
                if required_cap not in filtered:
                    filtered.append(required_cap)
        return list(dict.fromkeys(filtered))

    cleaned = [c for c in raw_caps if c != "portal:only"]
    if effective_role == "reader":
        if primary_persona == "trainee":
            allowed_caps = _TRAINEE_ALLOWED_CAPABILITIES
        elif primary_persona == "auditor":
            allowed_caps = _AUDITOR_ALLOWED_CAPABILITIES
        else:
            allowed_caps = _READER_INTERNAL_CAPABILITIES
        return list(dict.fromkeys(c for c in cleaned if c in allowed_caps))
    if effective_role == "collaborator":
        return list(
            dict.fromkeys(
                c for c in cleaned if c not in COLLABORATOR_FORBIDDEN_CAPABILITIES
            )
        )
    return list(dict.fromkeys(cleaned))


def _load_persona_profile_row(username: Optional[str]) -> Optional[Dict[str, Any]]:
    if not username:
        return None
    try:
        return db.fetchone(
            """
            SELECT
                username, primary_persona, allowed_personas_json,
                capabilities_json, default_route, ui_preferences_json, updated_at
            FROM account_persona_profiles
            WHERE username = ?
            """,
            (username,),
        )
    except Exception:
        return None


def _resolve_persona_for_account(
    username: Optional[str],
    user_role: str,
    effective_role: str,
    profile_row: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Resolve effective persona, allowed_personas, capabilities, default_route, and ui_preferences.

    Implements Q4 Locked Option A:
    - Unprofiled `reader` defaults to `primary_persona="client"` with `portal:only` capabilities.
    - Unprofiled `admin` / `collaborator` defaults to `primary_persona="developer"`.
    - Down-scoped `effective_role == "reader"` (including `pb_pat_*` `role_scope="reader"`)
      strictly caps capabilities so `capabilities_json` can never escalate above `reader`.
    """
    base_role = (user_role or "reader").strip().lower()
    eff_role = (effective_role or base_role or "reader").strip().lower()
    if profile_row is None and username:
        profile_row = _load_persona_profile_row(username)

    if profile_row is None:
        if base_role == "reader":
            primary_persona = "client"
            allowed_personas = ["client"]
            raw_caps = list(PERSONA_CAPABILITIES["client"])
            default_route = PERSONA_DEFAULT_ROUTES["client"]
        elif base_role == "admin":
            primary_persona = "developer"
            allowed_personas = ["developer", "admin"]
            raw_caps = list(PERSONA_CAPABILITIES["admin"])
            default_route = PERSONA_DEFAULT_ROUTES["developer"]
        else:
            primary_persona = "developer"
            allowed_personas = ["developer"]
            raw_caps = list(PERSONA_CAPABILITIES["developer"])
            default_route = PERSONA_DEFAULT_ROUTES["developer"]
        ui_preferences: Dict[str, Any] = {}
        has_profile = False
    else:
        has_profile = True
        cand_persona = _normalize_persona_alias(profile_row.get("primary_persona") or "")
        if cand_persona not in PERSONA_CAPABILITIES:
            cand_persona = "client" if base_role == "reader" else "developer"
        primary_persona = cand_persona

        parsed_allowed = [
            _normalize_persona_alias(p)
            for p in _safe_json_list(profile_row.get("allowed_personas_json"))
            if _normalize_persona_alias(p) in PERSONA_CAPABILITIES
        ]
        if not parsed_allowed:
            parsed_allowed = [primary_persona]
        elif primary_persona not in parsed_allowed:
            parsed_allowed.insert(0, primary_persona)
        allowed_personas = list(dict.fromkeys(parsed_allowed))

        parsed_caps = _safe_json_list(profile_row.get("capabilities_json"))
        if not parsed_caps:
            if eff_role == "admin" and primary_persona != "client":
                raw_caps = list(PERSONA_CAPABILITIES["admin"])
            else:
                raw_caps = list(PERSONA_CAPABILITIES.get(primary_persona, PERSONA_CAPABILITIES["developer"]))
        else:
            raw_caps = list(dict.fromkeys(parsed_caps))

        default_route = (
            (profile_row.get("default_route") or "").strip()
            or PERSONA_DEFAULT_ROUTES.get(primary_persona, "/app/overview")
        )
        ui_preferences = _safe_json_dict(profile_row.get("ui_preferences_json"))

    # Enforce strict `portal:only` boundary & role ceilings (never let capabilities_json escalate).
    eff_caps = _clamp_persona_capabilities(
        raw_caps,
        primary_persona=primary_persona,
        effective_role=eff_role,
        ensure_unprofiled_client_defaults=not has_profile,
    )

    if eff_role == "reader":
        # Non-client reader cannot keep admin/internal persona write routes in allowed_personas
        if primary_persona == "client":
            allowed_personas = ["client"]

    return {
        "primary_persona": primary_persona,
        "active_persona": primary_persona,
        "allowed_personas": allowed_personas,
        "capabilities": eff_caps,
        "default_route": default_route,
        "ui_preferences": ui_preferences,
        "has_persona_profile": has_profile,
    }


def _build_account_dict(
    row: Dict[str, Any],
    *,
    auth_method: str,
    session_id: Optional[str] = None,
    credential_id: Optional[str] = None,
    effective_role: Optional[str] = None,
    effective_allowed_tools: Optional[str] = None,
    effective_allowed_projects: Optional[str] = None,
    user_role: Optional[str] = None,
    persona_row: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    username = row.get("username")
    account_token = row.get("account_token") if "account_token" in row else row.get("token")
    status = (row.get("status") or "active").strip().lower()
    base_role = (user_role or row.get("user_role") or row.get("role") or "reader").strip().lower()
    role = (effective_role or base_role or "reader").strip().lower()
    allowed_tools = (
        effective_allowed_tools
        if effective_allowed_tools is not None
        else (row.get("allowed_tools") or "*")
    )
    allowed_projects = (
        effective_allowed_projects
        if effective_allowed_projects is not None
        else (row.get("allowed_projects") or "*")
    )
    persona_info = _resolve_persona_for_account(
        username,
        user_role=base_role,
        effective_role=role,
        profile_row=persona_row,
    )
    eff_cred_id = credential_id or session_id or (f"acct_tok:{username}" if username else None)
    account: Dict[str, Any] = {
        "username": username,
        "role": role,
        "allowed_tools": allowed_tools,
        "allowed_projects": allowed_projects,
        "email": row.get("email"),
        "display_name": row.get("display_name"),
        "status": status,
        "has_password": bool(row.get("password_hash")),
        "has_default_token": bool(account_token == _DEFAULT_SEED_TOKEN),
        "auth_method": auth_method,
        "credential_id": eff_cred_id,
        "primary_persona": persona_info["primary_persona"],
        "active_persona": persona_info["active_persona"],
        "allowed_personas": persona_info["allowed_personas"],
        "capabilities": persona_info["capabilities"],
        "default_route": persona_info["default_route"],
        "ui_preferences": persona_info["ui_preferences"],
        "role_preset": row.get("role_preset"),
        "managed_by": row.get("managed_by"),
        "primary_project_id": row.get("primary_project_id"),
    }
    if session_id is not None:
        account["session_id"] = session_id
    account["project_memberships"] = build_effective_memberships_map(account)
    return account


def _resolve_token(
    token: Optional[str],
    *,
    allow_suspended: bool = False,
    touch_timestamps: bool = True,
) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    ensure_auth_schema()
    now = int(time.time())

    if token.startswith("pb_sess_"):
        token_hash = _hash_token(token)
        row = db.fetchone(
            """
            SELECT
                s.session_id, s.expires_at, s.revoked_at,
                a.username, a.token AS account_token, a.role,
                a.allowed_tools, a.allowed_projects, a.email,
                a.display_name, a.password_hash, a.status,
                a.managed_by, a.role_preset, a.primary_project_id
            FROM auth_sessions s
            JOIN mcp_accounts a ON a.username = s.username
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        )
        if not row:
            return None
        if row.get("revoked_at") is not None or int(row.get("expires_at") or 0) <= now:
            return None
        status = (row.get("status") or "active").strip().lower()
        if status == "disabled":
            return None
        if status != "active":
            if allow_suspended:
                return _build_account_dict(
                    row,
                    auth_method="session",
                    session_id=row.get("session_id"),
                    credential_id=row.get("session_id"),
                )
            return None
        if touch_timestamps:
            db.execute(
                "UPDATE auth_sessions SET last_seen_at = ? WHERE session_id = ?",
                (now, row["session_id"]),
            )
            db.commit()
        return _build_account_dict(
            row,
            auth_method="session",
            session_id=row.get("session_id"),
            credential_id=row.get("session_id"),
        )

    if token.startswith("pb_pat_"):
        token_hash = _hash_token(token)
        row = db.fetchone(
            """
            SELECT
                k.key_id, k.role_scope,
                k.allowed_tools AS key_allowed_tools,
                k.allowed_projects AS key_allowed_projects,
                k.expires_at, k.revoked_at,
                a.username, a.token AS account_token, a.role AS user_role,
                a.allowed_tools AS user_allowed_tools,
                a.allowed_projects AS user_allowed_projects,
                a.email, a.display_name, a.password_hash, a.status,
                a.managed_by, a.role_preset, a.primary_project_id
            FROM auth_api_keys k
            JOIN mcp_accounts a ON a.username = k.username
            WHERE k.token_hash = ?
            """,
            (token_hash,),
        )
        if not row:
            return None
        if row.get("revoked_at") is not None:
            return None
        exp = row.get("expires_at")
        if exp is not None and int(exp) <= now:
            return None
        status = (row.get("status") or "active").strip().lower()
        if status == "disabled":
            return None
        eff_role = _lower_role(row.get("role_scope"), row.get("user_role"))
        eff_tools = _intersect_scopes(row.get("key_allowed_tools"), row.get("user_allowed_tools"))
        eff_projects = _intersect_scopes(
            row.get("key_allowed_projects"),
            row.get("user_allowed_projects"),
        )
        if status != "active":
            if allow_suspended:
                return _build_account_dict(
                    row,
                    auth_method="api_key",
                    credential_id=row.get("key_id"),
                    effective_role=eff_role,
                    effective_allowed_tools=eff_tools,
                    effective_allowed_projects=eff_projects,
                    user_role=row.get("user_role"),
                )
            return None
        if touch_timestamps:
            db.execute(
                "UPDATE auth_api_keys SET last_used_at = ? WHERE key_id = ?",
                (now, row["key_id"]),
            )
            db.commit()
        return _build_account_dict(
            row,
            auth_method="api_key",
            credential_id=row.get("key_id"),
            effective_role=eff_role,
            effective_allowed_tools=eff_tools,
            effective_allowed_projects=eff_projects,
            user_role=row.get("user_role"),
        )

    row = db.fetchone(
        """
        SELECT
            username, token AS account_token, role,
            allowed_tools, allowed_projects, email,
            display_name, password_hash, status,
            managed_by, role_preset, primary_project_id
        FROM mcp_accounts
        WHERE token = ?
        """,
        (token,),
    )
    if not row:
        return None
    status = (row.get("status") or "active").strip().lower()
    if status == "disabled":
        return None
    if status != "active" and not allow_suspended:
        return None
    return _build_account_dict(
        row,
        auth_method="account_token",
        credential_id=f"acct_tok:{row['username']}",
    )


def get_authenticated_account(request: Optional[Request]) -> Optional[Dict[str, Any]]:
    """Look up authenticated active account via session, PAT API key, or primary token."""
    token = extract_bearer_token(request)
    if not token:
        return None
    try:
        return _resolve_token(token, allow_suspended=False, touch_timestamps=True)
    except Exception as exc:
        logger.debug(f"[AUTH] Token lookup error: {exc}")
        return None


def require_authenticated_user(request: Request) -> Dict[str, Any]:
    """Require any valid active authenticated user (admin, collaborator, or reader)."""
    token = extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    account = _resolve_token(token, allow_suspended=True, touch_timestamps=True)
    if not account or account.get("status") == "disabled":
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    if account.get("status") == "suspended":
        raise HTTPException(status_code=403, detail="Account is suspended.")
    return account


def is_admin_account(account: Optional[Dict[str, Any]]) -> bool:
    """Return True if ``account`` represents a global admin account."""
    if not isinstance(account, dict):
        return False
    return str(account.get("role") or "").strip().lower() == "admin"


def _check_admin_auth(request: Optional[Request]) -> bool:
    """Check if the incoming request provides a valid active admin credential."""
    account = get_authenticated_account(request)
    return is_admin_account(account)


def _enforce_rest_auth_if_configured(
    request: Optional[Request],
    *,
    project_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Enforce admin authorization on admin routes.

    When PB_REQUIRE_REST_AUTH is enabled, requires valid admin credentials (401/403).
    Even when PB_REQUIRE_REST_AUTH is disabled, rejects authenticated non-admin callers
    with 403 while preserving anonymous backward compatibility for legacy callers/tests.
    When ``project_id`` is supplied for an authenticated admin actor, attaches
    ``effective_project_role``, ``effective_project_capabilities``, and
    ``project_membership_role`` onto a shallow copy of the returned actor dict.
    """
    ensure_auth_schema()
    account = get_authenticated_account(request)
    if _is_rest_auth_required():
        if not account:
            raise HTTPException(
                status_code=401,
                detail="Authentication required: Valid admin token required.",
            )
        if account.get("role") != "admin":
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Admin role required.",
            )
    elif account and account.get("role") != "admin":
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Admin role required.",
        )

    if account and isinstance(project_id, str) and project_id.strip():
        clean_pid = project_id.strip()
        eff_role, eff_caps, membership_role = resolve_project_auth_context(
            account, clean_pid
        )
        if membership_role is None:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: Account is not authorized for project '{clean_pid}'.",
            )
        account = dict(account)
        account["effective_project_role"] = eff_role
        account["effective_project_capabilities"] = sorted(eff_caps)
        account["project_membership_role"] = membership_role
    return account


def _record_capability_denial(
    account: Optional[Dict[str, Any]],
    request: Optional[Request],
    *,
    project_id: Optional[str],
    source_id: Optional[str],
    reason: str,
    detail: str,
) -> None:
    actor_user = (account or {}).get("username") or "anonymous"
    actor_role = (account or {}).get("role") or "anonymous"
    actor_persona = (account or {}).get("primary_persona") or "developer"
    auth_method = (account or {}).get("auth_method") or "none"
    cred_id = (account or {}).get("credential_id")
    _log_audit(
        "capability_denied",
        "denied",
        actor_username=actor_user,
        request=request,
        details={
            "reason": reason,
            "detail": detail,
            "project_id": project_id,
            "source_id": source_id,
        },
    )
    try:
        hook = get_audit_hook()
        if isinstance(hook, NoOpAuditHook):
            return
        eff_proj = (project_id or "").strip()
        if not eff_proj:
            if is_multi_db_enabled():
                return
            eff_proj = "__global__"
        elif eff_proj == "__global__" and is_multi_db_enabled():
            return
        hook.record_audit(
            project_id=eff_proj,
            entity_type="iam_access",
            entity_key=actor_user,
            action="capability_denied",
            actor_username=actor_user,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id=(source_id or "__default__"),
            status="denied",
            summary=detail,
            after_state={"reason": reason, "project_id": project_id, "source_id": source_id},
            credential_id=cred_id,
            ip_address=_client_ip(request),
            user_agent=_user_agent(request),
        )
    except Exception:
        pass


def _require_capability(
    request: Optional[Request],
    min_role: str = "reader",
    capability: Optional[str] = None,
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
    block_default_seed_token: bool = False,
    disallow_seed_token: bool = False,
    require_auth: bool = False,
) -> Optional[Dict[str, Any]]:
    """Enforce role rank, capability, project scope, and seed-token guard.

    When `PB_REQUIRE_REST_AUTH=true`, `require_auth=True`, or an account credential is
    present, enforces all RBAC/capability/tenant checks and records a 403 audit log
    on denials. Preserves anonymous backward compatibility when `PB_REQUIRE_REST_AUTH=false`
    and no account credential is provided.
    """
    ensure_auth_schema()
    token = extract_bearer_token(request)
    account: Optional[Dict[str, Any]] = None
    if token:
        account = _resolve_token(token, allow_suspended=True, touch_timestamps=True)
        if account and account.get("status") == "disabled":
            raise HTTPException(status_code=401, detail="Invalid or expired token.")
        if account and account.get("status") == "suspended":
            raise HTTPException(status_code=403, detail="Account is suspended.")

    must_auth = _is_rest_auth_required() or bool(require_auth)
    if not account:
        if must_auth:
            detail = "Invalid or expired token." if token else "Authentication required."
            raise HTTPException(status_code=401, detail=detail)
        if token:
            # Explicit invalid token provided even when REST auth is optional: deny 401.
            raise HTTPException(status_code=401, detail="Invalid or expired token.")
        return None

    disallow_seed = bool(block_default_seed_token or disallow_seed_token)
    if disallow_seed and account.get("has_default_token"):
        detail = (
            "Permission denied: Default seed token cannot be used for governance "
            "approval or signing actions. Rotate the admin token first."
        )
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=source_id,
            reason="default_seed_token_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    allowed_projects_str = (account.get("allowed_projects") or "*").strip() or "*"
    if allowed_projects_str == "__none__":
        detail = "Permission denied: Account has no allowed projects ('__none__')."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=source_id,
            reason="project_scope_none",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    eff_proj_raw = (project_id or "").strip()
    eff_source_raw = (source_id or "").strip()
    if eff_proj_raw and eff_source_raw and eff_source_raw != "__default__" and "@" not in eff_proj_raw:
        base_and_branch = eff_proj_raw.split(":", 1)
        if len(base_and_branch) == 2:
            eff_proj_or_composite = f"{base_and_branch[0]}@{eff_source_raw}:{base_and_branch[1]}"
        else:
            eff_proj_or_composite = f"{eff_proj_raw}@{eff_source_raw}"
    else:
        eff_proj_or_composite = eff_proj_raw

    if allowed_projects_str != "*":
        if not eff_proj_or_composite:
            detail = "Permission denied: Explicit project_id is required for project-scoped accounts."
            _record_capability_denial(
                account,
                request,
                project_id=project_id,
                source_id=source_id,
                reason="omitted_project_id",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)
        if not is_project_allowed(eff_proj_or_composite, allowed_projects_str):
            detail = f"Permission denied: Account is not authorized for project '{eff_proj_or_composite}'."
            _record_capability_denial(
                account,
                request,
                project_id=project_id,
                source_id=source_id,
                reason="project_not_allowed",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)

    resolved_account = dict(account)
    membership_role: Optional[str] = None
    if eff_proj_or_composite:
        eff_role, eff_caps, membership_role = resolve_project_auth_context(
            account, eff_proj_or_composite
        )
        if membership_role is None:
            detail = f"Permission denied: Account is not authorized for project '{eff_proj_or_composite}'."
            _record_capability_denial(
                account,
                request,
                project_id=project_id,
                source_id=source_id,
                reason="project_not_allowed",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)
        eff_caps = _expand_effective_read_caps(resolved_account, eff_caps)
        resolved_account["effective_project_role"] = eff_role
        resolved_account["effective_project_capabilities"] = sorted(eff_caps)
        resolved_account["project_membership_role"] = membership_role
    else:
        eff_role = (account.get("role") or "reader").strip().lower()
        eff_caps = set(account.get("capabilities") or [])

    req_min_role = (min_role or "reader").strip().lower()
    if _ROLE_RANK.get(eff_role, 0) < _ROLE_RANK.get(req_min_role, 1):
        if membership_role in ("kb_reader", "doc_reader"):
            reason = f"{membership_role}_restricted"
            detail = (
                f"Permission denied: Project membership '{membership_role}' is read-only "
                f"(minimum role '{req_min_role}' required)."
            )
        else:
            reason = "insufficient_role"
            detail = f"Permission denied: Minimum role '{req_min_role}' required."
        _record_capability_denial(
            resolved_account,
            request,
            project_id=project_id,
            source_id=source_id,
            reason=reason,
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    if capability:
        has_cap = (capability in eff_caps) or (
            eff_role == "admin" and capability != "portal:only"
        )
        if not has_cap:
            if membership_role in ("kb_reader", "doc_reader"):
                reason = f"{membership_role}_restricted"
                detail = (
                    f"Permission denied: Project membership '{membership_role}' does not grant "
                    f"capability '{capability}'."
                )
            else:
                reason = "missing_capability"
                detail = f"Permission denied: Missing required capability '{capability}'."
            _record_capability_denial(
                resolved_account,
                request,
                project_id=project_id,
                source_id=source_id,
                reason=reason,
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)

    return resolved_account


require_capability = _require_capability


def _create_session(
    username: str,
    request: Optional[Request],
    response: Optional[Response],
    *,
    remember_me: bool = False,
) -> Tuple[str, str, int]:
    now = int(time.time())
    settings = _get_auth_settings()
    ttl_hours = int(settings["session_ttl_hours"])
    ttl_seconds = (30 * 24 * 3600) if remember_me else (ttl_hours * 3600)
    expires_at = now + ttl_seconds
    session_id = f"sess_{secrets.token_hex(12)}"
    raw_sess_token = f"pb_sess_{secrets.token_hex(16)}"
    token_hash = _hash_token(raw_sess_token)

    db.execute(
        """
        INSERT INTO auth_sessions (
            session_id, token_hash, username, ip_address, user_agent,
            created_at, expires_at, last_seen_at, revoked_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
        """,
        (
            session_id,
            token_hash,
            username,
            _client_ip(request),
            _user_agent(request),
            now,
            expires_at,
            now,
        ),
    )
    db.commit()

    if response is not None:
        is_https = bool(request is not None and request.url.scheme == "https")
        response.set_cookie(
            key="pb_session",
            value=raw_sess_token,
            httponly=True,
            samesite="lax",
            secure=is_https,
            max_age=ttl_seconds,
            path="/",
        )
    return session_id, raw_sess_token, expires_at


def _count_other_active_admins(exclude_username: str) -> int:
    row = db.fetchone(
        """
        SELECT COUNT(*) AS cnt
        FROM mcp_accounts
        WHERE role = 'admin'
          AND COALESCE(NULLIF(status, ''), 'active') = 'active'
          AND username != ?
        """,
        (exclude_username,),
    )
    return int((row or {}).get("cnt") or 0)


def _load_account_row_by_username(username: str) -> Optional[Dict[str, Any]]:
    return db.fetchone(
        """
        SELECT
            username, token AS account_token, role, allowed_tools, allowed_projects,
            email, display_name, password_hash, status, failed_login_count,
            locked_until, last_login_at, created_at, updated_at,
            managed_by, role_preset, primary_project_id,
            disabled_at, disabled_by, disabled_reason
        FROM mcp_accounts
        WHERE username = ?
        """,
        (username,),
    )


class AccountRequest(BaseModel):
    username: str
    token: Optional[str] = None
    role: str  # 'admin', 'collaborator', 'reader'
    allowed_tools: Optional[str] = "*"
    allowed_projects: Optional[str] = "*"
    email: Optional[str] = None
    display_name: Optional[str] = None
    password: Optional[str] = None
    status: Optional[str] = None
    primary_persona: Optional[str] = None


class PersonaProfileUpdateRequest(BaseModel):
    primary_persona: Optional[str] = None
    allowed_personas: Optional[List[str]] = None
    allowed_personas_json: Optional[Union[List[str], str]] = None
    capabilities: Optional[List[str]] = None
    capabilities_json: Optional[Union[List[str], str]] = None
    default_route: Optional[str] = None
    ui_preferences: Optional[Dict[str, Any]] = None
    ui_preferences_json: Optional[Union[Dict[str, Any], str]] = None
    project_id: Optional[str] = None


class ActivePersonaSwitchRequest(BaseModel):
    persona: Optional[str] = None
    primary_persona: Optional[str] = None


class LoginRequest(BaseModel):
    identifier: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    token: Optional[str] = None
    remember_me: bool = False


class RegisterRequest(BaseModel):
    username: str
    email: Optional[str] = None
    display_name: Optional[str] = None
    password: str


class ProfileUpdateRequest(BaseModel):
    display_name: Optional[str] = None
    email: Optional[str] = None


class ChangePasswordRequest(BaseModel):
    current_password: Optional[str] = None
    new_password: str
    revoke_other_sessions: bool = True


class CreateApiKeyRequest(BaseModel):
    name: str
    expires_in_days: Optional[int] = None
    allowed_tools: str = "*"
    allowed_projects: str = "*"
    role_scope: Optional[str] = None


class AccountStatusRequest(BaseModel):
    status: str


class OffboardAccountRequest(BaseModel):
    reason: str = ""


class ResetPasswordRequest(BaseModel):
    new_password: str


class ConfirmPasswordResetRequest(BaseModel):
    identifier: str
    recovery_code: str
    new_password: str


class IssueRecoveryCodeRequest(BaseModel):
    ttl_minutes: int = 15


class AuthSettingsUpdateRequest(BaseModel):
    allow_registration: Optional[bool] = None
    default_signup_role: Optional[str] = None
    session_ttl_hours: Optional[int] = None
    require_rest_auth: Optional[bool] = None


# ---------------------------------------------------------------------------
# Public Authentication Endpoints
# ---------------------------------------------------------------------------


@router.get("/config")
async def get_public_auth_config():
    ensure_auth_schema()
    settings = _get_auth_settings()
    allow_reg, require_rest = apply_odc_auth_locks(
        settings["allow_registration"], settings["require_rest_auth"]
    )
    return {
        "allow_registration": allow_reg,
        "default_signup_role": settings["default_signup_role"],
        "require_rest_auth": require_rest,
        "session_ttl_hours": settings["session_ttl_hours"],
        "password_login_enabled": True,
        "token_login_enabled": True,
    }


@router.post("/login")
async def login(req: LoginRequest, request: Request, response: Response):
    ensure_auth_schema()
    now = int(time.time())
    raw_token = (req.token or "").strip()
    identifier = (req.identifier or req.username or "").strip()

    # Mode B: Token login (pb_tok_... / pb_pat_... / pb_sess_...)
    if raw_token and not (identifier and req.password):
        client_actor = _client_ip(request) or "unknown"
        tok_limit = max(1, _parse_int(os.getenv("PB_TOKEN_LOGIN_RATE_LIMIT"), 15))
        tok_window = max(1, _parse_int(os.getenv("PB_TOKEN_LOGIN_WINDOW_SECONDS"), 60))
        allowed_rate, retry_after = _auth_rate_limiter.allow(
            client_actor,
            "auth_token_login",
            tok_limit,
            float(tok_window),
        )
        if not allowed_rate:
            _log_audit(
                "login_rate_limited",
                "failure",
                request=request,
                details={"mode": "token", "retry_after": retry_after},
            )
            raise HTTPException(
                status_code=429,
                detail=f"Too many token login attempts; retry after {retry_after}s",
                headers={"Retry-After": str(retry_after)},
            )

        account = _resolve_token(raw_token, allow_suspended=True, touch_timestamps=False)
        if not account or account.get("status") == "disabled":
            _log_audit(
                "login_failed",
                "failure",
                request=request,
                details={"mode": "token", "reason": "invalid_token"},
            )
            raise HTTPException(status_code=401, detail="Invalid or expired token.")
        if account.get("status") == "suspended":
            _log_audit(
                "login_failed",
                "failure",
                actor_username=account["username"],
                target_username=account["username"],
                request=request,
                details={"mode": "token", "reason": "suspended"},
            )
            raise HTTPException(status_code=403, detail="Account is suspended.")

        if account["auth_method"] == "session":
            sess_row = db.fetchone(
                "SELECT session_id, expires_at FROM auth_sessions WHERE token_hash = ?",
                (_hash_token(raw_token),),
            )
            expires_at = int((sess_row or {}).get("expires_at") or (now + 3600))
            max_age = max(1, expires_at - now)
            db.execute(
                "UPDATE auth_sessions SET last_seen_at = ? WHERE session_id = ?",
                (now, account["session_id"]),
            )
            db.commit()
            response.set_cookie(
                key="pb_session",
                value=raw_token,
                httponly=True,
                samesite="lax",
                secure=bool(request.url.scheme == "https"),
                max_age=max_age,
                path="/",
            )
            raw_sess_token = raw_token
            out_account = account
        else:
            session_id, raw_sess_token, expires_at = _create_session(
                account["username"],
                request,
                response,
                remember_me=req.remember_me,
            )
            db.execute(
                "UPDATE mcp_accounts SET last_login_at = ?, updated_at = ? WHERE username = ?",
                (now, now, account["username"]),
            )
            db.commit()
            row = _load_account_row_by_username(account["username"])
            out_account = _build_account_dict(
                row,
                auth_method="session",
                session_id=session_id,
                credential_id=session_id,
                effective_role=account["role"],
                effective_allowed_tools=account["allowed_tools"],
                effective_allowed_projects=account["allowed_projects"],
                user_role=row.get("role") if row else account["role"],
            )

        _log_audit(
            "login_success",
            "success",
            actor_username=out_account["username"],
            target_username=out_account["username"],
            request=request,
            details={"mode": "token", "source_auth_method": account["auth_method"]},
        )
        return {
            "status": "success",
            "session_token": raw_sess_token,
            "expires_at": expires_at,
            "account": out_account,
        }

    # Mode A: Identifier (username or email) + Password
    if not identifier or not req.password:
        raise HTTPException(
            status_code=400,
            detail="Please provide both identifier and password, or an access token.",
        )

    row = db.fetchone(
        """
        SELECT
            username, token AS account_token, role, allowed_tools, allowed_projects,
            email, display_name, password_hash, status, failed_login_count,
            locked_until, last_login_at, created_at, updated_at,
            managed_by, role_preset, primary_project_id
        FROM mcp_accounts
        WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)
        """,
        (identifier, identifier),
    )
    if not row:
        _log_audit(
            "login_failed",
            "failure",
            actor_username=identifier,
            target_username=identifier,
            request=request,
            details={"mode": "password", "reason": "unknown_account"},
        )
        raise HTTPException(status_code=401, detail="Invalid username, email, or password.")

    username = row["username"]
    status = (row.get("status") or "active").strip().lower()
    if status == "suspended":
        _log_audit(
            "login_failed",
            "failure",
            actor_username=username,
            target_username=username,
            request=request,
            details={"mode": "password", "reason": "suspended"},
        )
        raise HTTPException(status_code=403, detail="Account is suspended.")

    locked_until = int(row.get("locked_until") or 0)
    if locked_until > now:
        retry_after = max(1, locked_until - now)
        _log_audit(
            "login_failed",
            "failure",
            actor_username=username,
            target_username=username,
            request=request,
            details={"mode": "password", "reason": "locked", "retry_after": retry_after},
        )
        raise HTTPException(
            status_code=429,
            detail=f"Account is temporarily locked. Retry in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    if not row.get("password_hash") or not _verify_password(req.password, row.get("password_hash")):
        old_count = int(row.get("failed_login_count") or 0)
        if locked_until > 0 and locked_until <= now:
            old_count = 0
        new_count = old_count + 1
        max_attempts = max(1, int(getattr(env, "auth_lockout_max_attempts", 5)))
        lock_seconds = max(1, int(getattr(env, "auth_lockout_seconds", 300)))
        new_locked_until = (now + lock_seconds) if new_count >= max_attempts else 0

        db.execute(
            "UPDATE mcp_accounts SET failed_login_count = ?, locked_until = ?, updated_at = ? WHERE username = ?",
            (new_count, new_locked_until, now, username),
        )
        db.commit()

        _log_audit(
            "login_failed",
            "failure",
            actor_username=username,
            target_username=username,
            request=request,
            details={"mode": "password", "failed_login_count": new_count},
        )
        if new_count >= max_attempts:
            _log_audit(
                "account_locked",
                "warning",
                actor_username=username,
                target_username=username,
                request=request,
                details={"failed_login_count": new_count, "locked_until": new_locked_until},
            )
        raise HTTPException(status_code=401, detail="Invalid username, email, or password.")

    if status == "disabled":
        _log_audit(
            "login_failed",
            "failure",
            actor_username=username,
            target_username=username,
            request=request,
            details={"mode": "password", "reason": "disabled"},
        )
        raise HTTPException(status_code=403, detail="Account is disabled.")

    # Successful password login: clear lockout counters and mint session
    db.execute(
        """
        UPDATE mcp_accounts
        SET failed_login_count = 0, locked_until = 0, last_login_at = ?, updated_at = ?
        WHERE username = ?
        """,
        (now, now, username),
    )
    db.commit()

    session_id, raw_sess_token, expires_at = _create_session(
        username,
        request,
        response,
        remember_me=req.remember_me,
    )
    account_dict = _build_account_dict(
        row,
        auth_method="session",
        session_id=session_id,
        credential_id=session_id,
    )
    _log_audit(
        "login_success",
        "success",
        actor_username=username,
        target_username=username,
        request=request,
        details={"mode": "password", "remember_me": req.remember_me},
    )
    return {
        "status": "success",
        "session_token": raw_sess_token,
        "expires_at": expires_at,
        "account": account_dict,
    }


@router.post("/register")
async def register(req: RegisterRequest, request: Request, response: Response):
    ensure_auth_schema()
    settings = _get_auth_settings()
    allow_reg, _ = apply_odc_auth_locks(
        settings["allow_registration"], settings["require_rest_auth"]
    )
    if not allow_reg:
        detail = (
            "Self-registration is disabled by ODC local-only policy."
            if is_odc_local_only()
            else "Self-registration is currently disabled."
        )
        raise HTTPException(status_code=403, detail=detail)

    username = (req.username or "").strip()
    if not _USERNAME_RE.match(username):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3-48 characters using letters, numbers, '_', '.', or '-'.",
        )
    _validate_password(req.password)
    email = _normalize_email(req.email)
    display_name = (req.display_name or "").strip() or None

    existing_user = db.fetchone(
        "SELECT username FROM mcp_accounts WHERE LOWER(username) = LOWER(?)",
        (username,),
    )
    if existing_user:
        raise HTTPException(status_code=409, detail=f"Username '{username}' is already taken.")
    _ensure_email_unique(email)

    signup_role = settings["default_signup_role"]
    if signup_role not in ("collaborator", "reader"):
        signup_role = "collaborator"

    now = int(time.time())
    primary_token = f"pb_tok_{secrets.token_hex(12)}"
    pw_hash = _hash_password(req.password)

    db.execute(
        """
        INSERT INTO mcp_accounts (
            username, token, role, allowed_tools, allowed_projects,
            email, display_name, password_hash, status,
            failed_login_count, locked_until, last_login_at, created_at, updated_at
        ) VALUES (?, ?, ?, '*', '*', ?, ?, ?, 'active', 0, 0, ?, ?, ?)
        """,
        (username, primary_token, signup_role, email, display_name, pw_hash, now, now, now),
    )
    db.commit()

    session_id, raw_sess_token, expires_at = _create_session(username, request, response)
    row = _load_account_row_by_username(username)
    account_dict = _build_account_dict(
        row,
        auth_method="session",
        session_id=session_id,
        credential_id=session_id,
    )

    _log_audit(
        "register",
        "success",
        actor_username=username,
        target_username=username,
        request=request,
        details={"role": signup_role},
    )
    return {
        "status": "success",
        "session_token": raw_sess_token,
        "expires_at": expires_at,
        "account": account_dict,
    }


@router.post("/logout")
async def logout(request: Request, response: Response):
    ensure_auth_schema()
    now = int(time.time())
    actor_username: Optional[str] = None
    tokens_to_revoke = set()

    bearer_or_query = extract_bearer_token(request)
    if bearer_or_query and bearer_or_query.startswith("pb_sess_"):
        tokens_to_revoke.add(bearer_or_query)
    cookie_tok = request.cookies.get("pb_session")
    if cookie_tok and cookie_tok.strip().startswith("pb_sess_"):
        tokens_to_revoke.add(cookie_tok.strip())

    for raw_sess in tokens_to_revoke:
        thash = _hash_token(raw_sess)
        row = db.fetchone(
            "SELECT session_id, username FROM auth_sessions WHERE token_hash = ?",
            (thash,),
        )
        if row:
            actor_username = actor_username or row.get("username")
            db.execute(
                "UPDATE auth_sessions SET revoked_at = ? WHERE session_id = ? AND revoked_at IS NULL",
                (now, row["session_id"]),
            )
    if tokens_to_revoke:
        db.commit()

    response.delete_cookie("pb_session", path="/")
    _log_audit(
        "logout",
        "success",
        actor_username=actor_username,
        target_username=actor_username,
        request=request,
    )
    return {"status": "success"}


@router.post("/reset-password/confirm")
async def confirm_password_reset(req: ConfirmPasswordResetRequest, request: Request):
    """Consume a single-use recovery code to reset password (public, rate-limited, anti-enumeration)."""
    _check_read_only()
    client_ip = _client_ip(request) or "unknown"
    identifier = (req.identifier or "").strip()

    allowed, retry_after = _check_reset_confirm_rate_limit(client_ip, identifier)
    if not allowed:
        _log_audit(
            "password_reset_via_recovery_code",
            "rate_limited",
            actor_username=identifier or None,
            target_username=identifier or None,
            request=request,
            details={"retry_after": retry_after},
        )
        raise HTTPException(
            status_code=429,
            detail=f"Too many password reset attempts. Retry in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    from ..password_recovery import (
        InvalidRecoveryCodeError,
        confirm_recovery_code_reset,
    )

    try:
        canonical_username = confirm_recovery_code_reset(
            identifier, req.recovery_code, req.new_password
        )
    except InvalidRecoveryCodeError:
        _log_audit(
            "password_reset_via_recovery_code",
            "failed",
            actor_username=identifier or None,
            target_username=identifier or None,
            request=request,
            details={"reason": "invalid_or_expired_code"},
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired recovery code.",
        )
    except ValueError as exc:
        _log_audit(
            "password_reset_via_recovery_code",
            "failed",
            actor_username=identifier or None,
            target_username=identifier or None,
            request=request,
            details={"reason": "password_policy"},
        )
        raise HTTPException(status_code=400, detail=str(exc))

    _log_audit(
        "password_reset_via_recovery_code",
        "success",
        actor_username=canonical_username,
        target_username=canonical_username,
        request=request,
    )
    return {
        "status": "success",
        "message": "Password has been reset successfully. Please sign in with your new password.",
    }


@router.get("/verify")
async def verify_token(request: Request):
    token = extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required. Please provide a token.")

    try:
        account = _resolve_token(token, allow_suspended=True, touch_timestamps=True)
        if not account or account.get("status") == "disabled":
            raise HTTPException(status_code=401, detail="Invalid or expired token.")
        if account.get("status") == "suspended":
            raise HTTPException(status_code=403, detail="Account is suspended.")
        return {"status": "success", "account": account}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Authentication check failed: {str(exc)}")


# ---------------------------------------------------------------------------
# Self-Service Endpoints (All Authenticated Roles: admin, collaborator, reader)
# ---------------------------------------------------------------------------


@router.get("/me")
async def get_me(request: Request):
    account = require_authenticated_user(request)
    return {"status": "success", "account": account}


@router.put("/me")
async def update_me(req: ProfileUpdateRequest, request: Request):
    account = require_authenticated_user(request)
    username = account["username"]
    row = _load_account_row_by_username(username)
    if not row:
        raise HTTPException(status_code=404, detail="Account not found.")

    fields_set = getattr(req, "model_fields_set", set())
    new_email = row.get("email")
    if "email" in fields_set or req.email is not None:
        new_email = _normalize_email(req.email)
        _ensure_email_unique(new_email, exclude_username=username)

    new_display_name = row.get("display_name")
    if "display_name" in fields_set or req.display_name is not None:
        new_display_name = (req.display_name or "").strip() or None

    now = int(time.time())
    db.execute(
        "UPDATE mcp_accounts SET display_name = ?, email = ?, updated_at = ? WHERE username = ?",
        (new_display_name, new_email, now, username),
    )
    db.commit()

    updated_row = _load_account_row_by_username(username)
    updated_account = _build_account_dict(
        updated_row,
        auth_method=account["auth_method"],
        session_id=account.get("session_id"),
        credential_id=account.get("credential_id"),
        effective_role=account["role"],
        effective_allowed_tools=account["allowed_tools"],
        effective_allowed_projects=account["allowed_projects"],
        user_role=updated_row.get("role") if updated_row else account["role"],
    )
    _log_audit(
        "profile_updated",
        "success",
        actor_username=username,
        target_username=username,
        request=request,
        details={"email_updated": new_email is not None, "display_name_updated": new_display_name is not None},
    )
    return {"status": "success", "account": updated_account}


@router.post("/me/active-persona")
async def switch_active_persona(req: ActivePersonaSwitchRequest, request: Request):
    """Self-service switch of `primary_persona` strictly within `allowed_personas_json`.

    Never expands base role or capabilities.
    """
    ensure_auth_schema()
    account = require_authenticated_user(request)
    username = account["username"]
    target_persona = _normalize_persona_alias(req.persona or req.primary_persona or "")
    if target_persona not in PERSONA_CAPABILITIES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid persona '{target_persona}'. Must be one of {sorted(PERSONA_CAPABILITIES.keys())}.",
        )

    allowed_personas = [str(p).strip().lower() for p in (account.get("allowed_personas") or [])]
    if target_persona not in allowed_personas:
        _record_capability_denial(
            account,
            request,
            project_id=None,
            source_id=None,
            reason="persona_not_allowed",
            detail=f"Persona '{target_persona}' is not in allowed_personas {allowed_personas}.",
        )
        raise HTTPException(
            status_code=403,
            detail=f"Permission denied: Persona '{target_persona}' is not in your allowed personas.",
        )

    now = int(time.time())
    existing_prof = _load_persona_profile_row(username)
    new_default_route = PERSONA_DEFAULT_ROUTES.get(target_persona, "/app/overview")

    if existing_prof:
        db.execute(
            """
            UPDATE account_persona_profiles
            SET primary_persona = ?, default_route = ?, updated_at = ?
            WHERE username = ?
            """,
            (target_persona, new_default_route, now, username),
        )
    else:
        db.execute(
            """
            INSERT INTO account_persona_profiles (
                username, primary_persona, allowed_personas_json,
                capabilities_json, default_route, ui_preferences_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (username) DO UPDATE SET
                primary_persona = EXCLUDED.primary_persona,
                default_route = EXCLUDED.default_route,
                updated_at = EXCLUDED.updated_at
            """,
            (
                username,
                target_persona,
                json.dumps(allowed_personas),
                json.dumps(account.get("capabilities") or []),
                new_default_route,
                json.dumps(account.get("ui_preferences") or {}),
                now,
            ),
        )
    db.commit()

    acct_row = _load_account_row_by_username(username)
    updated_account = _build_account_dict(
        acct_row,
        auth_method=account["auth_method"],
        session_id=account.get("session_id"),
        credential_id=account.get("credential_id"),
        effective_role=account["role"],
        effective_allowed_tools=account["allowed_tools"],
        effective_allowed_projects=account["allowed_projects"],
        user_role=acct_row.get("role") if acct_row else account["role"],
    )
    _log_audit(
        "active_persona_switched",
        "success",
        actor_username=username,
        target_username=username,
        request=request,
        details={"from_persona": account.get("primary_persona"), "to_persona": target_persona},
    )
    return {
        "status": "success",
        "primary_persona": updated_account["primary_persona"],
        "active_persona": updated_account["active_persona"],
        "default_route": updated_account["default_route"],
        "account": updated_account,
    }


@router.get("/personas")
async def list_personas(request: Request):
    """List persona profiles (admin sees all accounts; non-admin sees own profile only)."""
    ensure_auth_schema()
    account = require_authenticated_user(request)
    if account.get("role") != "admin":
        own_profile = {
            "username": account["username"],
            "role": account["role"],
            "primary_persona": account["primary_persona"],
            "allowed_personas": account["allowed_personas"],
            "capabilities": account["capabilities"],
            "default_route": account["default_route"],
            "ui_preferences": account["ui_preferences"],
            "has_default_token": account["has_default_token"],
        }
        return {
            "status": "success",
            "personas": [own_profile],
            "profile": own_profile,
            "available_personas": sorted(PERSONA_CAPABILITIES.keys()),
        }

    acct_rows = db.fetchall(
        "SELECT username, role, token, status FROM mcp_accounts ORDER BY username ASC"
    )
    prof_rows = db.fetchall(
        """
        SELECT username, primary_persona, allowed_personas_json,
               capabilities_json, default_route, ui_preferences_json, updated_at
        FROM account_persona_profiles
        """
    )
    prof_by_user = {r["username"]: r for r in prof_rows if r.get("username")}
    profiles: List[Dict[str, Any]] = []
    for a in acct_rows:
        uname = a["username"]
        base_role = (a.get("role") or "reader").strip().lower()
        p_row = prof_by_user.get(uname)
        resolved = _resolve_persona_for_account(
            uname,
            user_role=base_role,
            effective_role=base_role,
            profile_row=p_row,
        )
        profiles.append(
            {
                "username": uname,
                "role": base_role,
                "status": (a.get("status") or "active").strip().lower(),
                "has_default_token": bool(a.get("token") == _DEFAULT_SEED_TOKEN),
                "primary_persona": resolved["primary_persona"],
                "allowed_personas": resolved["allowed_personas"],
                "capabilities": resolved["capabilities"],
                "default_route": resolved["default_route"],
                "ui_preferences": resolved["ui_preferences"],
                "has_persona_profile": resolved["has_persona_profile"],
                "updated_at": p_row.get("updated_at") if p_row else None,
            }
        )
    return {
        "status": "success",
        "personas": profiles,
        "available_personas": sorted(PERSONA_CAPABILITIES.keys()),
    }


@router.put("/personas/{username}")
async def update_persona_profile(
    username: str,
    req: PersonaProfileUpdateRequest,
    request: Request,
):
    """Assign persona profile and capabilities (admin-only; trainee also writable by PM with iam:manage_team)."""
    ensure_auth_schema()
    actor = require_authenticated_user(request)
    actor_role = (actor.get("role") or "reader").strip().lower()
    actor_persona = (actor.get("primary_persona") or "").strip().lower()
    actor_caps = set(actor.get("capabilities") or [])
    req_persona_raw = (req.primary_persona or "").strip().lower()
    is_pm_trainee_write = (
        actor_persona == "pm"
        and "iam:manage_team" in actor_caps
        and req_persona_raw == "trainee"
    )
    if actor_role != "admin" and not is_pm_trainee_write:
        _record_capability_denial(
            actor,
            request,
            project_id=req.project_id,
            source_id=None,
            reason=(
                "auditor_admin_only"
                if req_persona_raw == "auditor"
                else "admin_required_for_persona_update"
            ),
            detail=f"Non-admin '{actor.get('username')}' attempted PUT /auth/personas/{username}.",
        )
        raise HTTPException(
            status_code=403,
            detail=(
                "Permission denied: Only admin may assign the 'auditor' persona."
                if req_persona_raw == "auditor"
                else "Permission denied: Admin role required."
            ),
        )

    if actor_role != "admin" and username == actor.get("username"):
        _record_capability_denial(
            actor,
            request,
            project_id=req.project_id,
            source_id=None,
            reason="self_persona_update_denied",
            detail=f"PM '{actor.get('username')}' attempted self persona update.",
        )
        raise HTTPException(
            status_code=403,
            detail="Permission denied: PM cannot modify their own persona profile.",
        )

    target_acct = _load_account_row_by_username(username)
    if not target_acct:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    base_role = (target_acct.get("role") or "reader").strip().lower()
    existing_prof = _load_persona_profile_row(username)
    if actor_role != "admin":
        if base_role == "admin":
            _record_capability_denial(
                actor,
                request,
                project_id=req.project_id,
                source_id=None,
                reason="role_escalation_denied",
                detail=f"PM '{actor.get('username')}' attempted to modify admin account '{username}'.",
            )
            raise HTTPException(
                status_code=403,
                detail="Permission denied: PM cannot modify admin accounts.",
            )
        existing_preset = (target_acct.get("role_preset") or "").strip().lower()
        if not existing_preset:
            existing_preset = (
                (existing_prof.get("primary_persona") or "").strip().lower()
                if existing_prof
                else ("client" if base_role == "reader" else "developer")
            )
        if existing_preset not in PM_ASSIGNABLE_PRESETS:
            _record_capability_denial(
                actor,
                request,
                project_id=req.project_id,
                source_id=None,
                reason="role_escalation_denied",
                detail=f"PM '{actor.get('username')}' attempted to overwrite preset '{existing_preset}'.",
            )
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: PM cannot modify persona preset '{existing_preset}'.",
            )
        actor_projects = {
            p.strip()
            for p in str(actor.get("allowed_projects") or "").split(",")
            if p.strip()
        }
        target_projects = {
            p.strip()
            for p in str(target_acct.get("allowed_projects") or "").split(",")
            if p.strip()
        }
        try:
            validate_pm_target_scope(actor_projects, target_projects, strict_subset=True)
        except PolicyViolation as exc:
            _record_capability_denial(
                actor,
                request,
                project_id=req.project_id,
                source_id=None,
                reason=exc.code,
                detail=exc.detail,
            )
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    fields_set = getattr(req, "model_fields_set", set())

    if req.primary_persona is not None:
        primary_persona = _normalize_persona_alias(req.primary_persona)
        if primary_persona not in PERSONA_CAPABILITIES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid primary_persona '{primary_persona}'.",
            )
    elif existing_prof and _normalize_persona_alias(existing_prof.get("primary_persona") or "") in PERSONA_CAPABILITIES:
        primary_persona = _normalize_persona_alias(existing_prof["primary_persona"])
    else:
        primary_persona = "client" if base_role == "reader" else "developer"

    raw_allowed_provided = (
        "allowed_personas" in fields_set
        or "allowed_personas_json" in fields_set
        or req.allowed_personas is not None
        or req.allowed_personas_json is not None
    )
    if raw_allowed_provided:
        raw_allowed = (
            req.allowed_personas
            if req.allowed_personas is not None
            else _safe_json_list(req.allowed_personas_json)
        )
        allowed_personas = [
            _normalize_persona_alias(str(p))
            for p in (raw_allowed or [])
            if str(p).strip()
        ]
        invalid_p = [p for p in allowed_personas if p not in PERSONA_CAPABILITIES]
        if invalid_p:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid persona(s) in allowed_personas: {invalid_p}",
            )
        if not allowed_personas:
            allowed_personas = [primary_persona]
        elif primary_persona not in allowed_personas:
            raise HTTPException(
                status_code=400,
                detail="primary_persona must be included in allowed_personas.",
            )
        allowed_personas = list(dict.fromkeys(allowed_personas))
    elif existing_prof:
        allowed_personas = [
            _normalize_persona_alias(p)
            for p in _safe_json_list(existing_prof.get("allowed_personas_json"))
            if _normalize_persona_alias(p) in PERSONA_CAPABILITIES
        ]
        if primary_persona not in allowed_personas:
            allowed_personas.insert(0, primary_persona)
        allowed_personas = list(dict.fromkeys(allowed_personas))
    else:
        allowed_personas = [primary_persona]

    if actor_role != "admin" and any(p != "trainee" for p in allowed_personas):
        _record_capability_denial(
            actor,
            request,
            project_id=req.project_id,
            source_id=None,
            reason="role_escalation_denied",
            detail=f"PM '{actor.get('username')}' attempted non-trainee allowed_personas {allowed_personas}.",
        )
        raise HTTPException(
            status_code=403,
            detail="Permission denied: PM may only assign the 'trainee' persona.",
        )

    raw_caps_provided = (
        "capabilities" in fields_set
        or "capabilities_json" in fields_set
        or req.capabilities is not None
        or req.capabilities_json is not None
    )
    if raw_caps_provided:
        raw_caps = (
            req.capabilities
            if req.capabilities is not None
            else _safe_json_list(req.capabilities_json)
        )
        capabilities = list(dict.fromkeys(str(c).strip() for c in (raw_caps or []) if str(c).strip()))
        if primary_persona != "client" and "portal:only" in capabilities:
            raise HTTPException(
                status_code=400,
                detail="Capability 'portal:only' is strictly reserved for the 'client' persona.",
            )
        if actor_role != "admin" and any(c not in _TRAINEE_ALLOWED_CAPABILITIES for c in capabilities):
            _record_capability_denial(
                actor,
                request,
                project_id=req.project_id,
                source_id=None,
                reason="role_escalation_denied",
                detail=f"PM '{actor.get('username')}' attempted disallowed trainee capabilities.",
            )
            raise HTTPException(
                status_code=403,
                detail="Permission denied: PM cannot assign capabilities outside the trainee allowlist.",
            )
    elif existing_prof and req.primary_persona is None:
        capabilities = _safe_json_list(existing_prof.get("capabilities_json"))
        if not capabilities:
            capabilities = list(PERSONA_CAPABILITIES[primary_persona])
    else:
        capabilities = list(PERSONA_CAPABILITIES[primary_persona])

    capabilities = _clamp_persona_capabilities(
        capabilities,
        primary_persona=primary_persona,
        effective_role="reader" if actor_role != "admin" else base_role,
    )

    if req.default_route is not None and req.default_route.strip():
        default_route = req.default_route.strip()
    elif existing_prof and req.primary_persona is None and existing_prof.get("default_route"):
        default_route = str(existing_prof["default_route"])
    else:
        default_route = PERSONA_DEFAULT_ROUTES.get(primary_persona, "/app/overview")

    raw_prefs_provided = (
        "ui_preferences" in fields_set
        or "ui_preferences_json" in fields_set
        or req.ui_preferences is not None
        or req.ui_preferences_json is not None
    )
    if raw_prefs_provided:
        if req.ui_preferences is not None:
            ui_preferences = dict(req.ui_preferences)
        else:
            ui_preferences = _safe_json_dict(req.ui_preferences_json)
    elif existing_prof:
        ui_preferences = _safe_json_dict(existing_prof.get("ui_preferences_json"))
    else:
        ui_preferences = {}

    now = int(time.time())
    db.execute(
        """
        INSERT INTO account_persona_profiles (
            username, primary_persona, allowed_personas_json,
            capabilities_json, default_route, ui_preferences_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (username) DO UPDATE SET
            primary_persona = EXCLUDED.primary_persona,
            allowed_personas_json = EXCLUDED.allowed_personas_json,
            capabilities_json = EXCLUDED.capabilities_json,
            default_route = EXCLUDED.default_route,
            ui_preferences_json = EXCLUDED.ui_preferences_json,
            updated_at = EXCLUDED.updated_at
        """,
        (
            username,
            primary_persona,
            json.dumps(allowed_personas),
            json.dumps(capabilities),
            default_route,
            json.dumps(ui_preferences),
            now,
        ),
    )
    db.commit()

    resolved = _resolve_persona_for_account(
        username,
        user_role=base_role,
        effective_role=base_role,
    )
    _log_audit(
        "persona_profile_updated",
        "success",
        actor_username=actor["username"],
        target_username=username,
        request=request,
        details={
            "primary_persona": resolved["primary_persona"],
            "allowed_personas": resolved["allowed_personas"],
            "capabilities": resolved["capabilities"],
        },
    )
    try:
        hook = get_audit_hook()
        eff_proj = (req.project_id or "").strip()
        if not eff_proj and not is_multi_db_enabled():
            eff_proj = "__global__"
        if eff_proj and not (eff_proj == "__global__" and is_multi_db_enabled()):
            hook.record_audit(
                project_id=eff_proj,
                entity_type="account_persona_profile",
                entity_key=username,
                action="persona_updated",
                actor_username=actor["username"],
                actor_role=actor["role"],
                actor_persona=actor.get("primary_persona") or "developer",
                auth_method=actor.get("auth_method") or "internal",
                status="success",
                summary=f"Updated persona for '{username}' to '{resolved['primary_persona']}'",
                after_state=resolved,
                credential_id=actor.get("credential_id"),
                ip_address=_client_ip(request),
                user_agent=_user_agent(request),
            )
    except Exception:
        pass

    profile_out = {
        "username": username,
        "role": base_role,
        "primary_persona": resolved["primary_persona"],
        "allowed_personas": resolved["allowed_personas"],
        "capabilities": resolved["capabilities"],
        "default_route": resolved["default_route"],
        "ui_preferences": resolved["ui_preferences"],
        "updated_at": now,
    }
    return {
        "status": "success",
        "username": username,
        "profile": profile_out,
        **profile_out,
    }


@router.post("/change-password")
async def change_password(req: ChangePasswordRequest, request: Request):
    account = require_authenticated_user(request)
    username = account["username"]
    _validate_password(req.new_password)

    row = _load_account_row_by_username(username)
    if not row:
        raise HTTPException(status_code=404, detail="Account not found.")

    existing_hash = row.get("password_hash")
    if existing_hash:
        if not req.current_password or not _verify_password(req.current_password, existing_hash):
            _log_audit(
                "password_change_failed",
                "failure",
                actor_username=username,
                target_username=username,
                request=request,
                details={"reason": "invalid_current_password"},
            )
            raise HTTPException(status_code=401, detail="Current password is incorrect.")

    now = int(time.time())
    new_hash = _hash_password(req.new_password)
    db.execute(
        "UPDATE mcp_accounts SET password_hash = ?, updated_at = ? WHERE username = ?",
        (new_hash, now, username),
    )

    if req.revoke_other_sessions:
        current_sid = account.get("session_id")
        if current_sid:
            db.execute(
                "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL AND session_id != ?",
                (now, username, current_sid),
            )
        else:
            db.execute(
                "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                (now, username),
            )

    db.commit()
    _log_audit(
        "password_changed",
        "success",
        actor_username=username,
        target_username=username,
        request=request,
        details={"revoked_other_sessions": bool(req.revoke_other_sessions)},
    )
    return {"status": "success", "has_password": True}


@router.get("/sessions")
async def list_my_sessions(request: Request):
    account = require_authenticated_user(request)
    now = int(time.time())
    rows = db.fetchall(
        """
        SELECT session_id, username, ip_address, user_agent, created_at, expires_at, last_seen_at
        FROM auth_sessions
        WHERE username = ? AND revoked_at IS NULL AND expires_at > ?
        ORDER BY last_seen_at DESC
        """,
        (account["username"], now),
    )
    current_sid = account.get("session_id")
    sessions = [
        {
            **r,
            "is_current": bool(current_sid and r.get("session_id") == current_sid),
        }
        for r in rows
    ]
    return {"status": "success", "sessions": sessions}


@router.post("/sessions/revoke-others")
async def revoke_other_sessions(request: Request):
    account = require_authenticated_user(request)
    now = int(time.time())
    current_sid = account.get("session_id")
    if current_sid:
        revoked_count = _execute_rowcount(
            """
            UPDATE auth_sessions
            SET revoked_at = ?
            WHERE username = ? AND revoked_at IS NULL AND expires_at > ? AND session_id != ?
            """,
            (now, account["username"], now, current_sid),
        )
    else:
        revoked_count = _execute_rowcount(
            """
            UPDATE auth_sessions
            SET revoked_at = ?
            WHERE username = ? AND revoked_at IS NULL AND expires_at > ?
            """,
            (now, account["username"], now),
        )
    db.commit()
    _log_audit(
        "session_revoked",
        "success",
        actor_username=account["username"],
        target_username=account["username"],
        request=request,
        details={"scope": "others", "revoked_count": revoked_count},
    )
    return {"status": "success", "revoked_count": revoked_count}


@router.delete("/sessions/{session_id}")
async def revoke_session(session_id: str, request: Request):
    account = require_authenticated_user(request)
    sess = db.fetchone(
        "SELECT session_id, username, revoked_at FROM auth_sessions WHERE session_id = ?",
        (session_id,),
    )
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found.")
    if sess["username"] != account["username"] and account["role"] != "admin":
        raise HTTPException(status_code=403, detail="Permission denied: Cannot revoke another user's session.")

    now = int(time.time())
    db.execute(
        "UPDATE auth_sessions SET revoked_at = ? WHERE session_id = ? AND revoked_at IS NULL",
        (now, session_id),
    )
    db.commit()
    _log_audit(
        "session_revoked",
        "success",
        actor_username=account["username"],
        target_username=sess["username"],
        request=request,
        details={"session_id": session_id},
    )
    return {"status": "success", "session_id": session_id}


@router.get("/api-keys")
async def list_api_keys(request: Request, all_users: bool = Query(default=False)):
    account = require_authenticated_user(request)
    if all_users:
        if account["role"] != "admin":
            raise HTTPException(status_code=403, detail="Permission denied: Admin role required to list all users' API keys.")
        rows = db.fetchall(
            """
            SELECT key_id, key_prefix, name, username, role_scope, allowed_tools,
                   allowed_projects, expires_at, last_used_at, created_at, revoked_at
            FROM auth_api_keys
            ORDER BY created_at DESC
            """
        )
    else:
        rows = db.fetchall(
            """
            SELECT key_id, key_prefix, name, username, role_scope, allowed_tools,
                   allowed_projects, expires_at, last_used_at, created_at, revoked_at
            FROM auth_api_keys
            WHERE username = ?
            ORDER BY created_at DESC
            """,
            (account["username"],),
        )
    return {"status": "success", "api_keys": rows}


@router.post("/api-keys")
async def create_api_key(req: CreateApiKeyRequest, request: Request):
    account = require_authenticated_user(request)
    key_name = (req.name or "").strip()
    if not key_name:
        raise HTTPException(status_code=400, detail="API key name is required.")

    req_role = (req.role_scope or account["role"]).strip().lower()
    if req_role not in _ROLE_RANK:
        raise HTTPException(status_code=400, detail="Invalid role_scope. Must be 'admin', 'collaborator', or 'reader'.")
    if _ROLE_RANK[req_role] > _ROLE_RANK.get(account["role"], 1):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: API key role_scope cannot exceed your own account role.",
        )

    now = int(time.time())
    expires_at: Optional[int] = None
    if req.expires_in_days is not None:
        if req.expires_in_days < 1:
            raise HTTPException(status_code=400, detail="expires_in_days must be >= 1.")
        expires_at = now + (req.expires_in_days * 86400)

    eff_tools = _intersect_scopes(req.allowed_tools, account.get("allowed_tools"))
    eff_projects = _intersect_scopes(req.allowed_projects, account.get("allowed_projects"))

    raw_key = f"pb_pat_{secrets.token_hex(16)}"
    key_prefix = raw_key[:11] + "..."
    token_hash = _hash_token(raw_key)
    key_id = f"key_{secrets.token_hex(8)}"

    db.execute(
        """
        INSERT INTO auth_api_keys (
            key_id, key_prefix, token_hash, name, username, role_scope,
            allowed_tools, allowed_projects, expires_at, last_used_at, created_at, revoked_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL)
        """,
        (
            key_id,
            key_prefix,
            token_hash,
            key_name,
            account["username"],
            req_role,
            eff_tools,
            eff_projects,
            expires_at,
            now,
        ),
    )
    db.commit()

    key_meta = {
        "key_id": key_id,
        "key_prefix": key_prefix,
        "name": key_name,
        "username": account["username"],
        "role_scope": req_role,
        "allowed_tools": eff_tools,
        "allowed_projects": eff_projects,
        "expires_at": expires_at,
        "last_used_at": None,
        "created_at": now,
        "revoked_at": None,
    }
    _log_audit(
        "api_key_created",
        "success",
        actor_username=account["username"],
        target_username=account["username"],
        request=request,
        details={"key_id": key_id, "role_scope": req_role, "name": key_name},
    )
    return {"status": "success", "api_key": raw_key, "key": key_meta}


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(key_id: str, request: Request):
    account = require_authenticated_user(request)
    row = db.fetchone(
        "SELECT key_id, username, revoked_at FROM auth_api_keys WHERE key_id = ?",
        (key_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="API key not found.")
    if row["username"] != account["username"] and account["role"] != "admin":
        raise HTTPException(status_code=403, detail="Permission denied: Cannot revoke another user's API key.")

    now = int(time.time())
    db.execute(
        "UPDATE auth_api_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
        (now, key_id),
    )
    db.commit()
    _log_audit(
        "api_key_revoked",
        "success",
        actor_username=account["username"],
        target_username=row["username"],
        request=request,
        details={"key_id": key_id},
    )
    return {"status": "success", "key_id": key_id}


# ---------------------------------------------------------------------------
# Admin Identity & Governance Endpoints
# ---------------------------------------------------------------------------


@router.get("/accounts")
async def list_accounts(request: Request = None, mask_tokens: bool = Query(default=False)):
    actor = _enforce_rest_auth_if_configured(request)
    is_admin = bool((actor and actor.get("role") == "admin") or _check_admin_auth(request))
    try:
        rows = db.fetchall(
            """
            SELECT
                username, token, role, allowed_tools, allowed_projects,
                email, display_name, password_hash, status,
                failed_login_count, locked_until, last_login_at, created_at, updated_at,
                managed_by, role_preset, primary_project_id
            FROM mcp_accounts
            ORDER BY username ASC
            """
        )
        prof_rows = db.fetchall(
            """
            SELECT username, primary_persona, allowed_personas_json,
                   capabilities_json, default_route, ui_preferences_json, updated_at
            FROM account_persona_profiles
            """
        )
        prof_by_user = {p["username"]: p for p in prof_rows if p.get("username")}
        accounts = []
        for r in rows:
            raw_token = r.get("token") or ""
            uname = r.get("username")
            base_role = (r.get("role") or "reader").strip().lower()
            persona_info = _resolve_persona_for_account(
                uname,
                user_role=base_role,
                effective_role=base_role,
                profile_row=prof_by_user.get(uname),
            )
            accounts.append(
                {
                    "username": uname,
                    "token": raw_token if (is_admin and not mask_tokens) else _mask_token(raw_token),
                    "role": r.get("role"),
                    "allowed_tools": r.get("allowed_tools") or "*",
                    "allowed_projects": r.get("allowed_projects") or "*",
                    "email": r.get("email"),
                    "display_name": r.get("display_name"),
                    "status": (r.get("status") or "active").strip().lower(),
                    "has_password": bool(r.get("password_hash")),
                    "has_default_token": bool(raw_token == _DEFAULT_SEED_TOKEN),
                    "primary_persona": persona_info["primary_persona"],
                    "allowed_personas": persona_info["allowed_personas"],
                    "capabilities": persona_info["capabilities"],
                    "default_route": persona_info["default_route"],
                    "role_preset": r.get("role_preset"),
                    "managed_by": r.get("managed_by"),
                    "primary_project_id": r.get("primary_project_id"),
                    "failed_login_count": int(r.get("failed_login_count") or 0),
                    "locked_until": int(r.get("locked_until") or 0),
                    "last_login_at": r.get("last_login_at"),
                    "created_at": r.get("created_at"),
                    "updated_at": r.get("updated_at"),
                }
            )
        return {"accounts": accounts}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load accounts: {str(exc)}")


@router.post("/accounts")
async def create_or_update_account(req: AccountRequest, request: Request = None):
    actor = _enforce_rest_auth_if_configured(request)
    ts = int(time.time())

    raw_username = req.username or ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_username):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3-48 characters using letters, numbers, '_', '.', or '-'.",
        )
    username = raw_username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="Username is required.")
    if not _USERNAME_RE.fullmatch(username):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3-48 characters using letters, numbers, '_', '.', or '-'.",
        )

    role = req.role.lower().strip()
    if role not in _ROLE_RANK:
        raise HTTPException(status_code=400, detail="Invalid role. Must be 'admin', 'collaborator', or 'reader'")

    fields_set = getattr(req, "model_fields_set", set())
    existing = _load_account_row_by_username(username)

    req_status: Optional[str] = None
    if req.status is not None:
        req_status = req.status.strip().lower()
        if req_status not in ("active", "suspended", "disabled"):
            raise HTTPException(
                status_code=400,
                detail="Invalid status. Must be 'active', 'suspended', or 'disabled'.",
            )

    new_pw_hash: Optional[str] = None
    if req.password is not None and req.password != "":
        _validate_password(req.password)
        new_pw_hash = _hash_password(req.password)

    req_email: Optional[str] = None
    has_email_update = "email" in fields_set or req.email is not None
    if has_email_update:
        req_email = _normalize_email(req.email)
        _ensure_email_unique(req_email, exclude_username=username if existing else None)

    try:
        if existing:
            token = (req.token or "").strip() or existing["account_token"]
            password_hash = new_pw_hash if new_pw_hash is not None else existing.get("password_hash")
            email = req_email if has_email_update else existing.get("email")
            if "display_name" in fields_set or req.display_name is not None:
                display_name = (req.display_name or "").strip() or None
            else:
                display_name = existing.get("display_name")

            prev_status = (existing.get("status") or "active").strip().lower()
            status = req_status if req_status is not None else prev_status
            if prev_status == "disabled" and status != "disabled":
                if not actor or actor.get("role") != "admin":
                    raise HTTPException(
                        status_code=403,
                        detail="Permission denied: Only admin may reactivate a disabled account.",
                    )
            if (
                existing.get("role") == "admin"
                and prev_status == "active"
                and (role != "admin" or status in ("suspended", "disabled"))
                and _count_other_active_admins(username) == 0
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Cannot demote, suspend, or disable the last active admin account.",
                )

            if status == "disabled":
                if prev_status == "disabled" and str(token).startswith("__revoked__"):
                    disabled_at = existing.get("disabled_at") or ts
                    disabled_by = existing.get("disabled_by") or (actor or {}).get("username")
                else:
                    token = f"__revoked__{secrets.token_hex(24)}"
                    disabled_at = ts
                    disabled_by = (actor or {}).get("username")
                disabled_reason = existing.get("disabled_reason")
            elif prev_status == "disabled" and status == "active":
                disabled_at = None
                disabled_by = None
                disabled_reason = None
            else:
                disabled_at = existing.get("disabled_at")
                disabled_by = existing.get("disabled_by")
                disabled_reason = existing.get("disabled_reason")

            allowed_tools = (
                (req.allowed_tools or "*")
                if ("allowed_tools" in fields_set or req.allowed_tools != "*")
                else (existing.get("allowed_tools") or "*")
            )
            allowed_projects = (
                (req.allowed_projects or "*")
                if ("allowed_projects" in fields_set or req.allowed_projects != "*")
                else (existing.get("allowed_projects") or "*")
            )

            db.execute(
                """
                UPDATE mcp_accounts
                SET token = ?, role = ?, allowed_tools = ?, allowed_projects = ?,
                    email = ?, display_name = ?, password_hash = ?, status = ?,
                    disabled_at = ?, disabled_by = ?, disabled_reason = ?, updated_at = ?
                WHERE username = ?
                """,
                (
                    token,
                    role,
                    allowed_tools,
                    allowed_projects,
                    email,
                    display_name,
                    password_hash,
                    status,
                    disabled_at,
                    disabled_by,
                    disabled_reason,
                    ts,
                    username,
                ),
            )
            if status in ("suspended", "disabled"):
                db.execute(
                    "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                    (ts, username),
                )
            if status == "disabled":
                db.execute(
                    "UPDATE auth_api_keys SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                    (ts, username),
                )
        else:
            status = req_status or "active"
            token = (
                f"__revoked__{secrets.token_hex(24)}"
                if status == "disabled"
                else ((req.token or "").strip() or f"pb_tok_{secrets.token_hex(12)}")
            )
            allowed_tools = (req.allowed_tools or "*").strip() or "*"
            allowed_projects = (req.allowed_projects or "*").strip() or "*"
            display_name = (req.display_name or "").strip() or None
            disabled_at = ts if status == "disabled" else None
            disabled_by = (actor or {}).get("username") if status == "disabled" else None

            db.execute(
                """
                INSERT INTO mcp_accounts (
                    username, token, role, allowed_tools, allowed_projects,
                    email, display_name, password_hash, status,
                    failed_login_count, locked_until, disabled_at, disabled_by,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                """,
                (
                    username,
                    token,
                    role,
                    allowed_tools,
                    allowed_projects,
                    req_email,
                    display_name,
                    new_pw_hash,
                    status,
                    disabled_at,
                    disabled_by,
                    ts,
                    ts,
                ),
            )
        if req.primary_persona is not None:
            req_persona = _normalize_persona_alias(req.primary_persona)
            if req_persona not in PERSONA_CAPABILITIES:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid primary_persona '{req_persona}'.",
                )
            p_caps = _clamp_persona_capabilities(
                list(PERSONA_CAPABILITIES[req_persona]),
                primary_persona=req_persona,
                effective_role=role,
            )
            db.execute(
                """
                INSERT INTO account_persona_profiles (
                    username, primary_persona, allowed_personas_json,
                    capabilities_json, default_route, ui_preferences_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, '{}', ?)
                ON CONFLICT (username) DO UPDATE SET
                    primary_persona = EXCLUDED.primary_persona,
                    allowed_personas_json = EXCLUDED.allowed_personas_json,
                    capabilities_json = EXCLUDED.capabilities_json,
                    default_route = EXCLUDED.default_route,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    username,
                    req_persona,
                    json.dumps([req_persona]),
                    json.dumps(p_caps),
                    PERSONA_DEFAULT_ROUTES.get(req_persona, "/app/overview"),
                    ts,
                ),
            )
        db.commit()

        _log_audit(
            "account_upserted",
            "success",
            actor_username=(actor or {}).get("username"),
            target_username=username,
            request=request,
            details={"role": role, "status": status, "is_update": bool(existing)},
        )
        return {"status": "success", "username": username, "token": token}
    except HTTPException:
        raise
    except Exception as exc:
        if db.conn:
            try:
                db.conn.rollback()
            except Exception:
                pass
        raise HTTPException(status_code=500, detail=f"Failed to save account: {str(exc)}")


@router.patch("/accounts/{username}/status")
async def update_account_status(username: str, req: AccountStatusRequest, request: Request = None):
    actor = _enforce_rest_auth_if_configured(request)
    new_status = (req.status or "").strip().lower()
    if new_status not in ("active", "suspended", "disabled"):
        raise HTTPException(
            status_code=400,
            detail="Invalid status. Must be 'active', 'suspended', or 'disabled'.",
        )

    existing = _load_account_row_by_username(username)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    prev_status = (existing.get("status") or "active").strip().lower()
    if prev_status == "disabled" and new_status != "disabled":
        if not actor or actor.get("role") != "admin":
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Only admin may reactivate a disabled account.",
            )

    now = int(time.time())
    if new_status in ("suspended", "disabled"):
        if (
            existing.get("role") == "admin"
            and prev_status == "active"
            and _count_other_active_admins(username) == 0
        ):
            action = "suspend" if new_status == "suspended" else "disable"
            raise HTTPException(
                status_code=400,
                detail=f"Cannot {action} the last active admin account.",
            )

        if new_status == "suspended":
            db.execute(
                "UPDATE mcp_accounts SET status = 'suspended', updated_at = ? WHERE username = ?",
                (now, username),
            )
            db.execute(
                "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                (now, username),
            )
        else:
            revoked_tok = f"__revoked__{secrets.token_hex(24)}"
            db.execute(
                """
                UPDATE mcp_accounts
                SET status = 'disabled', token = ?, disabled_at = ?, disabled_by = ?, updated_at = ?
                WHERE username = ?
                """,
                (revoked_tok, now, (actor or {}).get("username"), now, username),
            )
            db.execute(
                "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                (now, username),
            )
            db.execute(
                "UPDATE auth_api_keys SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                (now, username),
            )
    else:
        db.execute(
            """
            UPDATE mcp_accounts
            SET status = 'active', failed_login_count = 0, locked_until = 0,
                disabled_at = NULL, disabled_by = NULL, disabled_reason = NULL, updated_at = ?
            WHERE username = ?
            """,
            (now, username),
        )
    db.commit()

    _log_audit(
        "account_status_changed",
        "success",
        actor_username=(actor or {}).get("username"),
        target_username=username,
        request=request,
        details={"status": new_status},
    )
    return {"status": "success", "username": username, "account_status": new_status}


@router.post("/accounts/{username}/offboard")
async def offboard_account(
    username: str,
    request: Request,
    req: Optional[OffboardAccountRequest] = None,
):
    """Admin-only 1-Click Offboarding Kill Switch (INV-05)."""
    ensure_auth_schema()
    actor = require_authenticated_user(request)
    if actor.get("role") != "admin":
        _record_capability_denial(
            actor,
            request,
            project_id=None,
            source_id=None,
            reason="admin_required_for_offboard",
            detail=f"Non-admin '{actor.get('username')}' attempted POST /auth/accounts/{username}/offboard.",
        )
        raise HTTPException(status_code=403, detail="Permission denied: Admin role required.")

    if is_odc_local_only() and actor.get("has_default_token"):
        detail = (
            "Permission denied: Default seed token cannot be used for offboarding "
            "while ODC local-only mode is active. Rotate the admin token first."
        )
        _record_capability_denial(
            actor,
            request,
            project_id=None,
            source_id=None,
            reason="default_seed_token_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    from ...gateway.offboarding import offboard_user

    actor_projects = {
        p.strip()
        for p in str(actor.get("allowed_projects") or "").split(",")
        if p.strip()
    }
    try:
        counts = offboard_user(
            username,
            actor_username=actor.get("username") or "",
            actor_role=actor.get("role") or "admin",
            actor_persona=actor.get("primary_persona") or "admin",
            actor_projects=actor_projects,
            reason=(req.reason if req is not None else ""),
            is_admin=True,
        )
    except PolicyViolation as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    return {
        "status": "success",
        "username": username,
        "account_status": "disabled",
        **counts,
    }


@router.post("/accounts/{username}/rotate-token")
async def rotate_account_token(username: str, request: Request = None):
    actor = _enforce_rest_auth_if_configured(request)
    existing = _load_account_row_by_username(username)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    now = int(time.time())
    new_tok = f"pb_tok_{secrets.token_hex(12)}"
    db.execute(
        "UPDATE mcp_accounts SET token = ?, updated_at = ? WHERE username = ?",
        (new_tok, now, username),
    )
    db.commit()

    _log_audit(
        "account_token_rotated",
        "success",
        actor_username=(actor or {}).get("username"),
        target_username=username,
        request=request,
    )
    return {"status": "success", "username": username, "token": new_tok}


@router.post("/accounts/{username}/recovery-code")
async def issue_account_recovery_code(
    username: str,
    request: Request,
    req: Optional[IssueRecoveryCodeRequest] = None,
):
    """Admin-only issuance of a single-use password recovery code (plaintext returned once)."""
    _check_read_only()
    actor = _enforce_rest_auth_if_configured(request)
    ttl_minutes = req.ttl_minutes if req is not None else 15
    actor_username = (actor or {}).get("username")

    from ..password_recovery import issue_recovery_code

    try:
        result = issue_recovery_code(
            username,
            created_by=actor_username or "system",
            ttl_minutes=ttl_minutes,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    _log_audit(
        "recovery_code_issued",
        "success",
        actor_username=actor_username,
        target_username=result["username"],
        request=request,
        details={
            "ttl_minutes": result["ttl_minutes"],
            "token_id": result["token_id"],
            "expires_at": result["expires_at"],
        },
    )
    return {
        "status": "success",
        "username": result["username"],
        "recovery_code": result["recovery_code"],
        "expires_at": result["expires_at"],
        "ttl_minutes": result["ttl_minutes"],
    }


@router.post("/accounts/{username}/reset-password")
async def reset_account_password(username: str, req: ResetPasswordRequest, request: Request = None):
    actor = _enforce_rest_auth_if_configured(request)
    existing = _load_account_row_by_username(username)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    _validate_password(req.new_password)
    pw_hash = _hash_password(req.new_password)
    now = int(time.time())

    db.execute(
        """
        UPDATE mcp_accounts
        SET password_hash = ?, failed_login_count = 0, locked_until = 0, updated_at = ?
        WHERE username = ?
        """,
        (pw_hash, now, username),
    )
    db.execute(
        "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
        (now, username),
    )
    db.commit()

    _log_audit(
        "account_password_reset",
        "success",
        actor_username=(actor or {}).get("username"),
        target_username=username,
        request=request,
    )
    return {"status": "success", "username": username}


@router.delete("/accounts/{username}")
async def delete_account(username: str, request: Request = None):
    actor = _enforce_rest_auth_if_configured(request)
    try:
        if username == "admin" and _count_other_active_admins(username) == 0:
            raise HTTPException(status_code=400, detail="Cannot delete the last active admin account.")

        now = int(time.time())
        db.execute(
            "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
            (now, username),
        )
        db.execute(
            "UPDATE auth_api_keys SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
            (now, username),
        )
        db.execute("DELETE FROM account_persona_profiles WHERE username = ?", (username,))
        db.execute("DELETE FROM mcp_accounts WHERE username = ?", (username,))
        db.commit()

        _log_audit(
            "account_deleted",
            "success",
            actor_username=(actor or {}).get("username"),
            target_username=username,
            request=request,
        )
        return {"status": "success", "message": f"Account '{username}' deleted."}
    except HTTPException:
        raise
    except Exception as exc:
        if db.conn:
            try:
                db.conn.rollback()
            except Exception:
                pass
        raise HTTPException(status_code=500, detail=f"Failed to delete account: {str(exc)}")


@router.get("/audit-logs")
async def get_audit_logs(
    request: Request = None,
    limit: int = Query(default=100),
    event_type: Optional[str] = Query(default=None),
    username: Optional[str] = Query(default=None),
):
    _enforce_rest_auth_if_configured(request)
    clauses: List[str] = []
    params: List[Any] = []

    if event_type and event_type.strip():
        clauses.append("event_type = ?")
        params.append(event_type.strip())
    if username and username.strip():
        clauses.append("(actor_username = ? OR target_username = ?)")
        uname = username.strip()
        params.extend([uname, uname])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    safe_limit = max(1, min(int(limit), 500))
    params.append(safe_limit)

    rows = db.fetchall(
        f"""
        SELECT id, event_type, actor_username, target_username,
               ip_address, user_agent, status, details, created_at
        FROM auth_audit_logs
        {where_sql}
        ORDER BY created_at DESC
        LIMIT ?
        """,
        tuple(params),
    )
    return {"status": "success", "logs": rows}


@router.get("/settings")
async def get_auth_settings_endpoint(request: Request = None):
    _enforce_rest_auth_if_configured(request)
    settings = _get_auth_settings()
    return {"status": "success", "settings": settings, **settings}


@router.put("/settings")
async def update_auth_settings_endpoint(req: AuthSettingsUpdateRequest, request: Request = None):
    actor = _enforce_rest_auth_if_configured(request)
    if is_odc_local_only():
        if req.allow_registration is True:
            _log_audit(
                "auth_settings_blocked",
                "denied",
                actor_username=(actor or {}).get("username"),
                request=request,
                details={"reason": "odc_local_only", "field": "allow_registration"},
            )
            raise HTTPException(
                status_code=403,
                detail="Cannot enable self-registration while ODC local-only mode is active.",
            )
        if req.require_rest_auth is False:
            _log_audit(
                "auth_settings_blocked",
                "denied",
                actor_username=(actor or {}).get("username"),
                request=request,
                details={"reason": "odc_local_only", "field": "require_rest_auth"},
            )
            raise HTTPException(
                status_code=403,
                detail="Cannot disable REST authentication while ODC local-only mode is active.",
            )

    now = int(time.time())
    updates: Dict[str, str] = {}

    if req.allow_registration is not None:
        locked_allow, _ = apply_odc_auth_locks(req.allow_registration, True)
        val_str = "true" if locked_allow else "false"
        updates["allow_registration"] = val_str
        os.environ["PB_ALLOW_REGISTRATION"] = val_str
        env.allow_registration = locked_allow

    if req.default_signup_role is not None:
        role_val = req.default_signup_role.strip().lower()
        if role_val not in ("collaborator", "reader"):
            raise HTTPException(
                status_code=400,
                detail="Invalid default_signup_role. Must be 'collaborator' or 'reader'.",
            )
        updates["default_signup_role"] = role_val
        os.environ["PB_DEFAULT_SIGNUP_ROLE"] = role_val
        env.default_signup_role = role_val

    if req.session_ttl_hours is not None:
        if req.session_ttl_hours < 1:
            raise HTTPException(status_code=400, detail="session_ttl_hours must be >= 1.")
        ttl_val = int(req.session_ttl_hours)
        updates["session_ttl_hours"] = str(ttl_val)
        os.environ["PB_SESSION_TTL_HOURS"] = str(ttl_val)
        env.session_ttl_hours = ttl_val

    if req.require_rest_auth is not None:
        _, locked_req = apply_odc_auth_locks(False, req.require_rest_auth)
        req_str = "true" if locked_req else "false"
        updates["require_rest_auth"] = req_str
        os.environ["PB_REQUIRE_REST_AUTH"] = req_str
        env.require_rest_auth = locked_req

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
    if updates:
        db.commit()

    settings = _get_auth_settings()
    _log_audit(
        "auth_settings_updated",
        "success",
        actor_username=(actor or {}).get("username"),
        request=request,
        details=updates,
    )
    return {"status": "success", "settings": settings, **settings}


@router.get("/tools")
async def list_available_tools(request: Request = None):
    _enforce_rest_auth_if_configured(request)
    try:
        from ...ai.mcp import mcp_server
        tools = mcp_server._tool_manager.list_tools()
        return {"tools": [t.name for t in tools]}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to fetch tools: {str(exc)}")
