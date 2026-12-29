# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""CodeVista-compatible OAuth 2.0 PKCE S256, RFC 8628 Device Flow, and Gateway Key Service.

Implements INV-06, INV-07, §3.1 wire formats, and Plan §2.10 using dual-dialect
SQLite/PostgreSQL helpers from ``.db_tx`` (``?`` placeholders and ``atomic_txn()``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from ..core.db import db
from .config import GatewaySettings, get_gateway_settings
from .db_tx import atomic_txn, execute_rowcount, fetchall, fetchone, select_for_update
from .presets import ODC_ROLE_PRESETS, effective_model_set
from .schema import ensure_gateway_schema
from .validators import (
    CODE_CHALLENGE_RE,
    sanitize_client_meta,
    validate_redirect_uri,
    validate_user_code,
    verify_pkce_s256,
)

logger = logging.getLogger("gateway.oauth_service")

KEY_PREFIX_ACCESS = "pb_gw_"
KEY_PREFIX_REFRESH = "pbrt_"
KEY_PREFIX_CODE = "pbac_"
KEY_PREFIX_DEVICE = "pbdc_"
USER_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

_EXPECTED_CLIENT_ID = "codevista"
_ROLE_RANK: Dict[str, int] = {"reader": 1, "collaborator": 2, "admin": 3}
_HARD_DENY_LLM_PRESETS = frozenset({"auditor", "client"})
_MAX_DEVICE_POLL_INTERVAL = 30
_MAX_USER_CODE_ATTEMPTS = 16


class OAuthError(ValueError):
    """RFC 6749 / RFC 8628 error carrying wire ``error`` code and HTTP status."""

    def __init__(self, error: str, description: str = "", status_code: int = 400) -> None:
        super().__init__(description or error)
        self.error = error
        self.description = description
        self.status_code = int(status_code)


def _new_token(prefix: str) -> str:
    """Generate a high-entropy URL-safe opaque token with the required prefix."""
    return f"{prefix}{secrets.token_urlsafe(32)}"


def _hash(raw: str) -> str:
    """Return lowercase SHA-256 hex digest of ``raw``."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fallback_email(username: str, email: Optional[str], domain: str) -> str:
    """Guarantee a non-null ``user.email`` for CodeVista schemas (INV-06)."""
    if isinstance(email, str) and email.strip():
        return email.strip()
    clean_user = (username or "user").strip() or "user"
    clean_domain = (domain or "odc.local").strip().lstrip("@") or "odc.local"
    return f"{clean_user}@{clean_domain}"


def _generate_user_code() -> str:
    chars = "".join(secrets.choice(USER_CODE_ALPHABET) for _ in range(8))
    return f"{chars[:4]}-{chars[4:]}"


def _utc_iso(epoch_seconds: int) -> str:
    return datetime.fromtimestamp(int(epoch_seconds), tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _utc_today_and_reset() -> Tuple[str, str]:
    now_dt = datetime.now(timezone.utc)
    usage_date = now_dt.strftime("%Y-%m-%d")
    next_midnight = datetime(
        now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc
    ) + timedelta(days=1)
    return usage_date, next_midnight.strftime("%Y-%m-%dT%H:%M:%SZ")


def _lower_role(role_a: Optional[str], role_b: Optional[str]) -> str:
    ra = (role_a or "reader").strip().lower()
    rb = (role_b or "reader").strip().lower()
    if ra not in _ROLE_RANK:
        ra = "reader"
    if rb not in _ROLE_RANK:
        rb = "reader"
    return ra if _ROLE_RANK[ra] <= _ROLE_RANK[rb] else rb


def _intersect_scopes(scope_a: Optional[str], scope_b: Optional[str]) -> str:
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
    out: List[str] = []
    for item in list_a:
        if item in set_b and item not in seen:
            seen.add(item)
            out.append(item)
    return ",".join(out) if out else "__none__"


def _insert_audit_in_txn(
    event_type: str,
    status: str,
    *,
    actor_username: Optional[str] = None,
    target_username: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    now: Optional[int] = None,
) -> None:
    """Write an ``auth_audit_logs`` row inside the active transaction without committing."""
    ts = int(now if now is not None else time.time())
    audit_id = f"aud_{secrets.token_hex(12)}"
    details_str = json.dumps(details) if details is not None else None
    try:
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
                None,
                None,
                status,
                details_str,
                ts,
            ),
        )
    except Exception as exc:
        logger.debug("Skipping in-txn audit insert for %s: %s", event_type, exc)


def _fetch_account_row(username: str) -> Optional[Dict[str, Any]]:
    return fetchone(
        """
        SELECT username, role, allowed_tools, allowed_projects, email,
               display_name, status, role_preset, primary_project_id,
               last_login_at
        FROM mcp_accounts
        WHERE username = ?
        """,
        (username,),
    )


def _resolve_role_preset(account_row: Dict[str, Any]) -> str:
    preset = (account_row.get("role_preset") or "").strip().lower()
    if preset:
        return preset
    username = (account_row.get("username") or "").strip()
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
    base_role = (account_row.get("role") or "reader").strip().lower()
    if base_role == "admin":
        return "admin"
    if base_role == "reader":
        return "client"
    return "developer"


def _is_llm_allowed(username: str, account_row: Dict[str, Any]) -> bool:
    """Return False for ``auditor``/``client`` or users with ``llm_enabled = 0``."""
    role_preset = _resolve_role_preset(account_row)
    if role_preset in _HARD_DENY_LLM_PRESETS:
        return False
    policy = fetchone(
        "SELECT llm_enabled FROM user_llm_policies WHERE username = ?",
        (username,),
    )
    if policy is not None:
        return bool(policy.get("llm_enabled"))
    preset_def = ODC_ROLE_PRESETS.get(role_preset)
    if preset_def is not None:
        return bool(preset_def.llm_enabled)
    return True


def _resolve_default_project_id(
    account_row: Dict[str, Any], explicit_project_id: Optional[str] = None
) -> Optional[str]:
    if explicit_project_id and str(explicit_project_id).strip():
        return str(explicit_project_id).strip()
    primary = account_row.get("primary_project_id")
    if primary and str(primary).strip():
        return str(primary).strip()
    raw_allowed = (account_row.get("allowed_projects") or "").strip()
    if raw_allowed and raw_allowed not in ("*", "__none__"):
        for item in raw_allowed.split(","):
            cand = item.strip()
            if cand and cand not in ("*", "__none__"):
                return cand
    return None


def _resolve_project_info(project_id: Optional[str]) -> Optional[Dict[str, str]]:
    if not project_id:
        return None
    pid = str(project_id).strip()
    if not pid:
        return None
    try:
        row = fetchone(
            "SELECT project_id, name FROM master_projects WHERE project_id = ?",
            (pid,),
        )
        if row and row.get("project_id"):
            found_id = str(row["project_id"])
            return {
                "id": found_id,
                "code": found_id,
                "name": str(row.get("name") or found_id),
            }
    except Exception:
        pass
    return {"id": pid, "code": pid, "name": pid}


def _resolve_effective_key_ttl(
    project_id: Optional[str], default_ttl_seconds: int, account_row: Dict[str, Any]
) -> int:
    ttl = max(1, int(default_ttl_seconds))
    if not project_id:
        return ttl
    if (account_row.get("role") or "").strip().lower() == "admin":
        return ttl
    proj_policy = fetchone(
        "SELECT max_key_ttl_days FROM project_policies WHERE project_id = ?",
        (project_id,),
    )
    if proj_policy and proj_policy.get("max_key_ttl_days") is not None:
        max_days = int(proj_policy["max_key_ttl_days"])
        if max_days > 0:
            ttl = min(ttl, max_days * 86400)
    return max(1, ttl)


def _resolve_models_for_user(
    username: str, project_id: Optional[str], account_row: Dict[str, Any]
) -> List[str]:
    if not _is_llm_allowed(username, account_row):
        return []
    role_preset = _resolve_role_preset(account_row)
    preset_obj = ODC_ROLE_PRESETS.get(role_preset)
    user_rank = preset_obj.min_tier_rank if preset_obj is not None else 2

    rows = fetchall(
        "SELECT alias_id, min_role_tier FROM gateway_models WHERE is_enabled = 1 ORDER BY alias_id"
    )
    enabled_aliases: List[str] = []
    for r in rows:
        alias = r.get("alias_id")
        if not alias:
            continue
        tier_name = (r.get("min_role_tier") or "trainee").strip().lower()
        tier_preset = ODC_ROLE_PRESETS.get(tier_name)
        min_rank = tier_preset.min_tier_rank if tier_preset is not None else 0
        if user_rank >= min_rank:
            enabled_aliases.append(str(alias))

    if not enabled_aliases:
        return []

    user_policy = (
        fetchone(
            "SELECT llm_enabled, allowed_models_json FROM user_llm_policies WHERE username = ?",
            (username,),
        )
        or {}
    )
    proj_policy: Optional[Dict[str, Any]] = None
    if project_id:
        proj_policy = fetchone(
            "SELECT allow_all_models, allowed_models_json FROM project_policies WHERE project_id = ?",
            (project_id,),
        )

    if proj_policy is not None:
        return effective_model_set(proj_policy, user_policy, enabled_aliases)
    return effective_model_set({"allow_all_models": 1}, user_policy, enabled_aliases)


def _revoke_family_in_txn(
    family_id: str, username: Optional[str], now: int, *, log_reuse: bool
) -> int:
    execute_rowcount(
        "UPDATE oauth_refresh_tokens SET revoked_at = ? "
        "WHERE family_id = ? AND revoked_at IS NULL",
        (now, family_id),
    )
    revoked_keys_count = execute_rowcount(
        "UPDATE gateway_keys SET revoked_at = ? "
        "WHERE family_id = ? AND revoked_at IS NULL",
        (now, family_id),
    )
    if log_reuse:
        _insert_audit_in_txn(
            "security.refresh_token_reuse",
            "warning",
            actor_username=username,
            target_username=username,
            details={
                "family_id": family_id,
                "revoked_keys_count": revoked_keys_count,
            },
            now=now,
        )
    return revoked_keys_count


def _insert_refresh_token_in_txn(
    *,
    username: str,
    family_id: str,
    parent_id: Optional[str],
    project_id: Optional[str],
    device_id: Optional[str],
    client_type: Optional[str],
    ttl_seconds: int,
    now: int,
) -> Tuple[str, str]:
    raw_refresh = _new_token(KEY_PREFIX_REFRESH)
    refresh_id = f"rt_{uuid.uuid4().hex}"
    expires_at = now + max(1, int(ttl_seconds))
    db.execute(
        """
        INSERT INTO oauth_refresh_tokens (
            token_id, token_hash, family_id, parent_id, username,
            project_id, device_id, client_type, expires_at,
            consumed_at, revoked_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
        """,
        (
            refresh_id,
            _hash(raw_refresh),
            family_id,
            parent_id,
            username,
            project_id,
            device_id,
            client_type,
            expires_at,
            now,
        ),
    )
    return raw_refresh, refresh_id


def _issue_gateway_key_in_txn(
    username: str,
    *,
    project_id: Optional[str],
    ttl_seconds: int,
    issued_by: str,
    family_id: Optional[str],
    refresh_token_id: Optional[str],
    device_id: Optional[str],
    client_type: Optional[str],
    key_alias: Optional[str],
    now: int,
) -> Tuple[str, Dict[str, Any]]:
    raw_token = _new_token(KEY_PREFIX_ACCESS)
    key_id = f"gwk_{uuid.uuid4().hex}"
    key_prefix = raw_token[:12]
    token_hash = _hash(raw_token)
    eff_alias = (key_alias or "").strip() or (
        f"pb-{username[:12]}-{secrets.token_hex(4)}"
    )
    expires_at = now + max(1, int(ttl_seconds))
    clean_device = sanitize_client_meta(device_id, 128) if device_id else None
    clean_client = sanitize_client_meta(client_type, 64) if client_type else None

    db.execute(
        """
        INSERT INTO gateway_keys (
            key_id, key_alias, key_prefix, token_hash, username, project_id,
            family_id, refresh_token_id, device_id, client_type, issued_by,
            expires_at, last_used_at, revoked_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
        """,
        (
            key_id,
            eff_alias,
            key_prefix,
            token_hash,
            username,
            project_id,
            family_id,
            refresh_token_id,
            clean_device,
            clean_client,
            issued_by,
            expires_at,
            now,
        ),
    )
    key_row: Dict[str, Any] = {
        "key_id": key_id,
        "key_alias": eff_alias,
        "key_prefix": key_prefix,
        "username": username,
        "project_id": project_id,
        "family_id": family_id,
        "refresh_token_id": refresh_token_id,
        "device_id": clean_device,
        "client_type": clean_client,
        "issued_by": issued_by,
        "expires_at": expires_at,
        "last_used_at": None,
        "revoked_at": None,
        "created_at": now,
    }
    return raw_token, key_row


def _build_user_object(
    key_row: Dict[str, Any], account_row: Dict[str, Any], settings: GatewaySettings
) -> Dict[str, Any]:
    username = str(account_row.get("username") or key_row.get("username") or "")
    email = fallback_email(
        username, account_row.get("email"), settings.fallback_email_domain
    )
    display_name = account_row.get("display_name")
    name = (
        display_name.strip()
        if isinstance(display_name, str) and display_name.strip()
        else username
    )
    project_id = key_row.get("project_id") or account_row.get("primary_project_id")
    project_obj = _resolve_project_info(project_id) if project_id else None
    role_preset = _resolve_role_preset(account_row)
    return {
        "id": username,
        "email": email,
        "name": name,
        "team": str(project_id) if project_id else None,
        "project": project_obj,
        "role": role_preset,
    }


def _extract_quota_snapshot(
    username: str, project_id: Optional[str]
) -> Tuple[Optional[int], Optional[int], Optional[int], int, str]:
    user_policy = (
        fetchone(
            "SELECT rpm_limit, tpm_limit, daily_token_limit "
            "FROM user_llm_policies WHERE username = ?",
            (username,),
        )
        or {}
    )
    proj_policy: Dict[str, Any] = {}
    if project_id:
        proj_policy = (
            fetchone(
                "SELECT max_rpm_limit, max_tpm_limit, max_daily_token_limit "
                "FROM project_policies WHERE project_id = ?",
                (project_id,),
            )
            or {}
        )

    def _pick(u_key: str, p_key: str) -> Optional[int]:
        u_val = user_policy.get(u_key)
        if u_val is not None:
            return int(u_val)
        p_val = proj_policy.get(p_key)
        if p_val is not None:
            return int(p_val)
        return None

    rpm_limit = _pick("rpm_limit", "max_rpm_limit")
    tpm_limit = _pick("tpm_limit", "max_tpm_limit")
    daily_limit = _pick("daily_token_limit", "max_daily_token_limit")

    usage_date, reset_at_iso = _utc_today_and_reset()
    if project_id:
        usage_row = fetchone(
            "SELECT COALESCE(SUM(total_tokens), 0) AS total "
            "FROM gateway_usage_daily "
            "WHERE usage_date = ? AND username = ? AND project_id = ?",
            (usage_date, username, project_id),
        )
    else:
        usage_row = fetchone(
            "SELECT COALESCE(SUM(total_tokens), 0) AS total "
            "FROM gateway_usage_daily "
            "WHERE usage_date = ? AND username = ?",
            (usage_date, username),
        )
    tokens_used_today = int((usage_row or {}).get("total") or 0)
    return rpm_limit, tpm_limit, daily_limit, tokens_used_today, reset_at_iso


# ---------------------------------------------------------------------------
# Public API (Plan §2.10)
# ---------------------------------------------------------------------------


def issue_csrf(
    flow: str, context_hash: Optional[str] = None, ttl: int = 900
) -> Tuple[str, str]:
    """Issue a double-submit CSRF token and cookie nonce; store hashes only."""
    clean_flow = (flow or "").strip()
    if not clean_flow:
        raise OAuthError("invalid_request", "CSRF flow is required", 400)
    ensure_gateway_schema()
    csrf_token = secrets.token_hex(32)
    nonce = secrets.token_hex(32)
    now = int(time.time())
    expires_at = now + max(1, int(ttl))
    with atomic_txn():
        db.execute(
            """
            INSERT INTO oauth_csrf_tokens (
                token_hash, nonce_hash, flow, context_hash,
                expires_at, used_at, created_at
            ) VALUES (?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                _hash(csrf_token),
                _hash(nonce),
                clean_flow,
                context_hash,
                expires_at,
                now,
            ),
        )
    return csrf_token, nonce


def consume_csrf(
    csrf_token: str,
    nonce: str,
    flow: str,
    *,
    context_hash: Optional[str] = None,
) -> bool:
    """Atomically consume a matching CSRF challenge (one-time, unexpired).

    Callers for ``oauth_login`` should pass ``context_hash`` to enforce binding
    to the exact authorize request parameters.
    """
    if not csrf_token or not nonce or not flow:
        return False
    ensure_gateway_schema()
    now = int(time.time())
    with atomic_txn():
        if context_hash is not None:
            rc = execute_rowcount(
                """
                UPDATE oauth_csrf_tokens
                SET used_at = ?
                WHERE token_hash = ?
                  AND nonce_hash = ?
                  AND flow = ?
                  AND context_hash = ?
                  AND used_at IS NULL
                  AND expires_at > ?
                """,
                (
                    now,
                    _hash(csrf_token),
                    _hash(nonce),
                    flow.strip(),
                    context_hash,
                    now,
                ),
            )
        else:
            rc = execute_rowcount(
                """
                UPDATE oauth_csrf_tokens
                SET used_at = ?
                WHERE token_hash = ?
                  AND nonce_hash = ?
                  AND flow = ?
                  AND used_at IS NULL
                  AND expires_at > ?
                """,
                (
                    now,
                    _hash(csrf_token),
                    _hash(nonce),
                    flow.strip(),
                    now,
                ),
            )
    return rc == 1


def create_authorization_code(
    username: str, params: Dict[str, str], project_id: Optional[str]
) -> str:
    """Create and persist a single-use PKCE S256 authorization code (``pbac_*``)."""
    ensure_gateway_schema()
    clean_user = (username or "").strip()
    if not clean_user:
        raise OAuthError("invalid_grant", "Username is required", 400)
    if params.get("client_id") != _EXPECTED_CLIENT_ID:
        raise OAuthError("invalid_client", "client_id must be codevista", 400)
    if params.get("response_type") not in (None, "", "code"):
        raise OAuthError("invalid_request", "response_type must be code", 400)
    if params.get("code_challenge_method") != "S256":
        raise OAuthError(
            "invalid_request", "code_challenge_method must be S256", 400
        )

    code_challenge = params.get("code_challenge") or ""
    if not isinstance(code_challenge, str) or not CODE_CHALLENGE_RE.fullmatch(
        code_challenge
    ):
        raise OAuthError("invalid_request", "Invalid code_challenge format", 400)

    try:
        redirect_uri = validate_redirect_uri(params.get("redirect_uri", ""))
    except ValueError as exc:
        raise OAuthError("invalid_request", str(exc), 400) from exc

    device_id = (
        sanitize_client_meta(params.get("device_id"), 128)
        if params.get("device_id")
        else None
    )
    client_type = (
        sanitize_client_meta(params.get("client_type"), 64)
        if params.get("client_type")
        else None
    )
    settings = get_gateway_settings()
    raw_code = _new_token(KEY_PREFIX_CODE)
    now = int(time.time())
    expires_at = now + settings.auth_code_ttl_seconds

    with atomic_txn():
        account_row = _fetch_account_row(clean_user)
        if (
            not account_row
            or (account_row.get("status") or "active").strip().lower() != "active"
        ):
            raise OAuthError("invalid_grant", "Account is not active", 400)
        db.execute(
            """
            INSERT INTO oauth_codes (
                code_hash, username, client_id, redirect_uri,
                code_challenge, code_challenge_method, device_id,
                client_type, project_id, expires_at, consumed_at, created_at
            ) VALUES (?, ?, ?, ?, ?, 'S256', ?, ?, ?, ?, NULL, ?)
            """,
            (
                _hash(raw_code),
                clean_user,
                _EXPECTED_CLIENT_ID,
                redirect_uri,
                code_challenge,
                device_id,
                client_type,
                project_id,
                expires_at,
                now,
            ),
        )
    return raw_code


def exchange_authorization_code(
    code: str, code_verifier: str, redirect_uri: str, client_id: str
) -> Dict[str, Any]:
    """Atomically exchange a PKCE S256 authorization code for a CodeVista token bundle."""
    ensure_gateway_schema()
    if client_id != _EXPECTED_CLIENT_ID:
        raise OAuthError("invalid_client", "client_id must be codevista", 400)
    if not code or not code_verifier or not redirect_uri:
        raise OAuthError("invalid_request", "Missing required parameter", 400)

    settings = get_gateway_settings()
    now = int(time.time())
    code_hash = _hash(code)

    pending_error: Optional[OAuthError] = None
    key_row: Optional[Dict[str, Any]] = None
    account_row: Optional[Dict[str, Any]] = None
    raw_access_token = ""
    raw_refresh_token = ""
    effective_project_id: Optional[str] = None
    username = ""

    with atomic_txn():
        row = select_for_update(
            "SELECT * FROM oauth_codes WHERE code_hash = ?",
            (code_hash,),
        )
        if not row:
            pending_error = OAuthError("invalid_grant", "Invalid authorization code", 400)
        elif row.get("client_id") != client_id:
            pending_error = OAuthError("invalid_grant", "Authorization code client mismatch", 400)
        elif row.get("consumed_at") is not None:
            pending_error = OAuthError("invalid_grant", "Authorization code already used", 400)
        elif int(row.get("expires_at") or 0) <= now:
            pending_error = OAuthError("invalid_grant", "Authorization code expired", 400)
        else:
            consumed = execute_rowcount(
                """
                UPDATE oauth_codes
                SET consumed_at = ?
                WHERE code_hash = ? AND consumed_at IS NULL AND expires_at > ?
                """,
                (now, code_hash, now),
            )
            if consumed != 1:
                pending_error = OAuthError(
                    "invalid_grant", "Authorization code already used or expired", 400
                )
            else:
                stored_redirect = str(row.get("redirect_uri") or "")
                if not hmac.compare_digest(
                    stored_redirect.encode("utf-8"), redirect_uri.encode("utf-8")
                ):
                    pending_error = OAuthError("invalid_grant", "redirect_uri mismatch", 400)
                elif not verify_pkce_s256(
                    code_verifier, str(row.get("code_challenge") or "")
                ):
                    pending_error = OAuthError("invalid_grant", "Invalid PKCE code_verifier", 400)
                else:
                    username = str(row["username"])
                    account_row = _fetch_account_row(username)
                    if (
                        not account_row
                        or (account_row.get("status") or "active").strip().lower()
                        != "active"
                    ):
                        pending_error = OAuthError(
                            "invalid_grant", "Account is disabled or inactive", 400
                        )
                    elif not _is_llm_allowed(username, account_row):
                        pending_error = OAuthError(
                            "access_denied",
                            "Role is not permitted to invoke LLM inference",
                            403,
                        )
                    else:
                        effective_project_id = _resolve_default_project_id(
                            account_row, row.get("project_id")
                        )
                        family_id = f"fam_{uuid.uuid4().hex}"
                        key_ttl = _resolve_effective_key_ttl(
                            effective_project_id,
                            settings.access_token_ttl_seconds,
                            account_row,
                        )
                        raw_refresh_token, refresh_id = _insert_refresh_token_in_txn(
                            username=username,
                            family_id=family_id,
                            parent_id=None,
                            project_id=effective_project_id,
                            device_id=row.get("device_id"),
                            client_type=row.get("client_type"),
                            ttl_seconds=settings.refresh_token_ttl_seconds,
                            now=now,
                        )
                        raw_access_token, key_row = _issue_gateway_key_in_txn(
                            username,
                            project_id=effective_project_id,
                            ttl_seconds=key_ttl,
                            issued_by="oauth_pkce",
                            family_id=family_id,
                            refresh_token_id=refresh_id,
                            device_id=row.get("device_id"),
                            client_type=row.get("client_type"),
                            key_alias=None,
                            now=now,
                        )
                        db.execute(
                            "UPDATE mcp_accounts SET last_login_at = ? WHERE username = ?",
                            (now, username),
                        )

    if pending_error is not None:
        raise pending_error

    assert key_row is not None and account_row is not None
    models = _resolve_models_for_user(username, effective_project_id, account_row)
    return build_token_bundle(
        key_row,
        account_row,
        models,
        settings,
        access_token=raw_access_token,
        refresh_token=raw_refresh_token,
    )


def create_device_code(
    client_id: str,
    device_id: Optional[str],
    client_type: Optional[str],
    settings: GatewaySettings,
) -> Dict[str, Any]:
    """Create an RFC 8628 device authorization code pair (``pbdc_*`` + ``XXXX-XXXX``)."""
    ensure_gateway_schema()
    if not settings.allow_device_flow:
        raise OAuthError("access_denied", "Device authorization flow is disabled", 403)
    if client_id != _EXPECTED_CLIENT_ID:
        raise OAuthError("invalid_client", "client_id must be codevista", 400)

    clean_device = sanitize_client_meta(device_id, 128) if device_id else None
    clean_client = sanitize_client_meta(client_type, 64) if client_type else None
    raw_device_code = _new_token(KEY_PREFIX_DEVICE)
    device_code_hash = _hash(raw_device_code)
    now = int(time.time())
    expires_at = now + settings.device_code_ttl_seconds
    row_id = f"dev_{uuid.uuid4().hex}"

    user_code = ""
    with atomic_txn():
        for _ in range(_MAX_USER_CODE_ATTEMPTS):
            cand = _generate_user_code()
            exists = fetchone(
                "SELECT id FROM oauth_device_codes WHERE user_code = ?",
                (cand,),
            )
            if not exists:
                user_code = cand
                break
        if not user_code:
            raise OAuthError("server_error", "Could not allocate unique user_code", 500)

        db.execute(
            """
            INSERT INTO oauth_device_codes (
                id, device_code_hash, user_code, client_id, username, status,
                device_id, client_type, interval_seconds, slow_down_count,
                last_polled_at, decided_at, expires_at, consumed_at, created_at
            ) VALUES (?, ?, ?, ?, NULL, 'pending', ?, ?, ?, 0, NULL, NULL, ?, NULL, ?)
            """,
            (
                row_id,
                device_code_hash,
                user_code,
                _EXPECTED_CLIENT_ID,
                clean_device,
                clean_client,
                settings.device_poll_interval_seconds,
                expires_at,
                now,
            ),
        )

    verification_uri = f"{settings.public_base_url.rstrip('/')}/device"
    return {
        "device_code": raw_device_code,
        "user_code": user_code,
        "verification_uri": verification_uri,
        "verification_uri_complete": (
            f"{verification_uri}?user_code={quote(user_code, safe='')}"
        ),
        "expires_in": settings.device_code_ttl_seconds,
        "interval": settings.device_poll_interval_seconds,
    }


def poll_device_code(
    device_code: str, client_id: str, settings: GatewaySettings
) -> Dict[str, Any]:
    """Poll an RFC 8628 device code; atomically consume and issue tokens once approved."""
    ensure_gateway_schema()
    if not settings.allow_device_flow:
        raise OAuthError("access_denied", "Device authorization flow is disabled", 403)
    if client_id and client_id != _EXPECTED_CLIENT_ID:
        raise OAuthError("invalid_client", "client_id must be codevista", 400)
    if not device_code:
        raise OAuthError("invalid_request", "device_code is required", 400)

    now = int(time.time())
    dc_hash = _hash(device_code)

    pending_error: Optional[OAuthError] = None
    key_row: Optional[Dict[str, Any]] = None
    account_row: Optional[Dict[str, Any]] = None
    raw_access_token = ""
    raw_refresh_token = ""
    effective_project_id: Optional[str] = None
    username = ""

    with atomic_txn():
        row = select_for_update(
            "SELECT * FROM oauth_device_codes WHERE device_code_hash = ?",
            (dc_hash,),
        )
        if (
            not row
            or row.get("consumed_at") is not None
            or row.get("client_id") != _EXPECTED_CLIENT_ID
        ):
            pending_error = OAuthError(
                "invalid_grant", "Device code is invalid or already used", 400
            )
        elif int(row.get("expires_at") or 0) <= now:
            pending_error = OAuthError("expired_token", "Device code expired", 400)
        elif row.get("status") == "denied":
            pending_error = OAuthError(
                "access_denied", "Device authorization denied by user", 400
            )
        elif row.get("status") == "pending":
            last_polled_at = row.get("last_polled_at")
            cur_interval = int(
                row.get("interval_seconds") or settings.device_poll_interval_seconds
            )
            if last_polled_at is not None and (now - int(last_polled_at)) < cur_interval:
                new_slow_down = int(row.get("slow_down_count") or 0) + 1
                new_interval = min(_MAX_DEVICE_POLL_INTERVAL, cur_interval + 5)
                db.execute(
                    """
                    UPDATE oauth_device_codes
                    SET slow_down_count = ?, interval_seconds = ?, last_polled_at = ?
                    WHERE id = ?
                    """,
                    (new_slow_down, new_interval, now, row["id"]),
                )
                pending_error = OAuthError("slow_down", "Polling too frequently", 400)
            else:
                db.execute(
                    "UPDATE oauth_device_codes SET last_polled_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                pending_error = OAuthError(
                    "authorization_pending", "Authorization is pending", 400
                )
        elif row.get("status") == "approved":
            consumed = execute_rowcount(
                """
                UPDATE oauth_device_codes
                SET consumed_at = ?
                WHERE id = ?
                  AND status = 'approved'
                  AND consumed_at IS NULL
                  AND expires_at > ?
                """,
                (now, row["id"], now),
            )
            if consumed != 1:
                pending_error = OAuthError(
                    "invalid_grant", "Device code is invalid or already used", 400
                )
            else:
                username = str(row.get("username") or "").strip()
                account_row = _fetch_account_row(username) if username else None
                if (
                    not account_row
                    or (account_row.get("status") or "active").strip().lower()
                    != "active"
                ):
                    pending_error = OAuthError(
                        "access_denied", "Account is disabled or inactive", 400
                    )
                elif not _is_llm_allowed(username, account_row):
                    pending_error = OAuthError(
                        "access_denied",
                        "Role is not permitted to invoke LLM inference",
                        403,
                    )
                else:
                    effective_project_id = _resolve_default_project_id(account_row, None)
                    family_id = f"fam_{uuid.uuid4().hex}"
                    key_ttl = _resolve_effective_key_ttl(
                        effective_project_id,
                        settings.access_token_ttl_seconds,
                        account_row,
                    )
                    raw_refresh_token, refresh_id = _insert_refresh_token_in_txn(
                        username=username,
                        family_id=family_id,
                        parent_id=None,
                        project_id=effective_project_id,
                        device_id=row.get("device_id"),
                        client_type=row.get("client_type"),
                        ttl_seconds=settings.refresh_token_ttl_seconds,
                        now=now,
                    )
                    raw_access_token, key_row = _issue_gateway_key_in_txn(
                        username,
                        project_id=effective_project_id,
                        ttl_seconds=key_ttl,
                        issued_by="oauth_device",
                        family_id=family_id,
                        refresh_token_id=refresh_id,
                        device_id=row.get("device_id"),
                        client_type=row.get("client_type"),
                        key_alias=None,
                        now=now,
                    )
                    db.execute(
                        "UPDATE mcp_accounts SET last_login_at = ? WHERE username = ?",
                        (now, username),
                    )
        else:
            pending_error = OAuthError("invalid_grant", "Device code state invalid", 400)

    if pending_error is not None:
        raise pending_error

    assert key_row is not None and account_row is not None
    models = _resolve_models_for_user(username, effective_project_id, account_row)
    return build_token_bundle(
        key_row,
        account_row,
        models,
        settings,
        access_token=raw_access_token,
        refresh_token=raw_refresh_token,
    )


def approve_device_code(user_code: str, username: str, action: str) -> None:
    """Approve or deny a pending RFC 8628 device code after user authentication."""
    ensure_gateway_schema()
    clean_action = (action or "").strip().lower()
    if clean_action not in ("approve", "deny"):
        raise OAuthError("invalid_request", "action must be 'approve' or 'deny'", 400)
    try:
        norm_code = validate_user_code(user_code)
    except ValueError as exc:
        raise OAuthError("invalid_grant", "Invalid user_code", 400) from exc

    clean_user = (username or "").strip()
    if not clean_user:
        raise OAuthError("invalid_request", "username is required", 400)

    now = int(time.time())
    with atomic_txn():
        if clean_action == "approve":
            account_row = _fetch_account_row(clean_user)
            if (
                not account_row
                or (account_row.get("status") or "active").strip().lower() != "active"
            ):
                raise OAuthError("access_denied", "Account is disabled or inactive", 401)
            if not _is_llm_allowed(clean_user, account_row):
                raise OAuthError(
                    "access_denied",
                    "Role is not permitted to invoke LLM inference",
                    403,
                )

        row = select_for_update(
            "SELECT * FROM oauth_device_codes WHERE user_code = ?",
            (norm_code,),
        )
        if (
            not row
            or row.get("consumed_at") is not None
            or row.get("status") != "pending"
            or int(row.get("expires_at") or 0) <= now
        ):
            raise OAuthError(
                "invalid_grant",
                "Device code not found, already used, or expired",
                400,
            )

        new_status = "approved" if clean_action == "approve" else "denied"
        updated = execute_rowcount(
            """
            UPDATE oauth_device_codes
            SET status = ?, username = ?, decided_at = ?
            WHERE id = ?
              AND status = 'pending'
              AND consumed_at IS NULL
              AND expires_at > ?
            """,
            (new_status, clean_user, now, row["id"], now),
        )
        if updated != 1:
            raise OAuthError(
                "invalid_grant",
                "Device code not found, already used, or expired",
                400,
            )

        if clean_action == "approve":
            db.execute(
                "UPDATE mcp_accounts SET last_login_at = ? WHERE username = ?",
                (now, clean_user),
            )


def rotate_refresh_token(
    refresh_token: str, client_id: str, settings: GatewaySettings
) -> Dict[str, Any]:
    """Atomically rotate a refresh token with family-wide reuse detection (INV-07)."""
    ensure_gateway_schema()
    if client_id and client_id != _EXPECTED_CLIENT_ID:
        raise OAuthError("invalid_client", "client_id must be codevista", 400)
    if not refresh_token:
        raise OAuthError("invalid_request", "refresh_token is required", 400)

    now = int(time.time())
    token_hash = _hash(refresh_token)

    pending_error: Optional[OAuthError] = None
    key_row: Optional[Dict[str, Any]] = None
    account_row: Optional[Dict[str, Any]] = None
    raw_access_token = ""
    raw_new_refresh = ""
    effective_project_id: Optional[str] = None
    username = ""

    with atomic_txn():
        row = select_for_update(
            "SELECT * FROM oauth_refresh_tokens WHERE token_hash = ?",
            (token_hash,),
        )
        if not row:
            pending_error = OAuthError("invalid_grant", "Invalid refresh token", 400)
        elif row.get("consumed_at") is not None or row.get("revoked_at") is not None:
            _revoke_family_in_txn(
                str(row["family_id"]), row.get("username"), now, log_reuse=True
            )
            pending_error = OAuthError(
                "invalid_grant",
                "Refresh token reuse detected; session revoked",
                400,
            )
        else:
            claimed = execute_rowcount(
                """
                UPDATE oauth_refresh_tokens
                SET consumed_at = ?
                WHERE token_id = ?
                  AND consumed_at IS NULL
                  AND revoked_at IS NULL
                  AND expires_at > ?
                """,
                (now, row["token_id"], now),
            )
            if claimed != 1:
                reread = select_for_update(
                    "SELECT * FROM oauth_refresh_tokens WHERE token_id = ?",
                    (row["token_id"],),
                )
                if reread and (
                    reread.get("consumed_at") is not None
                    or reread.get("revoked_at") is not None
                ):
                    _revoke_family_in_txn(
                        str(reread["family_id"]),
                        reread.get("username"),
                        now,
                        log_reuse=True,
                    )
                    pending_error = OAuthError(
                        "invalid_grant",
                        "Refresh token reuse detected; session revoked",
                        400,
                    )
                else:
                    execute_rowcount(
                        "UPDATE gateway_keys SET revoked_at = ? "
                        "WHERE family_id = ? AND revoked_at IS NULL",
                        (now, row["family_id"]),
                    )
                    pending_error = OAuthError(
                        "invalid_grant", "Refresh token expired", 400
                    )
            else:
                username = str(row["username"])
                account_row = _fetch_account_row(username)
                if (
                    not account_row
                    or (account_row.get("status") or "active").strip().lower()
                    != "active"
                ):
                    _revoke_family_in_txn(
                        str(row["family_id"]), username, now, log_reuse=False
                    )
                    pending_error = OAuthError(
                        "invalid_grant", "Account is disabled or inactive", 400
                    )
                elif not _is_llm_allowed(username, account_row):
                    _revoke_family_in_txn(
                        str(row["family_id"]), username, now, log_reuse=False
                    )
                    pending_error = OAuthError(
                        "access_denied",
                        "Role is not permitted to invoke LLM inference",
                        403,
                    )
                else:
                    family_id = str(row["family_id"])
                    effective_project_id = _resolve_default_project_id(
                        account_row, row.get("project_id")
                    )
                    key_ttl = _resolve_effective_key_ttl(
                        effective_project_id,
                        settings.access_token_ttl_seconds,
                        account_row,
                    )
                    execute_rowcount(
                        "UPDATE gateway_keys SET revoked_at = ? "
                        "WHERE refresh_token_id = ? AND revoked_at IS NULL",
                        (now, row["token_id"]),
                    )
                    raw_new_refresh, new_refresh_id = _insert_refresh_token_in_txn(
                        username=username,
                        family_id=family_id,
                        parent_id=str(row["token_id"]),
                        project_id=effective_project_id,
                        device_id=row.get("device_id"),
                        client_type=row.get("client_type"),
                        ttl_seconds=settings.refresh_token_ttl_seconds,
                        now=now,
                    )
                    raw_access_token, key_row = _issue_gateway_key_in_txn(
                        username,
                        project_id=effective_project_id,
                        ttl_seconds=key_ttl,
                        issued_by="oauth_refresh",
                        family_id=family_id,
                        refresh_token_id=new_refresh_id,
                        device_id=row.get("device_id"),
                        client_type=row.get("client_type"),
                        key_alias=None,
                        now=now,
                    )

    if pending_error is not None:
        raise pending_error

    assert key_row is not None and account_row is not None
    models = _resolve_models_for_user(username, effective_project_id, account_row)
    return build_token_bundle(
        key_row,
        account_row,
        models,
        settings,
        access_token=raw_access_token,
        refresh_token=raw_new_refresh,
    )


def issue_gateway_key(
    username: str,
    *,
    project_id: Optional[str],
    ttl_seconds: int,
    issued_by: str,
    family_id: Optional[str] = None,
    refresh_token_id: Optional[str] = None,
    device_id: Optional[str] = None,
    client_type: Optional[str] = None,
    key_alias: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Issue a new ``pb_gw_*`` gateway access key and persist only its SHA-256 hash."""
    ensure_gateway_schema()
    clean_user = (username or "").strip()
    if not clean_user:
        raise OAuthError("invalid_request", "username is required", 400)
    if int(ttl_seconds) < 1:
        raise OAuthError("invalid_request", "ttl_seconds must be positive", 400)

    now = int(time.time())
    with atomic_txn():
        return _issue_gateway_key_in_txn(
            clean_user,
            project_id=project_id,
            ttl_seconds=int(ttl_seconds),
            issued_by=(issued_by or "system").strip() or "system",
            family_id=family_id,
            refresh_token_id=refresh_token_id,
            device_id=device_id,
            client_type=client_type,
            key_alias=key_alias,
            now=now,
        )


def resolve_gateway_token(raw_token: str) -> Optional[Dict[str, Any]]:
    """Resolve a Bearer ``pb_gw_*`` or ``pb_pat_*`` token without caching.

    Returns ``None`` unless ``revoked_at IS NULL``, ``expires_at > now``, and
    the owning ``mcp_accounts`` row has ``status == 'active'``.
    """
    if not isinstance(raw_token, str):
        return None
    token = raw_token.strip()
    if not token:
        return None

    ensure_gateway_schema()
    now = int(time.time())
    token_hash = _hash(token)

    gw_row = fetchone(
        """
        SELECT
            k.key_id, k.key_alias, k.key_prefix, k.username, k.project_id,
            k.family_id, k.refresh_token_id, k.device_id, k.client_type,
            k.issued_by, k.expires_at, k.last_used_at, k.revoked_at, k.created_at,
            a.role, a.allowed_tools, a.allowed_projects, a.email,
            a.display_name, a.status, a.role_preset, a.primary_project_id
        FROM gateway_keys k
        JOIN mcp_accounts a ON a.username = k.username
        WHERE k.token_hash = ?
        """,
        (token_hash,),
    )
    if gw_row is not None:
        if gw_row.get("revoked_at") is not None:
            return None
        exp = gw_row.get("expires_at")
        if exp is None or int(exp) <= now:
            return None
        if (gw_row.get("status") or "active").strip().lower() != "active":
            return None
        with atomic_txn():
            db.execute(
                "UPDATE gateway_keys SET last_used_at = ? WHERE key_id = ?",
                (now, gw_row["key_id"]),
            )
        out = dict(gw_row)
        out["key_type"] = "gateway_key"
        out["last_used_at"] = now
        return out

    if token.startswith("pb_pat_"):
        pat_row = fetchone(
            """
            SELECT
                k.key_id, k.key_prefix, k.name, k.username, k.role_scope,
                k.allowed_tools AS key_allowed_tools,
                k.allowed_projects AS key_allowed_projects,
                k.expires_at, k.last_used_at, k.revoked_at, k.created_at,
                a.role AS user_role,
                a.allowed_tools AS user_allowed_tools,
                a.allowed_projects AS user_allowed_projects,
                a.email, a.display_name, a.status, a.role_preset,
                a.primary_project_id
            FROM auth_api_keys k
            JOIN mcp_accounts a ON a.username = k.username
            WHERE k.token_hash = ?
            """,
            (token_hash,),
        )
        if pat_row is not None:
            if pat_row.get("revoked_at") is not None:
                return None
            exp = pat_row.get("expires_at")
            if exp is None or int(exp) <= now:
                return None
            if (pat_row.get("status") or "active").strip().lower() != "active":
                return None
            with atomic_txn():
                db.execute(
                    "UPDATE auth_api_keys SET last_used_at = ? WHERE key_id = ?",
                    (now, pat_row["key_id"]),
                )
            eff_role = _lower_role(pat_row.get("role_scope"), pat_row.get("user_role"))
            eff_tools = _intersect_scopes(
                pat_row.get("key_allowed_tools"), pat_row.get("user_allowed_tools")
            )
            eff_projects = _intersect_scopes(
                pat_row.get("key_allowed_projects"),
                pat_row.get("user_allowed_projects"),
            )
            project_id: Optional[str] = None
            if (
                eff_projects
                and eff_projects not in ("*", "__none__")
                and "," not in eff_projects
            ):
                project_id = eff_projects
            else:
                primary = pat_row.get("primary_project_id")
                if primary and str(primary).strip():
                    project_id = str(primary).strip()

            return {
                "key_id": pat_row["key_id"],
                "key_alias": f"pat:{pat_row['key_prefix']}",
                "key_prefix": pat_row["key_prefix"],
                "key_type": "pat",
                "username": pat_row["username"],
                "project_id": project_id,
                "family_id": None,
                "refresh_token_id": None,
                "device_id": None,
                "client_type": "pat",
                "issued_by": pat_row.get("name"),
                "role": eff_role,
                "role_preset": pat_row.get("role_preset"),
                "allowed_tools": eff_tools,
                "allowed_projects": eff_projects,
                "email": pat_row.get("email"),
                "display_name": pat_row.get("display_name"),
                "status": pat_row.get("status"),
                "primary_project_id": pat_row.get("primary_project_id"),
                "expires_at": pat_row.get("expires_at"),
                "last_used_at": now,
                "revoked_at": None,
                "created_at": pat_row.get("created_at"),
            }

    return None


def revoke_token(raw_token: str, token_type_hint: Optional[str] = None) -> bool:
    """Revoke a refresh token (entire family), gateway key, or PAT by raw token."""
    if not isinstance(raw_token, str):
        return False
    token = raw_token.strip()
    if not token:
        return False

    ensure_gateway_schema()
    now = int(time.time())
    token_hash = _hash(token)
    hint = (token_type_hint or "").strip().lower()

    with atomic_txn():
        if hint == "refresh_token" or token.startswith(KEY_PREFIX_REFRESH):
            rt_row = select_for_update(
                "SELECT token_id, family_id, username FROM oauth_refresh_tokens "
                "WHERE token_hash = ?",
                (token_hash,),
            )
            if rt_row is not None:
                _revoke_family_in_txn(
                    str(rt_row["family_id"]),
                    rt_row.get("username"),
                    now,
                    log_reuse=False,
                )
                return True
            return False

        rt_row = select_for_update(
            "SELECT token_id, family_id, username FROM oauth_refresh_tokens "
            "WHERE token_hash = ?",
            (token_hash,),
        )
        if rt_row is not None:
            _revoke_family_in_txn(
                str(rt_row["family_id"]),
                rt_row.get("username"),
                now,
                log_reuse=False,
            )
            return True

        gw_row = select_for_update(
            "SELECT key_id FROM gateway_keys WHERE token_hash = ?",
            (token_hash,),
        )
        if gw_row is not None:
            execute_rowcount(
                "UPDATE gateway_keys SET revoked_at = ? "
                "WHERE key_id = ? AND revoked_at IS NULL",
                (now, gw_row["key_id"]),
            )
            return True

        if token.startswith("pb_pat_"):
            pat_row = select_for_update(
                "SELECT key_id FROM auth_api_keys WHERE token_hash = ?",
                (token_hash,),
            )
            if pat_row is not None:
                execute_rowcount(
                    "UPDATE auth_api_keys SET revoked_at = ? "
                    "WHERE key_id = ? AND revoked_at IS NULL",
                    (now, pat_row["key_id"]),
                )
                return True

    return False


def build_token_bundle(
    key_row: Dict[str, Any],
    account_row: Dict[str, Any],
    models: List[str],
    settings: GatewaySettings,
    *,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Build exact CodeVista ``TokenBundleSchema`` response payload (INV-06, §3.1)."""
    raw_access = (
        access_token
        if access_token is not None
        else str(key_row.get("access_token") or "")
    )
    raw_refresh = (
        refresh_token
        if refresh_token is not None
        else (key_row.get("refresh_token") or None)
    )
    created_at = key_row.get("created_at")
    expires_at = key_row.get("expires_at")
    if created_at is not None and expires_at is not None:
        expires_in = max(0, int(expires_at) - int(created_at))
    elif expires_at is not None:
        expires_in = max(0, int(expires_at) - int(time.time()))
    else:
        expires_in = settings.access_token_ttl_seconds

    bundle: Dict[str, Any] = {
        "access_token": raw_access,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "gateway_url": settings.public_gateway_url,
        "user": _build_user_object(key_row, account_row, settings),
        "models": list(models),
    }
    if raw_refresh:
        bundle["refresh_token"] = str(raw_refresh)
    return bundle


def build_user_info(
    key_row: Dict[str, Any],
    account_row: Dict[str, Any],
    models: List[str],
    settings: GatewaySettings,
) -> Dict[str, Any]:
    """Build exact CodeVista ``UserInfoSchema`` response payload (INV-06, §3.1)."""
    user_obj = _build_user_object(key_row, account_row, settings)
    username = user_obj["id"]
    project_id = key_row.get("project_id") or account_row.get("primary_project_id")
    rpm_limit, tpm_limit, daily_limit, tokens_used_today, reset_at_iso = (
        _extract_quota_snapshot(username, project_id)
    )
    expires_at = key_row.get("expires_at")
    expires_at_iso = _utc_iso(int(expires_at)) if expires_at is not None else None

    return {
        "user": user_obj,
        "gateway_url": settings.public_gateway_url,
        "models": list(models),
        "expires_at": expires_at_iso,
        "max_budget_usd": None,
        "spend_usd": 0.0,
        "rpm_limit": rpm_limit,
        "tpm_limit": tpm_limit,
        "daily_token_limit": daily_limit,
        "tokens_used_today": tokens_used_today,
        "quota_reset_at": reset_at_iso,
    }
