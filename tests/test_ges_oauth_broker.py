"""Comprehensive GES OAuth 2.0 PKCE S256 & RFC 8628 Device Flow tests (GES-41).

Covers:
- INV-06: PKCE S256 ``GET /oauth/authorize``, ``POST /oauth/login``,
  ``POST /oauth/token``, strict nonce CSP & anti-framing headers, CSRF
  double-submit + context binding, RFC 8628 Device Flow
  (``POST /oauth/device/code``, ``GET /device``, ``POST /device/approve``,
  polling ``authorization_pending`` / ``slow_down`` / ``access_denied`` /
  ``expired_token`` / replay ``invalid_grant``), CodeVista ``TokenBundleSchema``
  & ``UserInfoSchema`` wire formats (including ``@odc.local`` email fallback and
  filtered ``models``), Header-only Bearer enforcement on ``/oauth/userinfo``,
  and ``POST /oauth/revoke``.
- INV-07: Refresh token rotation (``pbrt_`` + ``pb_gw_``), old gateway key
  invalidation, atomic family reuse detection (revoking entire family + newest
  key + ``security.refresh_token_reuse`` audit record), and concurrent refresh
  race protection.

Runs strictly against isolated temporary SQLite databases (never mutating PG).
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit

import pytest
from ges_helpers import (
    login_session,
    make_ges_client,
    make_pkce_pair,
    seed_account,
)
from ges_mock_upstream import MockLMStudioServer

from projectbrain.core.db import db
from projectbrain.gateway.config import get_gateway_settings
from projectbrain.gateway.oauth_service import OAuthError, rotate_refresh_token
from projectbrain.gateway.quota import utc_today

# Unambiguous RFC 8628 alphabet matching oauth_service.USER_CODE_ALPHABET
_USER_CODE_FORMAT_RE = re.compile(r"^[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}-[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}$")
_CSRF_INPUT_RE = re.compile(r'name="csrf_token"\s+value="([0-9a-f]{64})"')
_USER_CODE_INPUT_RE = re.compile(r'id="user_code"[^>]*value="([^"]*)"')
_SCRIPT_NONCE_RE = re.compile(r"<script\s+nonce=\"([0-9a-f]{32})\">")
_STYLE_NONCE_RE = re.compile(r"<style\s+nonce=\"([0-9a-f]{32})\">")
_CSP_SCRIPT_NONCE_RE = re.compile(r"script-src\s+'nonce-([0-9a-f]{32})'")
_CSP_STYLE_NONCE_RE = re.compile(r"style-src\s+'nonce-([0-9a-f]{32})'")
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

_DEFAULT_REDIRECT_URI = "http://127.0.0.1:43210/callback"
_DEFAULT_STATE = "state-value-12345678"
_DEFAULT_CLIENT_ID = "codevista"
_DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
_EXPECTED_GATEWAY_URL = "http://testserver/v1"
_DEFAULT_PROJECT_ID = "ges-alpha"
_DEFAULT_PASSWORD = "Password!1234"


# ---------------------------------------------------------------------------
# Local Test Helpers
# ---------------------------------------------------------------------------


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _extract_csrf_token(html_body: str) -> str:
    match = _CSRF_INPUT_RE.search(html_body)
    assert match is not None, f"Missing hidden csrf_token field in HTML:\n{html_body[:600]}"
    return match.group(1)


def _assert_strict_html_security_headers(
    resp: Any,
    *,
    expected_form_action: str,
) -> str:
    headers = resp.headers
    csp = headers.get("content-security-policy", "")
    assert "default-src 'none'" in csp, f"CSP missing default-src 'none': {csp!r}"
    assert "base-uri 'none'" in csp, f"CSP missing base-uri 'none': {csp!r}"
    assert "frame-ancestors 'none'" in csp, f"CSP missing frame-ancestors 'none': {csp!r}"
    assert f"form-action {expected_form_action}" in csp, (
        f"CSP missing form-action {expected_form_action!r}: {csp!r}"
    )

    script_nonce_m = _CSP_SCRIPT_NONCE_RE.search(csp)
    style_nonce_m = _CSP_STYLE_NONCE_RE.search(csp)
    assert script_nonce_m is not None, f"CSP missing script-src nonce: {csp!r}"
    assert style_nonce_m is not None, f"CSP missing style-src nonce: {csp!r}"
    nonce = script_nonce_m.group(1)
    assert style_nonce_m.group(1) == nonce, "CSP script/style nonces must match"

    script_tag_nonces = _SCRIPT_NONCE_RE.findall(resp.text)
    style_tag_nonces = _STYLE_NONCE_RE.findall(resp.text)
    assert script_tag_nonces and all(n == nonce for n in script_tag_nonces)
    assert style_tag_nonces and all(n == nonce for n in style_tag_nonces)

    assert headers.get("x-frame-options") == "DENY"
    assert headers.get("x-content-type-options") == "nosniff"
    assert headers.get("referrer-policy") == "no-referrer"
    assert headers.get("cache-control") == "no-store"
    assert headers.get("pragma") == "no-cache"
    return nonce


def _assert_strict_json_security_headers(resp: Any) -> None:
    headers = resp.headers
    assert headers.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'"
    assert headers.get("x-frame-options") == "DENY"
    assert headers.get("x-content-type-options") == "nosniff"
    assert headers.get("referrer-policy") == "no-referrer"
    assert headers.get("cache-control") == "no-store"
    assert headers.get("pragma") == "no-cache"


def _seed_project_and_models(
    *,
    project_id: str = _DEFAULT_PROJECT_ID,
    project_name: str = "GES Alpha Project",
    upstream_base_url: str = "http://127.0.0.1:1234/v1",
    allow_all_models: bool = False,
    allowed_models: Optional[Sequence[str]] = None,
    max_rpm_limit: Optional[int] = 30,
    max_tpm_limit: Optional[int] = 120000,
    max_daily_token_limit: Optional[int] = 2000000,
    max_key_ttl_days: int = 30,
) -> None:
    now = int(time.time())
    eff_allowed = (
        list(allowed_models)
        if allowed_models is not None
        else ["ges-coder-fast", "ges-coder-pro", "ges-architect"]
    )
    db.execute(
        """
        INSERT INTO master_projects (
            project_id, name, description, db_name, root_branch, root_schema,
            backend_type, db_descriptor, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, 'main', 'pb_root', 'sqlite', NULL, 'active', ?, ?)
        ON CONFLICT (project_id) DO UPDATE SET
            name = EXCLUDED.name,
            updated_at = EXCLUDED.updated_at
        """,
        (
            project_id,
            project_name,
            "Isolated test project",
            f"pb_proj_{project_id.replace('-', '_')}_test0001",
            now,
            now,
        ),
    )
    db.execute(
        """
        INSERT INTO gateway_upstreams (
            upstream_id, display_name, provider_type, base_url, api_key_enc,
            max_concurrent_requests, max_queue_size, queue_timeout_seconds,
            request_timeout_seconds, is_enabled, priority, health_status,
            created_at, updated_at
        ) VALUES ('macmini', 'Mac Mini Mock', 'lmstudio', ?, NULL, 2, 10, 30, 60, 1, 100, 'healthy', ?, ?)
        ON CONFLICT (upstream_id) DO UPDATE SET
            base_url = EXCLUDED.base_url,
            is_enabled = 1,
            updated_at = EXCLUDED.updated_at
        """,
        (upstream_base_url, now, now),
    )
    model_rows = [
        ("ges-coder-fast", "GES Coder Fast", "qwen3-coder-30b-a3b-mlx", "trainee", 1),
        ("ges-coder-pro", "GES Coder Pro", "qwen3-coder-30b-a3b-mlx", "developer", 1),
        ("ges-architect", "GES Architect", "qwen3-coder-30b-a3b-mlx", "tech_lead", 1),
        ("ges-disabled", "GES Disabled", "qwen3-coder-30b-a3b-mlx", "trainee", 0),
    ]
    for alias_id, disp, upstream_model, min_tier, enabled in model_rows:
        db.execute(
            """
            INSERT INTO gateway_models (
                alias_id, display_name, family, upstream_id, upstream_model_name,
                model_type, context_length, max_input_tokens, supports_tools,
                supports_vision, min_role_tier, is_enabled, created_at, updated_at
            ) VALUES (?, ?, 'qwen3', 'macmini', ?, 'chat', 32768, 24576, 1, 0, ?, ?, ?, ?)
            ON CONFLICT (alias_id) DO UPDATE SET
                upstream_model_name = EXCLUDED.upstream_model_name,
                min_role_tier = EXCLUDED.min_role_tier,
                is_enabled = EXCLUDED.is_enabled,
                updated_at = EXCLUDED.updated_at
            """,
            (alias_id, disp, upstream_model, min_tier, enabled, now, now),
        )
    db.execute(
        """
        INSERT INTO project_policies (
            project_id, display_name, allow_all_models, allowed_models_json,
            max_rpm_limit, max_tpm_limit, max_daily_token_limit,
            project_daily_token_limit, max_concurrent_requests, max_key_ttl_days,
            block_secrets, block_db_passwords, block_jwt_tokens,
            custom_dlp_patterns_json, updated_by, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 2, ?, 1, 0, 0, '[]', 'admin', ?, ?)
        ON CONFLICT (project_id) DO UPDATE SET
            allow_all_models = EXCLUDED.allow_all_models,
            allowed_models_json = EXCLUDED.allowed_models_json,
            max_rpm_limit = EXCLUDED.max_rpm_limit,
            max_tpm_limit = EXCLUDED.max_tpm_limit,
            max_daily_token_limit = EXCLUDED.max_daily_token_limit,
            max_key_ttl_days = EXCLUDED.max_key_ttl_days,
            updated_at = EXCLUDED.updated_at
        """,
        (
            project_id,
            project_name,
            1 if allow_all_models else 0,
            json.dumps(eff_allowed),
            max_rpm_limit,
            max_tpm_limit,
            max_daily_token_limit,
            max_key_ttl_days,
            now,
            now,
        ),
    )
    db.commit()


def _authorize_params(
    *,
    client_id: str = _DEFAULT_CLIENT_ID,
    response_type: str = "code",
    redirect_uri: str = _DEFAULT_REDIRECT_URI,
    code_challenge: str,
    code_challenge_method: str = "S256",
    state: str = _DEFAULT_STATE,
    device_id: Optional[str] = "ws-dev-01",
    client_type: Optional[str] = "cli",
) -> Dict[str, str]:
    params: Dict[str, str] = {
        "client_id": client_id,
        "response_type": response_type,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "state": state,
    }
    if device_id is not None:
        params["device_id"] = device_id
    if client_type is not None:
        params["client_type"] = client_type
    return params


def _authorize_and_get_csrf(
    client: Any,
    **param_overrides: Any,
) -> Tuple[Any, str, str, Dict[str, str]]:
    verifier, challenge = make_pkce_pair()
    params = _authorize_params(code_challenge=challenge, **param_overrides)
    resp = client.get("/oauth/authorize", params=params)
    assert resp.status_code == 200, f"GET /oauth/authorize failed: {resp.status_code} {resp.text}"
    csrf = _extract_csrf_token(resp.text)
    return resp, csrf, verifier, params


def _run_pkce_login(
    client: Any,
    identifier: str,
    password: str = _DEFAULT_PASSWORD,
    **param_overrides: Any,
) -> Tuple[str, str, Dict[str, str], Any]:
    _, csrf, verifier, params = _authorize_and_get_csrf(client, **param_overrides)
    form = {
        **params,
        "csrf_token": csrf,
        "identifier": identifier,
        "password": password,
    }
    resp = client.post("/oauth/login", data=form, follow_redirects=False)
    assert resp.status_code == 302, f"POST /oauth/login failed: {resp.status_code} {resp.text}"
    location = resp.headers.get("location", "")
    parsed = urlsplit(location)
    qs = parse_qs(parsed.query)
    code = qs["code"][0]
    assert qs["state"][0] == params["state"]
    assert code.startswith("pbac_")
    return code, verifier, params, resp


def _run_pkce_full_flow(
    client: Any,
    identifier: str,
    password: str = _DEFAULT_PASSWORD,
    *,
    as_json: bool = False,
    **param_overrides: Any,
) -> Dict[str, Any]:
    code, verifier, params, _ = _run_pkce_login(
        client, identifier, password, **param_overrides
    )
    payload = {
        "grant_type": "authorization_code",
        "client_id": _DEFAULT_CLIENT_ID,
        "code": code,
        "redirect_uri": params["redirect_uri"],
        "code_verifier": verifier,
    }
    if as_json:
        resp = client.post("/oauth/token", json=payload)
    else:
        resp = client.post("/oauth/token", data=payload)
    assert resp.status_code == 200, f"POST /oauth/token failed: {resp.status_code} {resp.text}"
    _assert_strict_json_security_headers(resp)
    return resp.json()


def _assert_token_bundle_schema(
    bundle: Dict[str, Any],
    *,
    expected_user_id: str,
    expected_email: str,
    expected_role: str,
    expected_project_id: Optional[str],
    expected_models: Sequence[str],
    expected_gateway_url: str = _EXPECTED_GATEWAY_URL,
    expected_expires_in: int = 28800,
) -> None:
    expected_keys = {
        "access_token",
        "token_type",
        "expires_in",
        "refresh_token",
        "gateway_url",
        "user",
        "models",
    }
    assert set(bundle.keys()) == expected_keys
    assert bundle["access_token"].startswith("pb_gw_")
    assert bundle["refresh_token"].startswith("pbrt_")
    assert bundle["token_type"] == "Bearer"
    assert bundle["expires_in"] == expected_expires_in
    assert bundle["gateway_url"] == expected_gateway_url
    assert bundle["models"] == list(expected_models)

    user = bundle["user"]
    assert user["id"] == expected_user_id
    assert user["email"] == expected_email
    assert isinstance(user["name"], str) and user["name"]
    assert user["role"] == expected_role
    assert user["team"] == expected_project_id
    if expected_project_id is None:
        assert user["project"] is None
    else:
        assert user["project"]["id"] == expected_project_id
        assert user["project"]["code"] == expected_project_id
        assert isinstance(user["project"]["name"], str) and user["project"]["name"]


def _assert_user_info_schema(
    info: Dict[str, Any],
    *,
    expected_user_id: str,
    expected_email: str,
    expected_role: str,
    expected_project_id: Optional[str],
    expected_models: Sequence[str],
    expected_rpm: Optional[int],
    expected_tpm: Optional[int],
    expected_daily_limit: Optional[int],
    expected_tokens_used_today: int,
    expected_gateway_url: str = _EXPECTED_GATEWAY_URL,
) -> None:
    expected_keys = {
        "user",
        "gateway_url",
        "models",
        "expires_at",
        "max_budget_usd",
        "spend_usd",
        "rpm_limit",
        "tpm_limit",
        "daily_token_limit",
        "tokens_used_today",
        "quota_reset_at",
    }
    assert set(info.keys()) == expected_keys
    assert info["gateway_url"] == expected_gateway_url
    assert info["models"] == list(expected_models)
    assert isinstance(info["expires_at"], str) and _ISO_UTC_RE.fullmatch(info["expires_at"])
    assert info["max_budget_usd"] is None
    assert info["spend_usd"] == 0.0
    assert info["rpm_limit"] == expected_rpm
    assert info["tpm_limit"] == expected_tpm
    assert info["daily_token_limit"] == expected_daily_limit
    assert info["tokens_used_today"] == expected_tokens_used_today
    assert isinstance(info["quota_reset_at"], str) and _ISO_UTC_RE.fullmatch(info["quota_reset_at"])

    user = info["user"]
    assert user["id"] == expected_user_id
    assert user["email"] == expected_email
    assert user["role"] == expected_role
    assert user["team"] == expected_project_id


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# 1. INV-06 PKCE: GET /oauth/authorize
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("redirect_uri", "expected_origin"),
    [
        ("http://127.0.0.1:43210/callback", "http://127.0.0.1:43210"),
        ("http://localhost:43211/callback", "http://localhost:43211"),
        ("http://[::1]:43212/callback", "http://[::1]:43212"),
    ],
)
def test_inv06_authorize_accepts_loopback_uris_and_emits_strict_nonce_csp(
    monkeypatch: Any,
    tmp_path: Any,
    redirect_uri: str,
    expected_origin: str,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        resp, csrf, _, _ = _authorize_and_get_csrf(client, redirect_uri=redirect_uri)
        assert len(csrf) == 64
        _assert_strict_html_security_headers(
            resp, expected_form_action=f"'self' {expected_origin}"
        )

        set_cookie = resp.headers.get("set-cookie", "")
        assert "pb_oauth_nonce=" in set_cookie
        assert "Path=/oauth" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=Lax" in set_cookie
        assert "Max-Age=900" in set_cookie
        assert "Secure" not in set_cookie

        # Only SHA-256 hashes stored in oauth_csrf_tokens
        nonce_val = client.cookies.get("pb_oauth_nonce")
        assert nonce_val
        row = db.fetchone(
            "SELECT token_hash, nonce_hash, flow, context_hash, used_at FROM oauth_csrf_tokens"
        )
        assert row is not None
        assert row["token_hash"] == _sha256_hex(csrf)
        assert row["nonce_hash"] == _sha256_hex(nonce_val)
        assert row["flow"] == "oauth_login"
        assert row["context_hash"] is not None
        assert row["used_at"] is None


def test_inv06_authorize_sets_secure_cookie_on_https_public_base(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PUBLIC_BASE_URL": "https://gw.odc.local"},
    ) as (client, _):
        resp, _, _, _ = _authorize_and_get_csrf(client)
        set_cookie = resp.headers.get("set-cookie", "")
        assert "pb_oauth_nonce=" in set_cookie
        assert "Secure" in set_cookie


def test_inv06_authorize_renders_bilingual_vi_ui(monkeypatch: Any, tmp_path: Any) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _, challenge = make_pkce_pair()
        params = _authorize_params(code_challenge=challenge)
        params["lang"] = "vi"
        resp = client.get("/oauth/authorize", params=params)
        assert resp.status_code == 200
        assert '<html lang="vi">' in resp.text
        assert "Đăng nhập" in resp.text
        _assert_strict_html_security_headers(
            resp, expected_form_action="'self' http://127.0.0.1:43210"
        )


@pytest.mark.parametrize(
    "override",
    [
        {"redirect_uri": "https://evil.example/callback"},
        {"redirect_uri": "http://192.168.1.50:43210/callback"},
        {"redirect_uri": "https://127.0.0.1:43210/callback"},
        {"redirect_uri": "http://user@127.0.0.1:43210/callback"},
        {"redirect_uri": "http://127.0.0.1:43210/callback?x=1"},
        {"redirect_uri": "http://127.0.0.1:43210/callback#frag"},
        {"redirect_uri": "http://127.0.0.1:43210/other"},
        {"redirect_uri": "http://127.0.0.1:0/callback"},
        {"redirect_uri": "http://127.0.0.1:70000/callback"},
        {"code_challenge_method": "plain"},
        {"code_challenge_method": ""},
        {"client_id": "not-codevista"},
        {"client_id": ""},
        {"response_type": "token"},
        {"code_challenge": "too-short"},
        {"code_challenge": "invalid$char" * 5},
        {"state": "short"},
        {"state": "valid-state\x00evil"},
        {"device_id": "d" * 129},
        {"client_type": "c" * 65},
    ],
)
def test_inv06_authorize_rejects_invalid_params(
    monkeypatch: Any,
    tmp_path: Any,
    override: Dict[str, str],
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _, challenge = make_pkce_pair()
        params = _authorize_params(code_challenge=challenge)
        params.update(override)
        resp = client.get("/oauth/authorize", params=params)
        assert resp.status_code == 400, f"Expected 400 for {override!r}, got {resp.status_code}"
        assert "invalid_request" in resp.text
        _assert_strict_html_security_headers(resp, expected_form_action="'self'")
        assert db.fetchone("SELECT token_hash FROM oauth_csrf_tokens") is None


# ---------------------------------------------------------------------------
# 2. INV-06 PKCE: POST /oauth/login
# ---------------------------------------------------------------------------


def test_inv06_login_enforces_csrf_cookie_token_and_context_binding(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("dev.csrf", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])

        _, csrf, _, params = _authorize_and_get_csrf(client)
        saved_nonce = client.cookies.get("pb_oauth_nonce")
        assert saved_nonce

        # Missing CSRF token
        r_no_tok = client.post(
            "/oauth/login",
            data={**params, "identifier": "dev.csrf", "password": _DEFAULT_PASSWORD},
            follow_redirects=False,
        )
        assert r_no_tok.status_code == 403
        assert "invalid_csrf" in r_no_tok.text
        _assert_strict_html_security_headers(r_no_tok, expected_form_action="'self'")

        # Mismatched CSRF token
        r_bad_tok = client.post(
            "/oauth/login",
            data={
                **params,
                "csrf_token": "a" * 64,
                "identifier": "dev.csrf",
                "password": _DEFAULT_PASSWORD,
            },
            follow_redirects=False,
        )
        assert r_bad_tok.status_code == 403
        assert "invalid_csrf" in r_bad_tok.text

        # Missing nonce cookie
        client.cookies.clear()
        r_no_cookie = client.post(
            "/oauth/login",
            data={
                **params,
                "csrf_token": csrf,
                "identifier": "dev.csrf",
                "password": _DEFAULT_PASSWORD,
            },
            follow_redirects=False,
        )
        assert r_no_cookie.status_code == 403
        assert "invalid_csrf" in r_no_cookie.text

        # Mutated state (context_hash mismatch)
        client.cookies.set("pb_oauth_nonce", saved_nonce, path="/oauth")
        tampered_state = {**params, "state": "tampered-state-999999"}
        r_bad_state = client.post(
            "/oauth/login",
            data={
                **tampered_state,
                "csrf_token": csrf,
                "identifier": "dev.csrf",
                "password": _DEFAULT_PASSWORD,
            },
            follow_redirects=False,
        )
        assert r_bad_state.status_code == 403
        assert "invalid_csrf" in r_bad_state.text

        # Mutated redirect_uri (context_hash mismatch)
        tampered_uri = {**params, "redirect_uri": "http://127.0.0.1:49999/callback"}
        r_bad_uri = client.post(
            "/oauth/login",
            data={
                **tampered_uri,
                "csrf_token": csrf,
                "identifier": "dev.csrf",
                "password": _DEFAULT_PASSWORD,
            },
            follow_redirects=False,
        )
        assert r_bad_uri.status_code == 403
        assert "invalid_csrf" in r_bad_uri.text

        # Valid login consumes the CSRF token
        r_ok = client.post(
            "/oauth/login",
            data={
                **params,
                "csrf_token": csrf,
                "identifier": "dev.csrf",
                "password": _DEFAULT_PASSWORD,
            },
            follow_redirects=False,
        )
        assert r_ok.status_code == 302

        # Replay of consumed CSRF token + nonce must fail with 403
        client.cookies.set("pb_oauth_nonce", saved_nonce, path="/oauth")
        r_replay = client.post(
            "/oauth/login",
            data={
                **params,
                "csrf_token": csrf,
                "identifier": "dev.csrf",
                "password": _DEFAULT_PASSWORD,
            },
            follow_redirects=False,
        )
        assert r_replay.status_code == 403
        assert "invalid_csrf" in r_replay.text


def test_inv06_login_blocks_wrong_password_unknown_disabled_suspended_with_401(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("dev.active", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])
        seed_account(
            "dev.disabled",
            role_preset="developer",
            allowed_projects=[_DEFAULT_PROJECT_ID],
            status="disabled",
        )
        seed_account(
            "dev.suspended",
            role_preset="developer",
            allowed_projects=[_DEFAULT_PROJECT_ID],
            status="suspended",
        )

        cases = [
            ("dev.active", "WrongPassword!999"),
            ("no.such.user", _DEFAULT_PASSWORD),
            ("dev.disabled", _DEFAULT_PASSWORD),
            ("dev.suspended", _DEFAULT_PASSWORD),
        ]
        generic_msg = "Invalid username/email, password, or account disabled."
        for identifier, pwd in cases:
            _, csrf, _, params = _authorize_and_get_csrf(client)
            resp = client.post(
                "/oauth/login",
                data={**params, "csrf_token": csrf, "identifier": identifier, "password": pwd},
                follow_redirects=False,
            )
            assert resp.status_code == 401, f"Expected 401 for {identifier!r}, got {resp.status_code}"
            assert generic_msg in resp.text
            # Re-rendered form provides a fresh CSRF token and strict CSP
            new_csrf = _extract_csrf_token(resp.text)
            assert new_csrf != csrf
            _assert_strict_html_security_headers(
                resp, expected_form_action="'self' http://127.0.0.1:43210"
            )

        assert db.fetchone("SELECT code_hash FROM oauth_codes") is None


def test_inv06_login_blocks_auditor_client_and_llm_disabled_with_403(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("sec.auditor", role_preset="auditor", allowed_projects="*")
        seed_account("ext.client", role_preset="client", allowed_projects=[_DEFAULT_PROJECT_ID])
        seed_account(
            "dev.nollm",
            role_preset="developer",
            allowed_projects=[_DEFAULT_PROJECT_ID],
            llm_enabled=False,
        )

        for username in ("sec.auditor", "ext.client", "dev.nollm"):
            _, csrf, _, params = _authorize_and_get_csrf(client)
            resp = client.post(
                "/oauth/login",
                data={
                    **params,
                    "csrf_token": csrf,
                    "identifier": username,
                    "password": _DEFAULT_PASSWORD,
                },
                follow_redirects=False,
            )
            assert resp.status_code == 403, f"Expected 403 for {username!r}, got {resp.status_code}"
            assert "not permitted to sign in to the LLM gateway" in resp.text
            new_csrf = _extract_csrf_token(resp.text)
            assert new_csrf != csrf
            _assert_strict_html_security_headers(
                resp, expected_form_action="'self' http://127.0.0.1:43210"
            )

        assert db.fetchone("SELECT code_hash FROM oauth_codes") is None


def test_inv06_login_success_redirects_with_pbac_code_state_and_hashes_only(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account(
            "dev.alice",
            role_preset="developer",
            email="Alice@ODC.Example",
            allowed_projects=[_DEFAULT_PROJECT_ID],
        )

        # Login via username
        code1, _, params1, r1 = _run_pkce_login(client, "dev.alice", _DEFAULT_PASSWORD)
        assert r1.headers.get("referrer-policy") == "no-referrer"
        assert r1.headers.get("cache-control") == "no-store"
        assert r1.headers.get("x-frame-options") == "DENY"
        assert "Max-Age=0" in r1.headers.get("set-cookie", "")
        assert r1.headers.get("location", "").startswith(f"{params1['redirect_uri']}?code={code1}&state=")

        # Login via case-insensitive email
        code2, _, _, r2 = _run_pkce_login(client, "alice@odc.example", _DEFAULT_PASSWORD)
        assert r2.status_code == 302
        assert code2 != code1

        # Verify oauth_codes stores only SHA-256 hashes (never raw pbac_ codes)
        rows = db.fetchall("SELECT code_hash, username, code_challenge_method, consumed_at FROM oauth_codes")
        assert len(rows) == 2
        hashes = {r["code_hash"] for r in rows}
        assert hashes == {_sha256_hex(code1), _sha256_hex(code2)}
        assert all(not h.startswith("pbac_") for h in hashes)
        assert all(r["username"] == "dev.alice" and r["code_challenge_method"] == "S256" for r in rows)
        assert all(r["consumed_at"] is None for r in rows)


def test_inv06_login_rate_limits_and_account_lockout(monkeypatch: Any, tmp_path: Any) -> None:
    # Part A: per-user rate limit
    with make_ges_client(
        monkeypatch,
        tmp_path / "user_rl",
        extra_env={"PB_OAUTH_RATE_LIMIT_USER_MAX": "2", "PB_OAUTH_RATE_LIMIT_IP_MAX": "20"},
    ) as (client, _):
        seed_account("dev.rl", role_preset="developer")
        for _ in range(2):
            _, csrf, _, params = _authorize_and_get_csrf(client)
            r = client.post(
                "/oauth/login",
                data={**params, "csrf_token": csrf, "identifier": "dev.rl", "password": "wrong"},
                follow_redirects=False,
            )
            assert r.status_code == 401
        _, csrf, _, params = _authorize_and_get_csrf(client)
        r_limited = client.post(
            "/oauth/login",
            data={**params, "csrf_token": csrf, "identifier": "dev.rl", "password": _DEFAULT_PASSWORD},
            follow_redirects=False,
        )
        assert r_limited.status_code == 429
        assert int(r_limited.headers.get("retry-after", "0")) >= 1

    # Part B: per-IP rate limit
    with make_ges_client(
        monkeypatch,
        tmp_path / "ip_rl",
        extra_env={"PB_OAUTH_RATE_LIMIT_IP_MAX": "2", "PB_OAUTH_RATE_LIMIT_USER_MAX": "20"},
    ) as (client, _):
        seed_account("dev.ip1", role_preset="developer")
        seed_account("dev.ip2", role_preset="developer")
        seed_account("dev.ip3", role_preset="developer")
        for u in ("dev.ip1", "dev.ip2"):
            _, csrf, _, params = _authorize_and_get_csrf(client)
            r = client.post(
                "/oauth/login",
                data={**params, "csrf_token": csrf, "identifier": u, "password": "wrong"},
                follow_redirects=False,
            )
            assert r.status_code == 401
        _, csrf, _, params = _authorize_and_get_csrf(client)
        r_ip = client.post(
            "/oauth/login",
            data={**params, "csrf_token": csrf, "identifier": "dev.ip3", "password": _DEFAULT_PASSWORD},
            follow_redirects=False,
        )
        assert r_ip.status_code == 429
        assert int(r_ip.headers.get("retry-after", "0")) >= 1

    # Part C: account lockout after 5 consecutive bad passwords
    with make_ges_client(
        monkeypatch,
        tmp_path / "lockout",
        extra_env={"PB_OAUTH_RATE_LIMIT_IP_MAX": "50", "PB_OAUTH_RATE_LIMIT_USER_MAX": "50"},
    ) as (client, _):
        seed_account("dev.lock", role_preset="developer")
        for _ in range(5):
            _, csrf, _, params = _authorize_and_get_csrf(client)
            r = client.post(
                "/oauth/login",
                data={**params, "csrf_token": csrf, "identifier": "dev.lock", "password": "bad"},
                follow_redirects=False,
            )
            assert r.status_code == 401
        _, csrf, _, params = _authorize_and_get_csrf(client)
        r_locked = client.post(
            "/oauth/login",
            data={
                **params,
                "csrf_token": csrf,
                "identifier": "dev.lock",
                "password": _DEFAULT_PASSWORD,
            },
            follow_redirects=False,
        )
        assert r_locked.status_code == 429
        assert "account_locked" in r_locked.text
        assert int(r_locked.headers.get("retry-after", "0")) >= 1


# ---------------------------------------------------------------------------
# 3. INV-06 PKCE: POST /oauth/token
# ---------------------------------------------------------------------------


def test_inv06_token_exchange_returns_codevista_bundle_with_email_fallback_and_filtered_models(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        # Account with NULL email -> must synthesize dev.noemail@odc.local
        seed_account(
            "dev.noemail",
            role_preset="developer",
            email=None,
            allowed_projects=[_DEFAULT_PROJECT_ID],
            display_name="Dev NoEmail",
        )
        bundle = _run_pkce_full_flow(client, "dev.noemail", as_json=False)
        _assert_token_bundle_schema(
            bundle,
            expected_user_id="dev.noemail",
            expected_email="dev.noemail@odc.local",
            expected_role="developer",
            expected_project_id=_DEFAULT_PROJECT_ID,
            expected_models=["ges-coder-fast", "ges-coder-pro"],
        )
        assert bundle["user"]["name"] == "Dev NoEmail"

        # DB stores SHA-256 hashes only for gateway_keys & oauth_refresh_tokens
        gw_row = db.fetchone(
            "SELECT token_hash, key_prefix, username, project_id, family_id FROM gateway_keys"
        )
        rt_row = db.fetchone(
            "SELECT token_hash, username, project_id, family_id, parent_id FROM oauth_refresh_tokens"
        )
        assert gw_row is not None and rt_row is not None
        assert gw_row["token_hash"] == _sha256_hex(bundle["access_token"])
        assert rt_row["token_hash"] == _sha256_hex(bundle["refresh_token"])
        assert gw_row["key_prefix"] == bundle["access_token"][:12]
        assert gw_row["family_id"] == rt_row["family_id"]
        assert rt_row["parent_id"] is None

        # Explicit email is preserved and JSON token exchange also works
        seed_account(
            "dev.explicit",
            role_preset="developer",
            email="explicit@company.vn",
            allowed_projects=[_DEFAULT_PROJECT_ID],
        )
        bundle2 = _run_pkce_full_flow(client, "dev.explicit", as_json=True)
        _assert_token_bundle_schema(
            bundle2,
            expected_user_id="dev.explicit",
            expected_email="explicit@company.vn",
            expected_role="developer",
            expected_project_id=_DEFAULT_PROJECT_ID,
            expected_models=["ges-coder-fast", "ges-coder-pro"],
        )


def test_inv06_token_exchange_respects_custom_email_domain_model_filter_and_ttl_cap(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={
            "PB_OAUTH_FALLBACK_EMAIL_DOMAIN": "corp.internal",
            "PB_OAUTH_ACCESS_TOKEN_TTL_SECONDS": "172800",  # 2 days
        },
    ) as (client, _):
        _seed_project_and_models(
            allowed_models=["ges-coder-fast", "ges-coder-pro", "ges-architect"],
            max_key_ttl_days=1,  # caps non-admin access key TTL to 86400s
        )
        seed_account(
            "lead.bob",
            role_preset="tech_lead",
            email=None,
            allowed_projects=[_DEFAULT_PROJECT_ID],
            allowed_models=["ges-coder-fast", "ges-architect", "ges-disabled"],
        )
        bundle = _run_pkce_full_flow(client, "lead.bob")
        _assert_token_bundle_schema(
            bundle,
            expected_user_id="lead.bob",
            expected_email="lead.bob@corp.internal",
            expected_role="tech_lead",
            expected_project_id=_DEFAULT_PROJECT_ID,
            expected_models=["ges-architect", "ges-coder-fast"],
            expected_expires_in=86400,
        )


def test_inv06_token_exchange_rejects_wrong_verifier_redirect_mismatch_and_replay(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("dev.pkce", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])

        # 1. Wrong code_verifier -> invalid_grant AND burns single-use code
        code1, real_verifier1, params1, _ = _run_pkce_login(client, "dev.pkce")
        wrong_verifier, _ = make_pkce_pair()
        r_bad_v = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code1,
                "redirect_uri": params1["redirect_uri"],
                "code_verifier": wrong_verifier,
            },
        )
        assert r_bad_v.status_code == 400
        assert r_bad_v.json()["error"] == "invalid_grant"
        _assert_strict_json_security_headers(r_bad_v)

        r_retry_good = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code1,
                "redirect_uri": params1["redirect_uri"],
                "code_verifier": real_verifier1,
            },
        )
        assert r_retry_good.status_code == 400
        assert r_retry_good.json()["error"] == "invalid_grant"

        # 2. Mismatched redirect_uri -> invalid_grant AND burns code
        code2, real_verifier2, params2, _ = _run_pkce_login(client, "dev.pkce")
        r_bad_uri = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code2,
                "redirect_uri": "http://127.0.0.1:43299/callback",
                "code_verifier": real_verifier2,
            },
        )
        assert r_bad_uri.status_code == 400
        assert r_bad_uri.json()["error"] == "invalid_grant"

        r_retry_uri = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code2,
                "redirect_uri": params2["redirect_uri"],
                "code_verifier": real_verifier2,
            },
        )
        assert r_retry_uri.status_code == 400
        assert r_retry_uri.json()["error"] == "invalid_grant"

        # 3. Single-use code replay after valid exchange -> invalid_grant
        code3, real_verifier3, params3, _ = _run_pkce_login(client, "dev.pkce")
        r_ok = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code3,
                "redirect_uri": params3["redirect_uri"],
                "code_verifier": real_verifier3,
            },
        )
        assert r_ok.status_code == 200
        r_replay = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code3,
                "redirect_uri": params3["redirect_uri"],
                "code_verifier": real_verifier3,
            },
        )
        assert r_replay.status_code == 400
        assert r_replay.json()["error"] == "invalid_grant"

        # 4. Expired authorization code -> invalid_grant
        code4, real_verifier4, params4, _ = _run_pkce_login(client, "dev.pkce")
        db.execute(
            "UPDATE oauth_codes SET expires_at = ? WHERE code_hash = ?",
            (int(time.time()) - 5, _sha256_hex(code4)),
        )
        db.commit()
        r_exp = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code4,
                "redirect_uri": params4["redirect_uri"],
                "code_verifier": real_verifier4,
            },
        )
        assert r_exp.status_code == 400
        assert r_exp.json()["error"] == "invalid_grant"

        # 5. Invalid client_id & unsupported grant_type
        r_client = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": "rogue-client",
                "code": code3,
                "redirect_uri": params3["redirect_uri"],
                "code_verifier": real_verifier3,
            },
        )
        assert r_client.status_code == 400
        assert r_client.json()["error"] == "invalid_client"

        r_grant = client.post(
            "/oauth/token",
            data={"grant_type": "password", "client_id": _DEFAULT_CLIENT_ID},
        )
        assert r_grant.status_code == 400
        assert r_grant.json()["error"] == "unsupported_grant_type"

        # 6. Account disabled after code issuance -> invalid_grant
        code5, real_verifier5, params5, _ = _run_pkce_login(client, "dev.pkce")
        db.execute("UPDATE mcp_accounts SET status = 'disabled' WHERE username = 'dev.pkce'")
        db.commit()
        r_dis = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code5,
                "redirect_uri": params5["redirect_uri"],
                "code_verifier": real_verifier5,
            },
        )
        assert r_dis.status_code == 400
        assert r_dis.json()["error"] == "invalid_grant"

        # 7. Account changed to auditor after code issuance -> 403 access_denied
        seed_account("dev.demote", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])
        code6, real_verifier6, params6, _ = _run_pkce_login(client, "dev.demote")
        db.execute("UPDATE mcp_accounts SET role_preset = 'auditor' WHERE username = 'dev.demote'")
        db.commit()
        r_aud = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": _DEFAULT_CLIENT_ID,
                "code": code6,
                "redirect_uri": params6["redirect_uri"],
                "code_verifier": real_verifier6,
            },
        )
        assert r_aud.status_code == 403
        assert r_aud.json()["error"] == "access_denied"


# ---------------------------------------------------------------------------
# 4. INV-06 RFC 8628 Device Flow
# ---------------------------------------------------------------------------


def test_inv06_device_flow_full_lifecycle_pending_slow_down_approve_and_replay(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account(
            "dev.cli",
            role_preset="developer",
            email=None,
            allowed_projects=[_DEFAULT_PROJECT_ID],
        )
        seed_account("sec.auditor", role_preset="auditor", allowed_projects="*")
        seed_account("ext.client", role_preset="client", allowed_projects=[_DEFAULT_PROJECT_ID])

        # Issue device code
        r_dc = client.post(
            "/oauth/device/code",
            json={"client_id": _DEFAULT_CLIENT_ID, "device_id": "cli-box", "client_type": "cli"},
        )
        assert r_dc.status_code == 200
        _assert_strict_json_security_headers(r_dc)
        dc = r_dc.json()
        assert dc["device_code"].startswith("pbdc_")
        assert _USER_CODE_FORMAT_RE.fullmatch(dc["user_code"]), dc["user_code"]
        assert dc["verification_uri"] == "http://testserver/device"
        assert dc["verification_uri_complete"] == f"http://testserver/device?user_code={dc['user_code']}"
        assert dc["expires_in"] == 600
        assert dc["interval"] == 5

        dc_hash = _sha256_hex(dc["device_code"])
        stored = db.fetchone(
            "SELECT device_code_hash, user_code, status, interval_seconds, slow_down_count "
            "FROM oauth_device_codes WHERE device_code_hash = ?",
            (dc_hash,),
        )
        assert stored is not None
        assert stored["user_code"] == dc["user_code"]
        assert stored["status"] == "pending"

        # 1st poll -> authorization_pending
        poll_payload = {
            "grant_type": _DEVICE_GRANT_TYPE,
            "client_id": _DEFAULT_CLIENT_ID,
            "device_code": dc["device_code"],
        }
        r_p1 = client.post("/oauth/token", data=poll_payload)
        assert r_p1.status_code == 400
        assert r_p1.json()["error"] == "authorization_pending"
        _assert_strict_json_security_headers(r_p1)

        # Immediate 2nd & 3rd poll -> slow_down (interval grows +5s each time)
        r_p2 = client.post("/oauth/token", data=poll_payload)
        assert r_p2.status_code == 400
        assert r_p2.json()["error"] == "slow_down"
        row_sd1 = db.fetchone(
            "SELECT slow_down_count, interval_seconds FROM oauth_device_codes WHERE device_code_hash = ?",
            (dc_hash,),
        )
        assert row_sd1["slow_down_count"] == 1
        assert row_sd1["interval_seconds"] == 10

        r_p3 = client.post("/oauth/token", data=poll_payload)
        assert r_p3.status_code == 400
        assert r_p3.json()["error"] == "slow_down"
        row_sd2 = db.fetchone(
            "SELECT slow_down_count, interval_seconds FROM oauth_device_codes WHERE device_code_hash = ?",
            (dc_hash,),
        )
        assert row_sd2["slow_down_count"] == 2
        assert row_sd2["interval_seconds"] == 15

        # After waiting past interval -> authorization_pending again
        db.execute(
            "UPDATE oauth_device_codes SET last_polled_at = ? WHERE device_code_hash = ?",
            (int(time.time()) - 20, dc_hash),
        )
        db.commit()
        r_p4 = client.post("/oauth/token", data=poll_payload)
        assert r_p4.status_code == 400
        assert r_p4.json()["error"] == "authorization_pending"

        # GET /device with lowercase/dashless user_code prefill + strict nonce CSP
        compact_lower = dc["user_code"].replace("-", "").lower()
        r_page = client.get("/device", params={"user_code": compact_lower})
        assert r_page.status_code == 200
        _assert_strict_html_security_headers(r_page, expected_form_action="'self'")
        assert "pb_device_nonce=" in r_page.headers.get("set-cookie", "")
        assert "Path=/device" in r_page.headers.get("set-cookie", "")
        assert "HttpOnly" in r_page.headers.get("set-cookie", "")
        prefill_match = _USER_CODE_INPUT_RE.search(r_page.text)
        assert prefill_match and prefill_match.group(1) == dc["user_code"]
        csrf = _extract_csrf_token(r_page.text)

        # Auditor & client are blocked from approving (403); device code stays pending
        for blocked_user in ("sec.auditor", "ext.client"):
            r_blk = client.post(
                "/device/approve",
                data={
                    "csrf_token": csrf,
                    "user_code": dc["user_code"],
                    "identifier": blocked_user,
                    "password": _DEFAULT_PASSWORD,
                    "action": "approve",
                },
            )
            assert r_blk.status_code == 403
            _assert_strict_html_security_headers(r_blk, expected_form_action="'self'")
            assert "not permitted to sign in to the LLM gateway" in r_blk.text
            csrf = _extract_csrf_token(r_blk.text)

        still_pending = db.fetchone(
            "SELECT status FROM oauth_device_codes WHERE device_code_hash = ?",
            (dc_hash,),
        )
        assert still_pending["status"] == "pending"

        # Approve using case/dash denormalized user_code (spaces + lowercase)
        messy_code = f"  {compact_lower[:4]} {compact_lower[4:]}  "
        r_ok = client.post(
            "/device/approve",
            data={
                "csrf_token": csrf,
                "user_code": messy_code,
                "identifier": "dev.cli",
                "password": _DEFAULT_PASSWORD,
                "action": "approve",
            },
        )
        assert r_ok.status_code == 200
        _assert_strict_html_security_headers(r_ok, expected_form_action="'self'")
        assert "Device Authorized" in r_ok.text
        assert dc["user_code"] in r_ok.text
        assert "Max-Age=0" in r_ok.headers.get("set-cookie", "")

        # Subsequent poll returns exact TokenBundleSchema
        r_tok = client.post("/oauth/token", data=poll_payload)
        assert r_tok.status_code == 200
        _assert_strict_json_security_headers(r_tok)
        _assert_token_bundle_schema(
            r_tok.json(),
            expected_user_id="dev.cli",
            expected_email="dev.cli@odc.local",
            expected_role="developer",
            expected_project_id=_DEFAULT_PROJECT_ID,
            expected_models=["ges-coder-fast", "ges-coder-pro"],
        )

        # Replay of consumed device_code -> invalid_grant
        r_replay = client.post("/oauth/token", data=poll_payload)
        assert r_replay.status_code == 400
        assert r_replay.json()["error"] == "invalid_grant"


def test_inv06_device_flow_deny_expired_and_validation_errors(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("dev.deny", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])

        # Invalid client_id on device code request
        r_bad_client = client.post("/oauth/device/code", json={"client_id": "wrong"})
        assert r_bad_client.status_code == 400
        assert r_bad_client.json()["error"] == "invalid_client"

        # Issue valid device code for deny path
        dc = client.post("/oauth/device/code", json={"client_id": _DEFAULT_CLIENT_ID}).json()
        r_page = client.get("/device")
        assert r_page.status_code == 200
        csrf = _extract_csrf_token(r_page.text)

        # Missing CSRF -> 403
        r_no_csrf = client.post(
            "/device/approve",
            data={
                "user_code": dc["user_code"],
                "identifier": "dev.deny",
                "password": _DEFAULT_PASSWORD,
                "action": "deny",
            },
        )
        assert r_no_csrf.status_code == 403
        assert "invalid_csrf" in r_no_csrf.text

        # Wrong password -> 401 (keeps valid code pending and returns fresh CSRF)
        r_bad_pw = client.post(
            "/device/approve",
            data={
                "csrf_token": csrf,
                "user_code": dc["user_code"],
                "identifier": "dev.deny",
                "password": "WrongPassword!",
                "action": "deny",
            },
        )
        assert r_bad_pw.status_code == 401
        csrf = _extract_csrf_token(r_bad_pw.text)

        # Invalid user_code format -> 400
        r_bad_uc = client.post(
            "/device/approve",
            data={
                "csrf_token": csrf,
                "user_code": "0000-IIII",
                "identifier": "dev.deny",
                "password": _DEFAULT_PASSWORD,
                "action": "approve",
            },
        )
        assert r_bad_uc.status_code == 400
        csrf = _extract_csrf_token(r_bad_uc.text)

        # Invalid action -> 400
        r_bad_act = client.post(
            "/device/approve",
            data={
                "csrf_token": csrf,
                "user_code": dc["user_code"],
                "identifier": "dev.deny",
                "password": _DEFAULT_PASSWORD,
                "action": "explode",
            },
        )
        assert r_bad_act.status_code == 400
        csrf = _extract_csrf_token(r_bad_act.text)

        # Unknown user_code -> 400
        r_unknown_uc = client.post(
            "/device/approve",
            data={
                "csrf_token": csrf,
                "user_code": "WXYZ-2345",
                "identifier": "dev.deny",
                "password": _DEFAULT_PASSWORD,
                "action": "approve",
            },
        )
        assert r_unknown_uc.status_code == 400
        csrf = _extract_csrf_token(r_unknown_uc.text)

        # Deny valid code (lowercase, no dash)
        r_deny = client.post(
            "/device/approve",
            data={
                "csrf_token": csrf,
                "user_code": dc["user_code"].replace("-", "").lower(),
                "identifier": "dev.deny",
                "password": _DEFAULT_PASSWORD,
                "action": "deny",
            },
        )
        assert r_deny.status_code == 200
        assert "Authorization Denied" in r_deny.text

        # Polling denied code returns access_denied
        r_poll_denied = client.post(
            "/oauth/token",
            data={
                "grant_type": _DEVICE_GRANT_TYPE,
                "client_id": _DEFAULT_CLIENT_ID,
                "device_code": dc["device_code"],
            },
        )
        assert r_poll_denied.status_code == 400
        assert r_poll_denied.json()["error"] == "access_denied"

        # Attempting to approve an already-denied code fails with 400
        r_page2 = client.get("/device")
        csrf2 = _extract_csrf_token(r_page2.text)
        r_redecide = client.post(
            "/device/approve",
            data={
                "csrf_token": csrf2,
                "user_code": dc["user_code"],
                "identifier": "dev.deny",
                "password": _DEFAULT_PASSWORD,
                "action": "approve",
            },
        )
        assert r_redecide.status_code == 400

        # Expired device code returns expired_token
        dc_exp = client.post("/oauth/device/code", json={"client_id": _DEFAULT_CLIENT_ID}).json()
        db.execute(
            "UPDATE oauth_device_codes SET expires_at = ? WHERE device_code_hash = ?",
            (int(time.time()) - 10, _sha256_hex(dc_exp["device_code"])),
        )
        db.commit()
        r_exp = client.post(
            "/oauth/token",
            data={
                "grant_type": _DEVICE_GRANT_TYPE,
                "client_id": _DEFAULT_CLIENT_ID,
                "device_code": dc_exp["device_code"],
            },
        )
        assert r_exp.status_code == 400
        assert r_exp.json()["error"] == "expired_token"


def test_inv06_device_flow_disabled_returns_403(monkeypatch: Any, tmp_path: Any) -> None:
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_OAUTH_ALLOW_DEVICE_FLOW": "false"},
    ) as (client, _):
        r_code = client.post("/oauth/device/code", json={"client_id": _DEFAULT_CLIENT_ID})
        assert r_code.status_code == 403
        assert r_code.json()["error"] == "access_denied"

        r_page = client.get("/device")
        assert r_page.status_code == 403
        _assert_strict_html_security_headers(r_page, expected_form_action="'self'")

        r_approve = client.post(
            "/device/approve",
            data={"csrf_token": "x" * 64, "user_code": "ABCD-EFGH", "action": "approve"},
        )
        assert r_approve.status_code == 403

        r_poll = client.post(
            "/oauth/token",
            data={
                "grant_type": _DEVICE_GRANT_TYPE,
                "client_id": _DEFAULT_CLIENT_ID,
                "device_code": "pbdc_dummy",
            },
        )
        assert r_poll.status_code == 403
        assert r_poll.json()["error"] == "access_denied"


# ---------------------------------------------------------------------------
# 5. INV-07 Refresh Token Rotation & Reuse Detection
# ---------------------------------------------------------------------------


def test_inv07_refresh_rotates_tokens_and_invalidates_old_gateway_key(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with MockLMStudioServer() as upstream:
        with make_ges_client(monkeypatch, tmp_path) as (client, _):
            _seed_project_and_models(upstream_base_url=upstream.base_url)
            seed_account(
                "dev.rot",
                role_preset="developer",
                allowed_projects=[_DEFAULT_PROJECT_ID],
            )

            b1 = _run_pkce_full_flow(client, "dev.rot")
            gw1, rt1 = b1["access_token"], b1["refresh_token"]

            assert client.get("/oauth/userinfo", headers=_bearer(gw1)).status_code == 200
            assert client.get("/v1/models", headers=_bearer(gw1)).status_code == 200

            # First rotation: rt1 -> (gw2, rt2)
            r_rot1 = client.post(
                "/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": _DEFAULT_CLIENT_ID,
                    "refresh_token": rt1,
                },
            )
            assert r_rot1.status_code == 200
            _assert_strict_json_security_headers(r_rot1)
            b2 = r_rot1.json()
            gw2, rt2 = b2["access_token"], b2["refresh_token"]
            assert gw2.startswith("pb_gw_") and gw2 != gw1
            assert rt2.startswith("pbrt_") and rt2 != rt1

            # Old gateway key is immediately invalidated
            assert client.get("/oauth/userinfo", headers=_bearer(gw1)).status_code == 401
            assert client.get("/v1/models", headers=_bearer(gw1)).status_code == 401
            # New gateway key succeeds on both /oauth/userinfo and /v1/models
            assert client.get("/oauth/userinfo", headers=_bearer(gw2)).status_code == 200
            assert client.get("/v1/models", headers=_bearer(gw2)).status_code == 200

            # Second rotation: rt2 -> (gw3, rt3) preserves family_id and parent_id chain
            r_rot2 = client.post(
                "/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": _DEFAULT_CLIENT_ID,
                    "refresh_token": rt2,
                },
            )
            assert r_rot2.status_code == 200
            b3 = r_rot2.json()
            gw3, rt3 = b3["access_token"], b3["refresh_token"]
            assert gw3 != gw2 and rt3 != rt2

            assert client.get("/oauth/userinfo", headers=_bearer(gw2)).status_code == 401
            assert client.get("/v1/models", headers=_bearer(gw2)).status_code == 401
            assert client.get("/oauth/userinfo", headers=_bearer(gw3)).status_code == 200
            assert client.get("/v1/models", headers=_bearer(gw3)).status_code == 200

            rt_rows = {
                r["token_hash"]: r
                for r in db.fetchall(
                    "SELECT token_id, token_hash, family_id, parent_id, consumed_at, revoked_at "
                    "FROM oauth_refresh_tokens"
                )
            }
            r1 = rt_rows[_sha256_hex(rt1)]
            r2 = rt_rows[_sha256_hex(rt2)]
            r3 = rt_rows[_sha256_hex(rt3)]
            assert r1["family_id"] == r2["family_id"] == r3["family_id"]
            assert r1["parent_id"] is None
            assert r2["parent_id"] == r1["token_id"]
            assert r3["parent_id"] == r2["token_id"]
            assert r1["consumed_at"] is not None
            assert r2["consumed_at"] is not None
            assert r3["consumed_at"] is None and r3["revoked_at"] is None


def test_inv07_refresh_reuse_revokes_entire_family_and_logs_audit_event(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account(
            "dev.reuse",
            role_preset="developer",
            allowed_projects=[_DEFAULT_PROJECT_ID],
        )

        # Family A: login -> rotate twice
        b1 = _run_pkce_full_flow(client, "dev.reuse")
        rt1 = b1["refresh_token"]
        b2 = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": rt1,
            },
        ).json()
        b3 = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": b2["refresh_token"],
            },
        ).json()
        gw3, rt3 = b3["access_token"], b3["refresh_token"]

        # Family B: independent login session for same user must NOT be collateral-damaged
        b_other = _run_pkce_full_flow(client, "dev.reuse")
        gw_other, rt_other = b_other["access_token"], b_other["refresh_token"]

        fam_a = db.fetchone(
            "SELECT family_id FROM oauth_refresh_tokens WHERE token_hash = ?",
            (_sha256_hex(rt1),),
        )["family_id"]
        fam_b = db.fetchone(
            "SELECT family_id FROM oauth_refresh_tokens WHERE token_hash = ?",
            (_sha256_hex(rt_other),),
        )["family_id"]
        assert fam_a != fam_b

        # Pre-condition: newest key of Family A is live
        assert client.get("/oauth/userinfo", headers=_bearer(gw3)).status_code == 200
        assert client.get("/v1/models", headers=_bearer(gw3)).status_code == 200

        # Replay already-rotated old refresh token rt1 -> reuse detection!
        r_reuse = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": rt1,
            },
        )
        assert r_reuse.status_code == 400
        assert r_reuse.json()["error"] == "invalid_grant"
        assert "reuse detected" in r_reuse.json().get("error_description", "").lower()
        _assert_strict_json_security_headers(r_reuse)

        # Entire Family A (all refresh tokens and gateway keys) is revoked
        fam_a_rts = db.fetchall(
            "SELECT revoked_at FROM oauth_refresh_tokens WHERE family_id = ?",
            (fam_a,),
        )
        fam_a_keys = db.fetchall(
            "SELECT revoked_at FROM gateway_keys WHERE family_id = ?",
            (fam_a,),
        )
        assert len(fam_a_rts) == 3 and all(r["revoked_at"] is not None for r in fam_a_rts)
        assert len(fam_a_keys) == 3 and all(k["revoked_at"] is not None for k in fam_a_keys)

        # Immediate 401 on /oauth/userinfo AND /v1/models for newest gw3
        assert client.get("/oauth/userinfo", headers=_bearer(gw3)).status_code == 401
        assert client.get("/v1/models", headers=_bearer(gw3)).status_code == 401

        # Newest unconsumed rt3 is now rejected too
        r_rt3 = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": rt3,
            },
        )
        assert r_rt3.status_code == 400
        assert r_rt3.json()["error"] == "invalid_grant"

        # Audit event security.refresh_token_reuse recorded
        audit = db.fetchone(
            "SELECT event_type, status, actor_username, target_username, details "
            "FROM auth_audit_logs WHERE event_type = 'security.refresh_token_reuse'"
        )
        assert audit is not None
        assert audit["status"] == "warning"
        assert audit["actor_username"] == "dev.reuse"
        assert audit["target_username"] == "dev.reuse"
        details = json.loads(audit["details"])
        assert details["family_id"] == fam_a
        assert details["revoked_keys_count"] >= 1

        # Family B remains completely active
        assert client.get("/oauth/userinfo", headers=_bearer(gw_other)).status_code == 200
        assert client.get("/v1/models", headers=_bearer(gw_other)).status_code == 200
        r_b_rot = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": rt_other,
            },
        )
        assert r_b_rot.status_code == 200


def test_inv07_refresh_negative_cases_unknown_expired_wrong_client_disabled_user(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("dev.neg", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])

        # Unknown refresh token -> invalid_grant (no reuse audit event)
        r_unk = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": "pbrt_nonexistent_token_123456789",
            },
        )
        assert r_unk.status_code == 400
        assert r_unk.json()["error"] == "invalid_grant"
        assert (
            db.fetchone(
                "SELECT id FROM auth_audit_logs WHERE event_type = 'security.refresh_token_reuse'"
            )
            is None
        )

        # Wrong client_id -> invalid_client
        b1 = _run_pkce_full_flow(client, "dev.neg")
        r_cli = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": "bad-client",
                "refresh_token": b1["refresh_token"],
            },
        )
        assert r_cli.status_code == 400
        assert r_cli.json()["error"] == "invalid_client"

        # Expired refresh token -> invalid_grant AND revokes linked gateway key
        db.execute(
            "UPDATE oauth_refresh_tokens SET expires_at = ? WHERE token_hash = ?",
            (int(time.time()) - 10, _sha256_hex(b1["refresh_token"])),
        )
        db.commit()
        r_exp = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": b1["refresh_token"],
            },
        )
        assert r_exp.status_code == 400
        assert r_exp.json()["error"] == "invalid_grant"
        assert client.get("/oauth/userinfo", headers=_bearer(b1["access_token"])).status_code == 401

        # Disabled account on refresh -> invalid_grant AND revokes family
        b2 = _run_pkce_full_flow(client, "dev.neg")
        db.execute("UPDATE mcp_accounts SET status = 'disabled' WHERE username = 'dev.neg'")
        db.commit()
        r_dis = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": b2["refresh_token"],
            },
        )
        assert r_dis.status_code == 400
        assert r_dis.json()["error"] == "invalid_grant"
        rt2_row = db.fetchone(
            "SELECT revoked_at FROM oauth_refresh_tokens WHERE token_hash = ?",
            (_sha256_hex(b2["refresh_token"]),),
        )
        assert rt2_row["revoked_at"] is not None

        # Role changed to auditor on refresh -> 403 access_denied AND revokes family
        seed_account("dev.flip", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])
        b3 = _run_pkce_full_flow(client, "dev.flip")
        db.execute("UPDATE mcp_accounts SET role_preset = 'auditor' WHERE username = 'dev.flip'")
        db.commit()
        r_aud = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": b3["refresh_token"],
            },
        )
        assert r_aud.status_code == 403
        assert r_aud.json()["error"] == "access_denied"
        gw3_row = db.fetchone(
            "SELECT revoked_at FROM gateway_keys WHERE token_hash = ?",
            (_sha256_hex(b3["access_token"]),),
        )
        assert gw3_row["revoked_at"] is not None


def test_inv07_concurrent_refresh_race_allows_only_one_rotation(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("dev.race", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])

        bundle = _run_pkce_full_flow(client, "dev.race")
        rt = bundle["refresh_token"]
        settings = get_gateway_settings()
        barrier = threading.Barrier(2)

        def _worker() -> Tuple[str, Any]:
            barrier.wait(timeout=5.0)
            try:
                res = rotate_refresh_token(rt, _DEFAULT_CLIENT_ID, settings)
                return ("ok", res["access_token"])
            except OAuthError as exc:
                return ("err", exc.error)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: _worker(), range(2)))

        statuses = sorted(o[0] for o in outcomes)
        assert statuses == ["err", "ok"], f"Unexpected concurrent refresh outcomes: {outcomes!r}"
        err_code = next(o[1] for o in outcomes if o[0] == "err")
        winner_gw = next(o[1] for o in outcomes if o[0] == "ok")
        assert err_code == "invalid_grant"

        # Reuse detection revoked the winning key too
        assert client.get("/oauth/userinfo", headers=_bearer(winner_gw)).status_code == 401
        assert (
            db.fetchone(
                "SELECT event_type FROM auth_audit_logs WHERE event_type = 'security.refresh_token_reuse'"
            )
            is not None
        )


# ---------------------------------------------------------------------------
# 6. /oauth/userinfo (Header-Only Bearer & CodeVista UserInfoSchema)
# ---------------------------------------------------------------------------


def test_inv06_userinfo_strictly_requires_bearer_header_only(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models(
            max_rpm_limit=30,
            max_tpm_limit=120000,
            max_daily_token_limit=2000000,
        )
        seed_account(
            "dev.info",
            role_preset="developer",
            email=None,
            allowed_projects=[_DEFAULT_PROJECT_ID],
            rpm_limit=15,
            daily_token_limit=500000,
        )
        session_tok = login_session(client, "dev.info", _DEFAULT_PASSWORD)
        bundle = _run_pkce_full_flow(client, "dev.info")
        gw_key = bundle["access_token"]

        # Seed usage for UTC today to confirm tokens_used_today aggregation
        today = utc_today()
        now = int(time.time())
        db.execute(
            """
            INSERT INTO gateway_usage_daily (
                usage_date, username, project_id, model_alias,
                request_count, blocked_count, error_count,
                prompt_tokens, completion_tokens, total_tokens, updated_at
            ) VALUES (?, 'dev.info', ?, 'ges-coder-fast', 3, 0, 0, 1000, 450, 1450, ?)
            """,
            (today, _DEFAULT_PROJECT_ID, now),
        )
        db.commit()

        # Negative cases: missing, query ?token=, query ?api_key=, cookie pb_session, malformed headers
        r_missing = client.get("/oauth/userinfo")
        assert r_missing.status_code == 401
        assert r_missing.json()["error"] == "invalid_token"
        _assert_strict_json_security_headers(r_missing)

        r_q_only = client.get("/oauth/userinfo", params={"token": gw_key})
        assert r_q_only.status_code == 401
        assert r_q_only.json()["error"] == "invalid_token"

        # Query ?token= must be rejected even if a valid Bearer header is also supplied
        r_q_both = client.get("/oauth/userinfo", params={"token": gw_key}, headers=_bearer(gw_key))
        assert r_q_both.status_code == 401
        assert r_q_both.json()["error"] == "invalid_token"

        r_api_key_q = client.get("/oauth/userinfo", params={"api_key": gw_key})
        assert r_api_key_q.status_code == 401
        assert r_api_key_q.json()["error"] == "invalid_token"

        # pb_session cookie must be rejected
        client.cookies.set("pb_session", session_tok)
        r_cookie = client.get("/oauth/userinfo")
        assert r_cookie.status_code == 401
        assert r_cookie.json()["error"] == "invalid_token"
        client.cookies.clear()

        for bad_auth in (
            f"Basic {gw_key}",
            f"Token {gw_key}",
            gw_key,
            f"Bearer {gw_key} extra",
        ):
            r_bad = client.get("/oauth/userinfo", headers={"Authorization": bad_auth})
            assert r_bad.status_code == 401, f"Expected 401 for Authorization={bad_auth!r}"

        # Unknown pb_gw_ key
        r_unk = client.get("/oauth/userinfo", headers=_bearer("pb_gw_nonexistent_000000"))
        assert r_unk.status_code == 401

        # Positive case: valid Authorization: Bearer returns exact CodeVista UserInfoSchema
        r_ok = client.get("/oauth/userinfo", headers=_bearer(gw_key))
        assert r_ok.status_code == 200
        _assert_strict_json_security_headers(r_ok)
        info = r_ok.json()
        _assert_user_info_schema(
            info,
            expected_user_id="dev.info",
            expected_email="dev.info@odc.local",
            expected_role="developer",
            expected_project_id=_DEFAULT_PROJECT_ID,
            expected_models=["ges-coder-fast", "ges-coder-pro"],
            expected_rpm=15,       # user override
            expected_tpm=120000,   # inherited from project policy
            expected_daily_limit=500000,  # user override
            expected_tokens_used_today=1450,
        )
        # Verify quota_reset_at is next UTC midnight
        now_dt = datetime.now(timezone.utc)
        assert info["quota_reset_at"].endswith("T00:00:00Z")
        assert info["quota_reset_at"] > now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_inv06_userinfo_blocks_disabled_and_llm_denied_accounts(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("dev.u1", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])
        b1 = _run_pkce_full_flow(client, "dev.u1")
        db.execute("UPDATE mcp_accounts SET status = 'disabled' WHERE username = 'dev.u1'")
        db.commit()
        r_dis = client.get("/oauth/userinfo", headers=_bearer(b1["access_token"]))
        assert r_dis.status_code == 401
        assert r_dis.json()["error"] == "invalid_token"

        seed_account("dev.u2", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])
        b2 = _run_pkce_full_flow(client, "dev.u2")
        db.execute("UPDATE mcp_accounts SET role_preset = 'auditor' WHERE username = 'dev.u2'")
        db.commit()
        r_aud = client.get("/oauth/userinfo", headers=_bearer(b2["access_token"]))
        assert r_aud.status_code == 403
        assert r_aud.json()["error"] == "access_denied"


# ---------------------------------------------------------------------------
# 7. POST /oauth/revoke
# ---------------------------------------------------------------------------


def test_inv06_revoke_access_and_refresh_tokens_cleanly(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_and_models()
        seed_account("dev.rev", role_preset="developer", allowed_projects=[_DEFAULT_PROJECT_ID])

        # Missing token -> 400 invalid_request
        r_missing = client.post("/oauth/revoke", json={})
        assert r_missing.status_code == 400
        assert r_missing.json()["error"] == "invalid_request"
        _assert_strict_json_security_headers(r_missing)

        # Revoke unknown token is idempotent (200 {"revoked": true})
        r_unk = client.post("/oauth/revoke", json={"token": "pb_gw_unknown_token_12345"})
        assert r_unk.status_code == 200
        assert r_unk.json() == {"revoked": True}
        _assert_strict_json_security_headers(r_unk)

        # Revoke access token via JSON body -> invalidates pb_gw_ immediately
        b1 = _run_pkce_full_flow(client, "dev.rev")
        gw1, rt1 = b1["access_token"], b1["refresh_token"]
        assert client.get("/oauth/userinfo", headers=_bearer(gw1)).status_code == 200
        r_rev_gw = client.post(
            "/oauth/revoke",
            json={"token": gw1, "token_type_hint": "access_token"},
        )
        assert r_rev_gw.status_code == 200
        assert r_rev_gw.json() == {"revoked": True}
        assert client.get("/oauth/userinfo", headers=_bearer(gw1)).status_code == 401
        assert client.get("/v1/models", headers=_bearer(gw1)).status_code == 401
        # Idempotent second revoke
        r_rev_gw2 = client.post("/oauth/revoke", json={"token": gw1})
        assert r_rev_gw2.status_code == 200
        assert r_rev_gw2.json() == {"revoked": True}

        # Revoke access token via Authorization: Bearer header (empty body)
        b2 = _run_pkce_full_flow(client, "dev.rev")
        gw2 = b2["access_token"]
        r_rev_hdr = client.post("/oauth/revoke", headers=_bearer(gw2))
        assert r_rev_hdr.status_code == 200
        assert r_rev_hdr.json() == {"revoked": True}
        assert client.get("/oauth/userinfo", headers=_bearer(gw2)).status_code == 401

        # Revoke refresh token (form-encoded) -> revokes ENTIRE family including active pb_gw_
        b3 = _run_pkce_full_flow(client, "dev.rev")
        gw3, rt3 = b3["access_token"], b3["refresh_token"]
        assert client.get("/oauth/userinfo", headers=_bearer(gw3)).status_code == 200
        assert client.get("/v1/models", headers=_bearer(gw3)).status_code == 200

        r_rev_rt = client.post(
            "/oauth/revoke",
            data={"token": rt3, "token_type_hint": "refresh_token"},
        )
        assert r_rev_rt.status_code == 200
        assert r_rev_rt.json() == {"revoked": True}

        assert client.get("/oauth/userinfo", headers=_bearer(gw3)).status_code == 401
        assert client.get("/v1/models", headers=_bearer(gw3)).status_code == 401
        r_use_revoked_rt = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": _DEFAULT_CLIENT_ID,
                "refresh_token": rt3,
            },
        )
        assert r_use_revoked_rt.status_code == 400
        assert r_use_revoked_rt.json()["error"] == "invalid_grant"

        # Clean up unused rt1 from access-only revocation check stays separate from b3
        assert rt1 != rt3
