"""Shared GES ODC Gateway & Hierarchical IAM test helpers (GES-16).

Provides isolated SQLite Master DB bootstrapping, ODC role-preset account
seeding, session login, admin seed-token rotation, lifespan-managed FastAPI
``TestClient`` context management, and RFC 7636 PKCE S256 pair generation.

Never mutates any live PostgreSQL database.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.gateway import quota, schema as gateway_schema, upstream_pool
from projectbrain.gateway.presets import ODC_ROLE_PRESETS, get_preset
from projectbrain.gateway.schema import ensure_gateway_schema
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.routes import oauth_broker

# Deterministic valid 64-hex (32-byte) secret key for isolated test runs.
TEST_PB_SECRET_KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

_AMBIENT_CLEAR_ENV_VARS: Tuple[str, ...] = (
    "PB_DB_URL",
    "OM_DB_URL",
    "PB_ALLOWED_UPSTREAM_HOSTS",
    "PB_TRUSTED_PROXIES",
    "PB_PROJECT_DB_PREFIX",
    "OPENAI_API_KEY",
    "OM_OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "OM_GEMINI_KEY",
    "OM_MINIMAX_API_KEY",
    "PB_OAUTH_ALLOW_DEVICE_FLOW",
    "PB_OAUTH_ACCESS_TOKEN_TTL_SECONDS",
    "PB_OAUTH_REFRESH_TOKEN_TTL_SECONDS",
    "PB_OAUTH_AUTH_CODE_TTL_SECONDS",
    "PB_OAUTH_DEVICE_CODE_TTL_SECONDS",
    "PB_OAUTH_DEVICE_POLL_INTERVAL_SECONDS",
    "PB_OAUTH_FALLBACK_EMAIL_DOMAIN",
    "PB_OAUTH_RATE_LIMIT_IP_MAX",
    "PB_OAUTH_RATE_LIMIT_USER_MAX",
    "PB_GATEWAY_AUDIT_PREVIEW_CHARS",
    "PB_AUDIT_RETENTION_DAYS",
)


def _clear_upstream_registry_cache() -> None:
    reg = upstream_pool.registry
    with reg._lock:
        reg._upstreams.clear()
        reg._queues.clear()
        reg._queue_signatures.clear()


def _reset_rate_limiters() -> None:
    quota.reset_limiters()
    auth_routes._auth_rate_limiter.reset()
    server_api._client_write_rate_limiter.reset()
    oauth_broker._oauth_ip_limiter.reset()
    oauth_broker._oauth_user_limiter.reset()


def make_ges_env(
    monkeypatch: Any,
    tmp_path: Union[Path, str],
    *,
    local_only: bool = True,
    block_secrets: bool = True,
    audit_mode: str = "metadata_only",
    extra_env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Configure a fully isolated SQLite GES test environment under ``tmp_path``.

    Resets the Master DB connection to a fresh temporary SQLite file, initializes
    auth and gateway schemas, clears in-memory rate limiters, and reloads the
    upstream registry. All process-level monkeypatches undo automatically on
    pytest teardown.
    """
    base_dir = Path(tmp_path)
    base_dir.mkdir(parents=True, exist_ok=True)
    temp_db_path = base_dir / "ges_master.db"
    database_url = f"sqlite:///{temp_db_path}"
    blob_root = base_dir / "doc_blobs"

    for key in _AMBIENT_CLEAR_ENV_VARS:
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("OM_METADATA_BACKEND", "sqlite")
    monkeypatch.setenv("PB_METADATA_BACKEND", "sqlite")
    monkeypatch.setenv("PB_DB_PATH", str(temp_db_path))
    monkeypatch.setenv("OM_DB_PATH", str(temp_db_path))
    monkeypatch.setenv("PB_DOC_BLOB_ROOT", str(blob_root))
    monkeypatch.setenv("PB_EMBED_KIND", "synthetic")
    monkeypatch.setenv("OM_EMBED_KIND", "synthetic")
    monkeypatch.setenv("OM_EMBED_PROVIDER", "synthetic")
    monkeypatch.setenv("PB_ODC_LOCAL_ONLY", "true" if local_only else "false")
    monkeypatch.setenv("PB_GATEWAY_BLOCK_SECRETS", "true" if block_secrets else "false")
    monkeypatch.setenv("PB_GATEWAY_AUDIT_MODE", str(audit_mode))
    monkeypatch.setenv("PB_SECRET_KEY", TEST_PB_SECRET_KEY)
    monkeypatch.setenv("PB_PUBLIC_BASE_URL", "http://testserver")
    monkeypatch.setenv("PB_PUBLIC_GATEWAY_URL", "http://testserver/v1")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setenv("PB_ALLOW_REGISTRATION", "false")
    monkeypatch.setenv("MINIMAX_API_KEY", "")

    if extra_env:
        for k, v in extra_env.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, str(v))

    monkeypatch.setattr(env, "db_backend", "sqlite")
    monkeypatch.setattr(env, "db_url", database_url)
    monkeypatch.setattr(env, "db_path", str(temp_db_path))
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "odc_local_only", bool(local_only))
    monkeypatch.setattr(env, "require_rest_auth", True)
    monkeypatch.setattr(env, "allow_registration", False)
    monkeypatch.setattr(env, "gateway_block_secrets", bool(block_secrets))
    monkeypatch.setattr(env, "gateway_audit_mode", str(audit_mode))
    monkeypatch.setattr(env, "public_base_url", "http://testserver")
    monkeypatch.setattr(env, "public_gateway_url", "http://testserver/v1")
    monkeypatch.setattr(env, "minimax_key", "")
    monkeypatch.setattr(env, "openai_key", "")
    monkeypatch.setattr(env, "gemini_key", "")
    monkeypatch.setattr(env, "gateway_allowed_upstream_hosts", [])
    monkeypatch.setattr(env, "project_db_prefix", "pb_proj_")
    monkeypatch.setattr(env, "multi_db_enabled", True)

    tenant_manager.reset()
    _clear_upstream_registry_cache()
    _reset_rate_limiters()

    # Detach any prior DB handle via monkeypatch (never mutating live PG).
    monkeypatch.setattr(db, "conn", None)
    monkeypatch.setattr(db, "is_postgres", False)
    monkeypatch.setattr(auth_routes, "_ensured_conn", None)
    monkeypatch.setattr(auth_routes, "_ensured_db_url", None)
    monkeypatch.setattr(gateway_schema, "_ensured_conn", None)
    monkeypatch.setattr(gateway_schema, "_ensured_db_url", None)

    db.connect()
    temp_conn = db.conn
    tenant_manager.bind_master_db(db)
    tenant_manager.ensure_master_catalog()
    auth_routes.init_auth_system()
    ensure_gateway_schema()
    quota.reset_limiters()
    upstream_pool.registry.reload_from_db()

    return {
        "db_path": temp_db_path,
        "database_url": database_url,
        "secret_key": TEST_PB_SECRET_KEY,
        "public_base_url": "http://testserver",
        "public_gateway_url": "http://testserver/v1",
        "local_only": bool(local_only),
        "block_secrets": bool(block_secrets),
        "audit_mode": str(audit_mode),
        "tmp_path": base_dir,
        "_conn": temp_conn,
    }


def _normalize_allowed_projects(
    allowed_projects: Union[str, Sequence[str]],
) -> Tuple[str, Optional[str]]:
    if isinstance(allowed_projects, str):
        cleaned = allowed_projects.strip() or "*"
        if cleaned in ("*", "__none__"):
            return cleaned, None
        items = [p.strip() for p in cleaned.split(",") if p.strip()]
        if not items:
            return "*", None
        return ",".join(items), items[0]

    items = [str(p).strip() for p in allowed_projects if str(p).strip()]
    if not items:
        return "__none__", None
    if "*" in items:
        return "*", None
    return ",".join(items), items[0]


def seed_account(
    username: str,
    *,
    password: str = "Password!1234",
    role_preset: str = "developer",
    allowed_projects: Union[str, Sequence[str]] = "*",
    email: Optional[str] = None,
    managed_by: Optional[str] = "admin",
    status: str = "active",
    rotate_seed: bool = False,
    display_name: Optional[str] = None,
    allowed_tools: Optional[str] = None,
    primary_project_id: Optional[str] = None,
    llm_enabled: Optional[bool] = None,
    rpm_limit: Optional[int] = None,
    tpm_limit: Optional[int] = None,
    daily_token_limit: Optional[int] = None,
    allowed_models: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Seed an account with exact ODC role-preset capabilities, persona, and status."""
    auth_routes.ensure_auth_schema()
    ensure_gateway_schema()

    clean_user = username.strip()
    if not clean_user:
        raise ValueError("username must be non-empty")

    norm_status = (status or "active").strip().lower()
    if norm_status not in ("active", "suspended", "disabled"):
        raise ValueError(f"Unsupported status: {status!r}")

    preset_key = (role_preset or "developer").strip().lower()
    if preset_key == "client":
        canonical_preset = "client"
        base_role = "reader"
        capabilities = list(auth_routes.PERSONA_CAPABILITIES["client"])
        default_route = auth_routes.PERSONA_DEFAULT_ROUTES["client"]
        default_tools = "__none__"
        default_llm_enabled = False
    else:
        preset = get_preset(preset_key)
        canonical_preset = preset.role_preset
        base_role = preset.base_role
        capabilities = list(preset.capabilities)
        default_route = preset.default_route
        default_tools = preset.allowed_tools
        default_llm_enabled = bool(preset.llm_enabled)

    allowed_projects_str, inferred_primary = _normalize_allowed_projects(allowed_projects)
    eff_primary_project = (
        primary_project_id.strip()
        if isinstance(primary_project_id, str) and primary_project_id.strip()
        else inferred_primary
    )

    # Spec INV-03: project-scoped auditor drops audit:read_global in favor of project-scoped caps.
    if canonical_preset == "auditor" and allowed_projects_str != "*":
        capabilities = [
            "audit:read",
            "audit:read_project",
            "dlp:read_project",
            "usage:read_project",
            "iam:read",
        ]

    eff_allowed_tools = allowed_tools if allowed_tools is not None else default_tools
    eff_llm_enabled = (
        bool(llm_enabled) if llm_enabled is not None else default_llm_enabled
    )
    if canonical_preset in ("auditor", "client"):
        eff_llm_enabled = False

    now = int(time.time())
    existing = db.fetchone(
        "SELECT username, token FROM mcp_accounts WHERE username = ?",
        (clean_user,),
    )

    if norm_status == "disabled":
        token = f"__revoked__{secrets.token_hex(24)}"
        disabled_at: Optional[int] = now
        disabled_by: Optional[str] = managed_by
        disabled_reason: Optional[str] = "seeded_disabled"
    elif clean_user == "admin":
        if rotate_seed:
            token = f"pb_tok_{secrets.token_hex(12)}"
        elif existing and existing.get("token"):
            token = str(existing["token"])
        else:
            token = auth_routes._DEFAULT_SEED_TOKEN
        disabled_at = None
        disabled_by = None
        disabled_reason = None
    else:
        token = f"pb_tok_{secrets.token_hex(12)}"
        disabled_at = None
        disabled_by = None
        disabled_reason = None

    password_hash = auth_routes._hash_password(password) if password else None
    eff_display_name = display_name if display_name is not None else clean_user

    db.execute(
        """
        INSERT INTO mcp_accounts (
            username, token, role, allowed_tools, allowed_projects,
            email, display_name, password_hash, status,
            failed_login_count, locked_until,
            managed_by, role_preset, primary_project_id,
            disabled_at, disabled_by, disabled_reason,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (username) DO UPDATE SET
            token = EXCLUDED.token,
            role = EXCLUDED.role,
            allowed_tools = EXCLUDED.allowed_tools,
            allowed_projects = EXCLUDED.allowed_projects,
            email = EXCLUDED.email,
            display_name = EXCLUDED.display_name,
            password_hash = EXCLUDED.password_hash,
            status = EXCLUDED.status,
            failed_login_count = 0,
            locked_until = 0,
            managed_by = EXCLUDED.managed_by,
            role_preset = EXCLUDED.role_preset,
            primary_project_id = EXCLUDED.primary_project_id,
            disabled_at = EXCLUDED.disabled_at,
            disabled_by = EXCLUDED.disabled_by,
            disabled_reason = EXCLUDED.disabled_reason,
            updated_at = EXCLUDED.updated_at
        """,
        (
            clean_user,
            token,
            base_role,
            eff_allowed_tools,
            allowed_projects_str,
            email,
            eff_display_name,
            password_hash,
            norm_status,
            managed_by,
            canonical_preset,
            eff_primary_project,
            disabled_at,
            disabled_by,
            disabled_reason,
            now,
            now,
        ),
    )

    clamped_caps = auth_routes._clamp_persona_capabilities(
        list(capabilities),
        primary_persona=canonical_preset,
        effective_role=base_role,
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
            clean_user,
            canonical_preset,
            json.dumps([canonical_preset]),
            json.dumps(clamped_caps),
            default_route,
            now,
        ),
    )

    models_json = json.dumps(list(allowed_models)) if allowed_models is not None else None
    db.execute(
        """
        INSERT INTO user_llm_policies (
            username, llm_enabled, allowed_models_json,
            rpm_limit, tpm_limit, daily_token_limit,
            max_concurrent_requests, notes, updated_by, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
        ON CONFLICT (username) DO UPDATE SET
            llm_enabled = EXCLUDED.llm_enabled,
            allowed_models_json = EXCLUDED.allowed_models_json,
            rpm_limit = EXCLUDED.rpm_limit,
            tpm_limit = EXCLUDED.tpm_limit,
            daily_token_limit = EXCLUDED.daily_token_limit,
            updated_by = EXCLUDED.updated_by,
            updated_at = EXCLUDED.updated_at
        """,
        (
            clean_user,
            1 if eff_llm_enabled else 0,
            models_json,
            rpm_limit,
            tpm_limit,
            daily_token_limit,
            managed_by,
            now,
            now,
        ),
    )
    db.commit()

    return {
        "username": clean_user,
        "password": password,
        "token": token,
        "role": base_role,
        "role_preset": canonical_preset,
        "primary_persona": canonical_preset,
        "capabilities": clamped_caps,
        "default_route": default_route,
        "allowed_tools": eff_allowed_tools,
        "allowed_projects": allowed_projects_str,
        "primary_project_id": eff_primary_project,
        "email": email,
        "managed_by": managed_by,
        "status": norm_status,
        "llm_enabled": eff_llm_enabled,
    }


def login_session(
    client: TestClient,
    identifier: str,
    password: str = "Password!1234",
) -> str:
    """Authenticate via ``POST /auth/login`` and return the ``pb_sess_*`` session token.

    Clears the ``pb_session`` cookie from the shared ``TestClient`` cookie jar so
    subsequent Bearer-only ``/v1/*`` or multi-user calls on the same client are
    not polluted by a lingering session cookie.
    """
    resp = client.post(
        "/auth/login",
        json={"identifier": identifier, "password": password},
    )
    assert resp.status_code == 200, (
        f"Expected 200 from POST /auth/login for {identifier!r}, "
        f"got {resp.status_code}: {resp.text}"
    )
    body = resp.json()
    session_token = body.get("session_token")
    assert isinstance(session_token, str) and session_token.startswith("pb_sess_"), (
        f"Unexpected session_token in /auth/login response: {body!r}"
    )
    with contextlib.suppress(Exception):
        client.cookies.delete("pb_session")
    return session_token


def rotate_admin_token(client: TestClient, admin_session_token: str) -> str:
    """Rotate the default ``pb_tok_admin`` seed token so ODC admin endpoints accept admin."""
    resp = client.post(
        "/auth/accounts/admin/rotate-token",
        headers={"Authorization": f"Bearer {admin_session_token}"},
    )
    assert resp.status_code == 200, (
        f"Expected 200 from POST /auth/accounts/admin/rotate-token, "
        f"got {resp.status_code}: {resp.text}"
    )
    body = resp.json()
    new_token = body.get("token")
    assert (
        isinstance(new_token, str)
        and new_token.startswith("pb_tok_")
        and new_token != auth_routes._DEFAULT_SEED_TOKEN
    ), f"Unexpected rotated admin token: {body!r}"
    return new_token


@contextmanager
def make_ges_client(
    monkeypatch: Any,
    tmp_path: Union[Path, str],
    **env_kwargs: Any,
) -> Iterator[Tuple[TestClient, Dict[str, Any]]]:
    """Context manager yielding ``(TestClient(create_app()), env_info)`` with lifespan active."""
    env_info = make_ges_env(monkeypatch, tmp_path, **env_kwargs)
    temp_conn = env_info.get("_conn")
    app = create_app()
    try:
        with TestClient(app) as client:
            yield client, env_info
    finally:
        _reset_rate_limiters()
        _clear_upstream_registry_cache()
        tenant_manager.reset()
        active_conn = db.conn
        if active_conn is not None and not db.is_postgres:
            if temp_conn is None or active_conn is temp_conn:
                with contextlib.suppress(Exception):
                    active_conn.close()
                db.conn = None
        if temp_conn is not None and temp_conn is not active_conn:
            with contextlib.suppress(Exception):
                temp_conn.close()


def make_pkce_pair() -> Tuple[str, str]:
    """Return a valid RFC 7636 ``(code_verifier, code_challenge_s256)`` pair."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


__all__ = [
    "ODC_ROLE_PRESETS",
    "TEST_PB_SECRET_KEY",
    "login_session",
    "make_ges_client",
    "make_ges_env",
    "make_pkce_pair",
    "rotate_admin_token",
    "seed_account",
]
