"""Deep QA Squad 1 — Subsystems 01, 05, 12, and 13 Integration & Security Suite.

Covers BOTH happy paths and adversarial / corner-case ("Ngóc Ngách") tests for:
- Subsystem 01: IAM, Auth, 4-Tier Project Memberships, OAuth PKCE S256, RFC 8628 Device Flow & Offboarding
- Subsystem 05: ODC Local AI Gateway (/v1/*), Quotas, DLP, SSRF Guards & Admin Gateway Console
- Subsystem 12: Workflow Studio (DAG Engine, Approval Gates, Expression Sandbox, Cross-Project IDOR & RBAC)
- Subsystem 13: M8 v2 Hindsight Self-Learning, Client Portal (portal:only sweep), Onboarding Hub & Read-Only Mode

Strictly isolated to temporary SQLite databases under ``tmp_path``; never touches live PG or repo ``./data/``.
"""

from __future__ import annotations

import base64
import html as html_lib
import io
import json
import re
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.gateway import dlp, oauth_service, project_memberships, validators
from projectbrain.gateway.config import get_gateway_settings
from projectbrain.graphify_engine import doc_versioning, learning_engine, qc_uat
from projectbrain.server.security_guards import validate_outbound_url
from projectbrain.workflows import artifacts as wf_artifacts
from projectbrain.workflows import builtin_nodes, expression as wf_expr
from projectbrain.workflows.client_registry import get_client_hub
from projectbrain.workflows.dag_engine import get_workflow_engine
from tests.ges_helpers import (
    login_session,
    make_ges_client,
    make_pkce_pair,
    rotate_admin_token,
    seed_account,
)
from tests.ges_mock_upstream import MockLMStudioServer

# Synthetic signing key & valid minimal PNG magic bytes for isolated workflow tests.
_WF_SIGNING_KEY = "wf-qa1-signing-key-0123456789abcdef0123456789abcdef"
_VALID_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 24

_CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


def _extract_csrf_token(html_body: str) -> str:
    match = _CSRF_RE.search(html_body)
    assert match, f"csrf_token hidden input not found in HTML response:\n{html_body[:600]}"
    return html_lib.unescape(match.group(1))


def _auth_header(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _wait_for_condition(predicate, *, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _base_wf_extra_env(tmp_path: Path, **overrides: str) -> Dict[str, str]:
    artifacts_root = tmp_path / "wf_artifacts"
    cfg = {
        "PB_WF_LEASE_SIGNING_KEY": _WF_SIGNING_KEY,
        "PB_WF_ARTIFACTS_ROOT": str(artifacts_root),
        "PB_WF_ALLOWED_CLIENT_CIDRS": "127.0.0.1/32,192.168.80.0/24",
        "PB_WF_REQUIRE_TWO_PERSON_APPROVAL": "false",
    }
    cfg.update(overrides)
    return cfg


def _issue_gateway_token(
    username: str,
    *,
    project_id: Optional[str] = "proj_alpha",
) -> Tuple[str, str]:
    """Create a real PKCE-style ``pb_gw_*`` key pair bound to ``username``."""
    _verifier, challenge = make_pkce_pair()
    params = {
        "client_id": "codevista",
        "response_type": "code",
        "redirect_uri": "http://127.0.0.1:49152/callback",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "state-12345678",
    }
    code = oauth_service.create_authorization_code(username, params, project_id)
    bundle = oauth_service.exchange_authorization_code(
        code, _verifier, params["redirect_uri"], "codevista"
    )
    return bundle["access_token"], bundle["refresh_token"]


def _setup_mock_upstream_and_alias(
    client: TestClient,
    admin_tok: str,
    mock_srv: MockLMStudioServer,
    *,
    upstream_id: str = "lm-local",
    alias_id: str = "qa-coder",
    upstream_model_name: str = "qwen3-coder-30b-a3b-mlx",
    project_id: str = "proj_alpha",
    block_secrets: bool = True,
    block_jwt_tokens: bool = False,
) -> None:
    hdrs = _auth_header(admin_tok)
    r_up = client.post(
        "/admin/gateway/upstreams",
        headers=hdrs,
        json={
            "upstream_id": upstream_id,
            "display_name": "Local QA Mock",
            "base_url": mock_srv.base_url,
            "api_key": "upstream-local-secret-value",
            "provider_type": "lmstudio",
            "max_concurrent_requests": 2,
            "is_enabled": True,
        },
    )
    assert r_up.status_code == 201, f"create upstream failed: {r_up.status_code} {r_up.text}"

    r_mod = client.post(
        "/admin/gateway/models",
        headers=hdrs,
        json={
            "alias_id": alias_id,
            "display_name": "QA Coder Alias",
            "upstream_id": upstream_id,
            "upstream_model_name": upstream_model_name,
            "model_type": "chat",
            "min_role_tier": "trainee",
            "is_enabled": True,
        },
    )
    assert r_mod.status_code == 201, f"create model failed: {r_mod.status_code} {r_mod.text}"

    r_pol = client.put(
        f"/admin/gateway/project-policies/{project_id}",
        headers=hdrs,
        json={
            "display_name": "QA Project Policy",
            "allow_all_models": True,
            "block_secrets": block_secrets,
            "block_jwt_tokens": block_jwt_tokens,
            "block_db_passwords": False,
        },
    )
    assert r_pol.status_code == 200, f"put policy failed: {r_pol.status_code} {r_pol.text}"


# ===========================================================================
# Subsystem 01 — IAM, Auth, 4-Tier Memberships, OAuth PKCE & Offboarding
# ===========================================================================


class TestSubsystem01IAMAndOAuth:
    """Deep happy, security, and corner-case tests for Subsystem 01."""

    def test_iam_register_login_cookie_me_and_logout(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=False,
            extra_env={"PB_ALLOW_REGISTRATION": "true"},
        ) as (client, _env):
            monkeypatch.setattr(env, "allow_registration", True)
            seed_account("admin", role_preset="admin")

            r_reg = client.post(
                "/auth/register",
                json={
                    "username": "alice_dev",
                    "email": "alice@odc.local",
                    "display_name": "Alice Dev",
                    "password": "StrongPassword!1",
                },
            )
            assert r_reg.status_code == 200, r_reg.text
            assert "pb_session" in client.cookies
            assert r_reg.json()["account"]["username"] == "alice_dev"

            # Session cookie authenticates GET /auth/me without Authorization header
            r_me = client.get("/auth/me")
            assert r_me.status_code == 200, r_me.text
            assert r_me.json()["account"]["username"] == "alice_dev"

            # Logout clears cookie and revokes session server-side
            old_cookie = client.cookies.get("pb_session")
            r_out = client.post("/auth/logout")
            assert r_out.status_code == 200, r_out.text
            r_after = client.get("/auth/me", headers=_auth_header(old_cookie))
            assert r_after.status_code == 401

            # Re-login via password sets fresh cookie jar session
            r_login = client.post(
                "/auth/login",
                json={"identifier": "alice@odc.local", "password": "StrongPassword!1"},
            )
            assert r_login.status_code == 200, r_login.text
            assert client.get("/auth/me").status_code == 200

    def test_iam_switch_persona_tester_alias_to_qc(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("admin", role_preset="admin")
            seed_account("qa_user", role_preset="developer", allowed_projects="proj_a")
            db.execute(
                "UPDATE account_persona_profiles SET allowed_personas_json = ? WHERE username = ?",
                (json.dumps(["developer", "qc"]), "qa_user"),
            )
            db.commit()

            sess = login_session(client, "qa_user")
            r_sw = client.post(
                "/auth/me/active-persona",
                headers=_auth_header(sess),
                json={"persona": "tester"},
            )
            assert r_sw.status_code == 200, r_sw.text
            assert r_sw.json()["primary_persona"] == "qc"
            assert r_sw.json()["active_persona"] == "qc"

            r_me = client.get("/auth/me", headers=_auth_header(sess))
            assert r_me.status_code == 200
            assert r_me.json()["account"]["primary_persona"] == "qc"

    def test_iam_pat_create_bearer_auth_and_revoke(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("pat_dev", role_preset="developer", allowed_projects="proj_a")
            sess = login_session(client, "pat_dev")

            r_create = client.post(
                "/auth/api-keys",
                headers=_auth_header(sess),
                json={
                    "name": "ci-pat",
                    "expires_in_days": 7,
                    "allowed_projects": "proj_a",
                    "role_scope": "collaborator",
                },
            )
            assert r_create.status_code == 200, r_create.text
            pat = r_create.json()["api_key"]
            key_id = r_create.json()["key"]["key_id"]
            assert pat.startswith("pb_pat_")

            r_me = client.get("/auth/me", headers=_auth_header(pat))
            assert r_me.status_code == 200
            assert r_me.json()["account"]["auth_method"] == "api_key"
            assert r_me.json()["account"]["username"] == "pat_dev"

            r_del = client.delete(f"/auth/api-keys/{key_id}", headers=_auth_header(sess))
            assert r_del.status_code == 200, r_del.text

            r_revoked = client.get("/auth/me", headers=_auth_header(pat))
            assert r_revoked.status_code == 401

    def test_oauth_pkce_s256_authorize_login_token_userinfo_happy(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account(
                "pkce_dev",
                password="Password!1234",
                role_preset="developer",
                email="pkce_dev@odc.local",
                allowed_projects="proj_a",
            )
            verifier, challenge = make_pkce_pair()
            redirect_uri = "http://127.0.0.1:49222/callback"
            state = "state-pkce-happy-123"

            r_auth = client.get(
                "/oauth/authorize",
                params={
                    "client_id": "codevista",
                    "response_type": "code",
                    "redirect_uri": redirect_uri,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "state": state,
                },
            )
            assert r_auth.status_code == 200, r_auth.text
            csrf_tok = _extract_csrf_token(r_auth.text)

            r_login = client.post(
                "/oauth/login",
                data={
                    "csrf_token": csrf_tok,
                    "client_id": "codevista",
                    "response_type": "code",
                    "redirect_uri": redirect_uri,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "state": state,
                    "identifier": "pkce_dev",
                    "password": "Password!1234",
                },
                follow_redirects=False,
            )
            assert r_login.status_code == 302, r_login.text
            loc = urlsplit(r_login.headers["location"])
            qs = parse_qs(loc.query)
            assert qs.get("state") == [state]
            auth_code = qs["code"][0]
            assert auth_code.startswith("pbac_")

            r_tok = client.post(
                "/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": "codevista",
                    "code": auth_code,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                },
            )
            assert r_tok.status_code == 200, r_tok.text
            bundle = r_tok.json()
            assert bundle["access_token"].startswith("pb_gw_")
            assert bundle["refresh_token"].startswith("pbrt_")

            r_info = client.get("/oauth/userinfo", headers=_auth_header(bundle["access_token"]))
            assert r_info.status_code == 200, r_info.text
            assert r_info.json()["user"]["id"] == "pkce_dev"

    def test_oauth_rfc8628_device_flow_happy(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env={"PB_OAUTH_ALLOW_DEVICE_FLOW": "true"},
        ) as (client, _env):
            seed_account("dev_cli", role_preset="developer", allowed_projects="proj_a")

            r_dc = client.post(
                "/oauth/device/code",
                json={"client_id": "codevista", "device_id": "laptop-1", "client_type": "cli"},
            )
            assert r_dc.status_code == 200, r_dc.text
            dc_payload = r_dc.json()
            device_code = dc_payload["device_code"]
            user_code = dc_payload["user_code"]
            assert device_code.startswith("pbdc_")
            assert re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", user_code)

            # Pending before approval
            r_pending = client.post(
                "/oauth/token",
                json={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": "codevista",
                    "device_code": device_code,
                },
            )
            assert r_pending.status_code == 400
            assert r_pending.json()["error"] == "authorization_pending"

            r_page = client.get("/device", params={"user_code": user_code})
            assert r_page.status_code == 200
            csrf_tok = _extract_csrf_token(r_page.text)

            r_app = client.post(
                "/device/approve",
                data={
                    "csrf_token": csrf_tok,
                    "user_code": user_code,
                    "identifier": "dev_cli",
                    "password": "Password!1234",
                    "action": "approve",
                },
            )
            assert r_app.status_code == 200, r_app.text

            r_tok = client.post(
                "/oauth/token",
                json={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": "codevista",
                    "device_code": device_code,
                },
            )
            assert r_tok.status_code == 200, r_tok.text
            assert r_tok.json()["access_token"].startswith("pb_gw_")

    def test_four_tier_project_memberships_happy(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_sess = login_session(client, "admin")
            admin_tok = rotate_admin_token(client, admin_sess)
            hdrs = _auth_header(admin_tok)

            tier_users = {
                "u_lead": "lead",
                "u_member": "member",
                "u_kb": "kb_reader",
                "u_doc": "doc_reader",
            }
            for uname, m_role in tier_users.items():
                seed_account(uname, role_preset="developer", allowed_projects="proj_a")
                r = client.put(
                    f"/pm/team/projects/proj_a/memberships/{uname}",
                    headers=hdrs,
                    json={"membership_role": m_role},
                )
                assert r.status_code == 200, f"{uname}: {r.status_code} {r.text}"
                assert r.json()["membership"]["membership_role"] == m_role

            r_list = client.get("/pm/team/projects/proj_a/memberships", headers=hdrs)
            assert r_list.status_code == 200, r_list.text
            got = {m["username"]: m["membership_role"] for m in r_list.json()["memberships"]}
            assert got == tier_users

            # Check effective auth contexts directly for each tier
            for uname, expected_tier in tier_users.items():
                acct_tok = db.fetchone(
                    "SELECT token FROM mcp_accounts WHERE username = ?", (uname,)
                )["token"]
                acct = client.get("/auth/me", headers=_auth_header(acct_tok)).json()["account"]
                eff_role, eff_caps, m_role = project_memberships.resolve_project_auth_context(
                    acct, "proj_a"
                )
                assert m_role == expected_tier
                if expected_tier in ("kb_reader", "doc_reader"):
                    assert eff_role == "reader"
                    assert "doc:write" not in eff_caps
                elif expected_tier == "lead":
                    assert eff_role == "collaborator"
                    assert "graph:build" in eff_caps

            kb_acct = client.get(
                "/auth/me",
                headers=_auth_header(
                    db.fetchone("SELECT token FROM mcp_accounts WHERE username = 'u_kb'")["token"]
                ),
            ).json()["account"]
            doc_acct = client.get(
                "/auth/me",
                headers=_auth_header(
                    db.fetchone("SELECT token FROM mcp_accounts WHERE username = 'u_doc'")["token"]
                ),
            ).json()["account"]
            kb_tools = project_memberships.resolve_effective_mcp_tools_for_project(kb_acct, "proj_a")
            doc_tools = project_memberships.resolve_effective_mcp_tools_for_project(doc_acct, "proj_a")
            assert "projectbrain_query_codegraph" in kb_tools
            assert "projectbrain_query_codegraph" not in doc_tools

    def test_offboarding_account_cleanly(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_sess = login_session(client, "admin")
            admin_tok = rotate_admin_token(client, admin_sess)

            seed_account("departing", role_preset="developer", allowed_projects="proj_a")
            dev_sess = login_session(client, "departing")
            r_pat = client.post(
                "/auth/api-keys",
                headers=_auth_header(dev_sess),
                json={"name": "laptop-pat", "allowed_projects": "proj_a"},
            )
            assert r_pat.status_code == 200
            pat = r_pat.json()["api_key"]
            gw_tok, _rt = _issue_gateway_token("departing", project_id="proj_a")

            r_off = client.post(
                "/auth/accounts/departing/offboard",
                headers=_auth_header(admin_tok),
                json={"reason": "Left project"},
            )
            assert r_off.status_code == 200, r_off.text
            assert r_off.json()["account_status"] == "disabled"

            assert client.get("/auth/me", headers=_auth_header(dev_sess)).status_code in (401, 403)
            assert client.get("/auth/me", headers=_auth_header(pat)).status_code in (401, 403)
            assert client.get("/v1/models", headers=_auth_header(gw_tok)).status_code in (401, 403)

    def test_wrong_password_and_account_lockout(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            monkeypatch.setattr(env, "auth_lockout_max_attempts", 3)
            monkeypatch.setattr(env, "auth_lockout_seconds", 120)
            seed_account("victim", role_preset="developer", allowed_projects="proj_a")

            for _ in range(3):
                r_bad = client.post(
                    "/auth/login",
                    json={"identifier": "victim", "password": "WrongPassword!"},
                )
                assert r_bad.status_code == 401

            r_locked = client.post(
                "/auth/login",
                json={"identifier": "victim", "password": "Password!1234"},
            )
            assert r_locked.status_code == 429
            assert "retry-after" in {k.lower() for k in r_locked.headers.keys()}

    def test_disabled_account_blocks_existing_session_and_pat(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_sess = login_session(client, "admin")
            admin_tok = rotate_admin_token(client, admin_sess)

            seed_account("bob", role_preset="developer", allowed_projects="proj_a")
            bob_sess = login_session(client, "bob")
            pat = client.post(
                "/auth/api-keys",
                headers=_auth_header(bob_sess),
                json={"name": "bob-pat", "allowed_projects": "proj_a"},
            ).json()["api_key"]

            r_dis = client.patch(
                "/auth/accounts/bob/status",
                headers=_auth_header(admin_tok),
                json={"status": "disabled"},
            )
            assert r_dis.status_code == 200

            assert client.get("/auth/me", headers=_auth_header(bob_sess)).status_code in (401, 403)
            assert client.get("/auth/me", headers=_auth_header(pat)).status_code in (401, 403)
            assert (
                client.post(
                    "/auth/login",
                    json={"identifier": "bob", "password": "Password!1234"},
                ).status_code
                in (401, 403)
            )

    @pytest.mark.parametrize(
        "path,param_name,extra_params",
        [
            ("/auth/me", "token", {}),
            ("/templates", "api_key", {"project_id": "proj_a"}),
        ],
    )
    def test_query_string_token_leak_rejected(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        path: str,
        param_name: str,
        extra_params: Dict[str, str],
    ) -> None:
        """Security contract: bearer/API tokens passed in URL query strings MUST be rejected."""
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("q_dev", role_preset="developer", allowed_projects="proj_a")
            sess = login_session(client, "q_dev")
            pat = client.post(
                "/auth/api-keys",
                headers=_auth_header(sess),
                json={"name": "qs-pat", "allowed_projects": "proj_a"},
            ).json()["api_key"]

            params = {param_name: pat, **extra_params}
            resp = client.get(path, params=params)
            assert resp.status_code in (400, 401), (
                f"Query-string {param_name} leak accepted on GET {path}?{param_name}=... "
                f"(expected 400/401, got {resp.status_code})"
            )

    def test_oauth_pkce_wrong_verifier_and_code_replay_attack(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("pkce_sec", role_preset="developer", allowed_projects="proj_a")
            verifier, challenge = make_pkce_pair()
            redirect_uri = "http://127.0.0.1:49333/callback"
            params = {
                "client_id": "codevista",
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "state-replay-test-1",
            }
            code1 = oauth_service.create_authorization_code("pkce_sec", params, "proj_a")
            wrong_verifier, _ = make_pkce_pair()

            r_wrong = client.post(
                "/oauth/token",
                json={
                    "grant_type": "authorization_code",
                    "client_id": "codevista",
                    "code": code1,
                    "code_verifier": wrong_verifier,
                    "redirect_uri": redirect_uri,
                },
            )
            assert r_wrong.status_code == 400
            assert r_wrong.json()["error"] == "invalid_grant"

            # Even retrying with the correct verifier after a failed exchange must fail (code burned)
            r_retry = client.post(
                "/oauth/token",
                json={
                    "grant_type": "authorization_code",
                    "client_id": "codevista",
                    "code": code1,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                },
            )
            assert r_retry.status_code == 400
            assert r_retry.json()["error"] == "invalid_grant"

            # Valid exchange followed by replay attack must return 400
            code2 = oauth_service.create_authorization_code("pkce_sec", params, "proj_a")
            r_ok = client.post(
                "/oauth/token",
                json={
                    "grant_type": "authorization_code",
                    "client_id": "codevista",
                    "code": code2,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                },
            )
            assert r_ok.status_code == 200
            r_replay = client.post(
                "/oauth/token",
                json={
                    "grant_type": "authorization_code",
                    "client_id": "codevista",
                    "code": code2,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                },
            )
            assert r_replay.status_code == 400
            assert r_replay.json()["error"] == "invalid_grant"

    def test_oauth_pkce_mismatched_redirect_uri_and_plain_method_rejected(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("pkce_uri", role_preset="developer", allowed_projects="proj_a")
            verifier, challenge = make_pkce_pair()

            # code_challenge_method=plain must be rejected at /oauth/authorize
            r_plain = client.get(
                "/oauth/authorize",
                params={
                    "client_id": "codevista",
                    "response_type": "code",
                    "redirect_uri": "http://127.0.0.1:49444/callback",
                    "code_challenge": challenge,
                    "code_challenge_method": "plain",
                    "state": "state-plain-reject",
                },
            )
            assert r_plain.status_code == 400

            # Mismatched redirect_uri at /oauth/token must be rejected
            good_uri = "http://127.0.0.1:49444/callback"
            evil_uri = "http://127.0.0.1:49999/callback"
            code = oauth_service.create_authorization_code(
                "pkce_uri",
                {
                    "client_id": "codevista",
                    "response_type": "code",
                    "redirect_uri": good_uri,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "state": "state-mismatch-uri",
                },
                "proj_a",
            )
            r_mis = client.post(
                "/oauth/token",
                json={
                    "grant_type": "authorization_code",
                    "client_id": "codevista",
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": evil_uri,
                },
            )
            assert r_mis.status_code == 400
            assert r_mis.json()["error"] == "invalid_grant"

    def test_privilege_escalation_pm_and_lead_guards(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_sess = login_session(client, "admin")
            admin_tok = rotate_admin_token(client, admin_sess)

            pm1 = seed_account("pm_one", role_preset="pm", allowed_projects="proj_a")
            seed_account("pm_peer", role_preset="pm", allowed_projects="proj_a")
            lead1 = seed_account("lead_one", role_preset="developer", allowed_projects="proj_a")
            seed_account("dev_target", role_preset="developer", allowed_projects="proj_a")

            client.put(
                "/pm/team/projects/proj_a/memberships/lead_one",
                headers=_auth_header(admin_tok),
                json={"membership_role": "lead"},
            )

            pm_hdrs = _auth_header(pm1["token"])
            lead_hdrs = _auth_header(lead1["token"])

            # PM cannot create admin via /pm/team/users or /auth/accounts
            assert (
                client.post(
                    "/pm/team/users",
                    headers=pm_hdrs,
                    json={
                        "username": "rogue_admin",
                        "password": "Password!1234",
                        "role_preset": "admin",
                        "allowed_projects": ["proj_a"],
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/auth/accounts",
                    headers=pm_hdrs,
                    json={"username": "rogue_admin2", "role": "admin", "password": "Password!1234"},
                ).status_code
                == 403
            )
            # PM cannot demote/delete/offboard admin or peer PM
            assert (
                client.patch(
                    "/pm/team/users/admin",
                    headers=pm_hdrs,
                    json={"role_preset": "developer"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/pm/team/users/pm_peer/offboard",
                    headers=pm_hdrs,
                    json={"reason": "hostile"},
                ).status_code
                == 403
            )
            assert (
                client.delete("/auth/accounts/admin", headers=pm_hdrs).status_code == 403
            )

            # Project lead cannot grant 'lead' to another user or revoke PM/admin
            assert (
                client.put(
                    "/pm/team/projects/proj_a/memberships/dev_target",
                    headers=lead_hdrs,
                    json={"membership_role": "lead"},
                ).status_code
                == 403
            )
            assert (
                client.delete(
                    "/pm/team/projects/proj_a/memberships/pm_one",
                    headers=lead_hdrs,
                ).status_code
                == 403
            )
            assert (
                client.delete(
                    "/pm/team/projects/proj_a/memberships/admin",
                    headers=lead_hdrs,
                ).status_code
                == 403
            )

    def test_kb_reader_and_doc_reader_blocked_from_write_mutations(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_sess = login_session(client, "admin")
            admin_tok = rotate_admin_token(client, admin_sess)

            for uname, m_role in (("mem_kb", "kb_reader"), ("mem_doc", "doc_reader")):
                acct = seed_account(uname, role_preset="developer", allowed_projects="proj_a")
                r_m = client.put(
                    f"/pm/team/projects/proj_a/memberships/{uname}",
                    headers=_auth_header(admin_tok),
                    json={"membership_role": m_role},
                )
                assert r_m.status_code == 200
                hdrs = _auth_header(acct["token"])

                assert (
                    client.post(
                        "/templates",
                        headers=hdrs,
                        json={
                            "project_id": "proj_a",
                            "template_key": f"tpl_{uname}",
                            "title": "Blocked",
                            "markdown_template": "# No",
                        },
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        "/ba/requirements",
                        headers=hdrs,
                        json={"project_id": "proj_a", "title": "Blocked req"},
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        "/workflows",
                        headers=hdrs,
                        json={
                            "project_id": "proj_a",
                            "name": "Blocked WF",
                            "dag": {"nodes": [{"node_id": "s", "node_type": "trigger"}], "edges": []},
                        },
                    ).status_code
                    == 403
                )
                assert (
                    client.put(
                        "/pm/team/projects/proj_a/memberships/mem_kb",
                        headers=hdrs,
                        json={"membership_role": "member"},
                    ).status_code
                    == 403
                )

    @pytest.mark.parametrize(
        "bad_username",
        [
            "admin'; DROP TABLE mcp_accounts;--",
            "bad\x00user",
            "   ",
            "user name",
        ],
    )
    def test_registration_and_account_create_reject_unsafe_usernames(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        bad_username: str,
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=False,
            extra_env={"PB_ALLOW_REGISTRATION": "true"},
        ) as (client, _env):
            monkeypatch.setattr(env, "allow_registration", True)
            seed_account("admin", role_preset="admin")
            admin_sess = login_session(client, "admin")
            admin_tok = rotate_admin_token(client, admin_sess)

            r_reg = client.post(
                "/auth/register",
                json={"username": bad_username, "password": "Password!1234"},
            )
            assert r_reg.status_code in (400, 422), (
                f"/auth/register accepted unsafe username {bad_username!r}: {r_reg.status_code}"
            )

            r_team = client.post(
                "/pm/team/users",
                headers=_auth_header(admin_tok),
                json={
                    "username": bad_username,
                    "password": "Password!1234",
                    "role_preset": "developer",
                    "allowed_projects": ["proj_a"],
                },
            )
            assert r_team.status_code in (400, 422), (
                f"/pm/team/users accepted unsafe username {bad_username!r}: {r_team.status_code}"
            )

            r_acct = client.post(
                "/auth/accounts",
                headers=_auth_header(admin_tok),
                json={"username": bad_username, "role": "collaborator", "password": "Password!1234"},
            )
            assert r_acct.status_code in (400, 422), (
                f"/auth/accounts accepted unsafe username {bad_username!r}: {r_acct.status_code}"
            )


# ===========================================================================
# Subsystem 05 — ODC Local AI Gateway (/v1/*), Quotas, DLP & Admin Console
# ===========================================================================


class TestSubsystem05GatewayAndDLP:
    """Deep happy, DLP, SSRF, and RBAC tests for Subsystem 05."""

    def test_gateway_models_and_chat_completions_against_mock_upstream(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with MockLMStudioServer() as mock_srv:
            with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
                seed_account("admin", role_preset="admin")
                admin_sess = login_session(client, "admin")
                admin_tok = rotate_admin_token(client, admin_sess)
                seed_account("gw_dev", role_preset="developer", allowed_projects="proj_alpha")
                _setup_mock_upstream_and_alias(client, admin_tok, mock_srv)
                gw_tok, _rt = _issue_gateway_token("gw_dev", project_id="proj_alpha")

                r_models = client.get("/v1/models", headers=_auth_header(gw_tok))
                assert r_models.status_code == 200, r_models.text
                ids = [m["id"] for m in r_models.json()["data"]]
                assert "qa-coder" in ids
                assert "qwen3-coder-30b-a3b-mlx" not in ids

                r_chat = client.post(
                    "/v1/chat/completions",
                    headers={
                        **_auth_header(gw_tok),
                        "X-User-Id": "spoofed-admin",
                        "X-PB-Role": "admin",
                    },
                    json={
                        "model": "qa-coder",
                        "messages": [
                            {"role": "user", "content": "Explain binary search complexity."}
                        ],
                    },
                )
                assert r_chat.status_code == 200, r_chat.text
                assert r_chat.json()["model"] == "qa-coder"
                assert "x-lmstudio-version" not in {k.lower() for k in r_chat.headers.keys()}
                assert mock_srv.request_count == 1
                fwd = mock_srv.recorded_requests[0]
                assert fwd["json"]["model"] == "qwen3-coder-30b-a3b-mlx"
                assert "x-user-id" not in fwd["headers"]
                assert "x-pb-role" not in fwd["headers"]

                r_logs = client.get(
                    "/admin/gateway/audit-logs",
                    headers=_auth_header(admin_tok),
                    params={"project_id": "proj_alpha"},
                )
                assert r_logs.status_code == 200
                assert r_logs.json()["total"] >= 1

    def test_dlp_passes_clean_technical_text(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        clean_text = (
            "Configure POSTGRES_PASSWORD=${DB_PASSWORD} in docker-compose.yml and "
            "connect via https://internal.example.local/api/v1/health."
        )
        assert dlp.scan_blocking_secrets(clean_text, block_db_passwords=True, block_jwt_tokens=True) == []
        masked, rules = dlp.mask_text(clean_text)
        assert masked == clean_text
        assert rules == []

    def test_admin_gateway_upstream_model_policy_crud_and_audit_logs(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with MockLMStudioServer() as mock_srv:
            with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
                seed_account("admin", role_preset="admin")
                admin_sess = login_session(client, "admin")
                admin_tok = rotate_admin_token(client, admin_sess)
                hdrs = _auth_header(admin_tok)

                _setup_mock_upstream_and_alias(client, admin_tok, mock_srv, upstream_id="up-1", alias_id="m-1")

                r_ups = client.get("/admin/gateway/upstreams", headers=hdrs)
                assert r_ups.status_code == 200
                up_item = r_ups.json()["upstreams"][0]
                assert up_item["api_key"] != "upstream-local-secret-value"
                assert up_item["has_api_key"] is True

                r_patch_up = client.patch(
                    "/admin/gateway/upstreams/up-1",
                    headers=hdrs,
                    json={"display_name": "Updated Local"},
                )
                assert r_patch_up.status_code == 200
                assert r_patch_up.json()["upstream"]["display_name"] == "Updated Local"

                r_patch_m = client.patch(
                    "/admin/gateway/models/m-1",
                    headers=hdrs,
                    json={"display_name": "Updated Alias"},
                )
                assert r_patch_m.status_code == 200
                assert r_patch_m.json()["model"]["display_name"] == "Updated Alias"

                r_pol = client.get("/admin/gateway/project-policies/proj_alpha", headers=hdrs)
                assert r_pol.status_code == 200
                assert r_pol.json()["policy"]["configured"] is True

                # Cannot delete upstream while enabled model references it without force=true
                assert client.delete("/admin/gateway/upstreams/up-1", headers=hdrs).status_code == 409
                assert client.delete("/admin/gateway/models/m-1", headers=hdrs).status_code == 200
                assert client.delete("/admin/gateway/upstreams/up-1", headers=hdrs).status_code == 200

    def test_gateway_v1_rejects_unauth_revoked_malformed_bearer(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("gw_u", role_preset="developer", allowed_projects="proj_alpha")
            gw_tok, _rt = _issue_gateway_token("gw_u", project_id="proj_alpha")
            sess_tok = login_session(client, "gw_u")
            oauth_service.revoke_token(gw_tok)

            bad_headers_list = [
                {},
                {"Authorization": "Basic dXNlcjpwYXNz"},
                {"Authorization": "Bearer"},
                {"Authorization": "Bearer pb_gw_invalid_unknown_token_value"},
                {"Authorization": f"Bearer {gw_tok}"},
                {"Cookie": f"pb_session={sess_tok}"},
            ]
            for hdrs in bad_headers_list:
                assert client.get("/v1/models", headers=hdrs).status_code == 401
                assert (
                    client.post(
                        "/v1/chat/completions",
                        headers=hdrs,
                        json={"model": "qa-coder", "messages": [{"role": "user", "content": "hi"}]},
                    ).status_code
                    == 401
                )
                assert (
                    client.post(
                        "/v1/responses",
                        headers=hdrs,
                        json={"model": "qa-coder", "input": "hi"},
                    ).status_code
                    == 401
                )

            assert client.get("/v1/models", params={"token": sess_tok}).status_code == 401

    def test_gateway_responses_authenticated_returns_501_not_500(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("gw_r", role_preset="developer", allowed_projects="proj_alpha")
            gw_tok, _rt = _issue_gateway_token("gw_r", project_id="proj_alpha")
            r = client.post(
                "/v1/responses",
                headers=_auth_header(gw_tok),
                json={"model": "qa-coder", "input": "hello"},
            )
            assert r.status_code == 501, r.text
            assert r.json()["error"]["code"] == "not_implemented"

    def test_dlp_adversarial_secret_payloads_blocked_and_redacted(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Dynamically construct synthetic secrets so scanners never flag this test file.
        pem_secret = (
            "-----BEGIN RSA "
            + "PRIVATE KEY-----\n"
            + "MIIEowIBAAKCAQEA0123456789ABCDEF0123456789ABCDEF\n"
            + "-----END RSA "
            + "PRIVATE KEY-----"
        )
        openai_secret = "sk-" + "proj-" + ("A1b2C3d4" * 4)
        aws_secret = "AKIA" + "IOSFODNN7EXAMPLE"
        gh_secret = "ghp_" + ("1a2B3c4D5e" * 4)
        jwt_hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode()
        jwt_pld = base64.urlsafe_b64encode(b'{"sub":"alice","role":"admin"}').rstrip(b"=").decode()
        jwt_secret = f"{jwt_hdr}.{jwt_pld}.{'s' * 24}"

        expected_rules = [
            (pem_secret, "pem-private-key"),
            (openai_secret, "provider-sk-key"),
            (aws_secret, "aws-access-key"),
            (gh_secret, "github-token"),
            (jwt_secret, "jwt-token"),
        ]
        for payload, rule_id in expected_rules:
            hits = dlp.scan_blocking_secrets(payload, block_jwt_tokens=True)
            assert rule_id in hits, f"Expected DLP rule {rule_id} to block payload; got {hits}"
            masked, mask_rules = dlp.mask_text(payload)
            assert rule_id in mask_rules
            assert payload not in masked

        # End-to-end gateway blocking without forwarding to mock upstream
        with MockLMStudioServer() as mock_srv:
            with make_ges_client(monkeypatch, tmp_path, local_only=True, block_secrets=True) as (
                client,
                _env,
            ):
                seed_account("admin", role_preset="admin")
                admin_sess = login_session(client, "admin")
                admin_tok = rotate_admin_token(client, admin_sess)
                seed_account("dlp_dev", role_preset="developer", allowed_projects="proj_alpha")
                _setup_mock_upstream_and_alias(
                    client,
                    admin_tok,
                    mock_srv,
                    block_secrets=True,
                    block_jwt_tokens=True,
                )
                gw_tok, _rt = _issue_gateway_token("dlp_dev", project_id="proj_alpha")

                for payload, rule_id in expected_rules:
                    r = client.post(
                        "/v1/chat/completions",
                        headers=_auth_header(gw_tok),
                        json={
                            "model": "qa-coder",
                            "messages": [{"role": "user", "content": f"debug this: {payload}"}],
                        },
                    )
                    assert r.status_code == 400, f"DLP failed to block {rule_id}: {r.status_code} {r.text}"
                    err = r.json()["error"]
                    assert rule_id in (err.get("rules") or []), err
                assert mock_srv.request_count == 0

    @pytest.mark.parametrize(
        "evil_url",
        [
            "http://169.254.169.254/latest/meta-data/",
            "file:///etc/passwd",
            "gopher://127.0.0.1:6379/",
            "https://api.openai.com/v1",
        ],
    )
    def test_ssrf_and_odc_local_only_url_guards(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, evil_url: str
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            with pytest.raises(validators.UpstreamURLValidationError):
                validators.validate_internal_upstream_url(
                    evil_url, local_only=True, resolve_dns=True
                )

            if not evil_url.startswith("https://api.openai.com"):
                with pytest.raises(HTTPException) as exc_info:
                    validate_outbound_url(evil_url)
                assert exc_info.value.status_code == 400

            seed_account("admin", role_preset="admin")
            admin_sess = login_session(client, "admin")
            admin_tok = rotate_admin_token(client, admin_sess)

            r = client.post(
                "/admin/gateway/upstreams",
                headers=_auth_header(admin_tok),
                json={
                    "upstream_id": "evil-up",
                    "display_name": "Evil",
                    "base_url": evil_url,
                },
            )
            assert r.status_code == 400, f"SSRF URL accepted: {evil_url} -> {r.status_code}"

    @pytest.mark.parametrize("role_preset", ["pm", "qc", "developer", "client"])
    def test_non_admin_roles_blocked_from_admin_gateway(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, role_preset: str
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            acct = seed_account(
                f"user_{role_preset}", role_preset=role_preset, allowed_projects="proj_alpha"
            )
            hdrs = _auth_header(acct["token"])
            for path in (
                "/admin/gateway/upstreams",
                "/admin/gateway/models",
                "/admin/gateway/audit-logs",
                "/admin/gateway/settings",
            ):
                r = client.get(path, headers=hdrs)
                assert r.status_code == 403, f"{role_preset} GET {path} -> {r.status_code}"

    def test_default_seed_token_blocked_on_admin_gateway_under_local_only(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("admin", role_preset="admin")
            r = client.get("/admin/gateway/upstreams", headers=_auth_header("pb_tok_admin"))
            assert r.status_code == 403


# ===========================================================================
# Subsystem 12 — Workflow Studio (DAG Engine, Approvals, Leases, Expression Sandbox)
# ===========================================================================


class TestSubsystem12WorkflowStudio:
    """Deep happy, DAG validation, expression RCE, approval state & IDOR tests."""

    def test_workflow_dag_lifecycle_validate_run_approval_gate_audit_and_artifact(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            get_client_hub().reset()
            get_workflow_engine().reset()
            seed_account("admin", role_preset="admin")
            admin_sess = login_session(client, "admin")
            admin_tok = rotate_admin_token(client, admin_sess)
            hdrs = _auth_header(admin_tok)

            dag = {
                "nodes": [
                    {"node_id": "start", "node_type": "trigger", "label": "Start"},
                    {
                        "node_id": "gate",
                        "node_type": "approval",
                        "capability_id": "gate.human_approval",
                        "input": {"summary": "{{trigger.input.reason}}"},
                    },
                    {"node_id": "finish", "node_type": "sink", "label": "Done"},
                ],
                "edges": [
                    {"from": "start", "to": "gate"},
                    {"from": "gate", "to": "finish"},
                ],
            }
            r_wf = client.post(
                "/workflows",
                headers=hdrs,
                json={
                    "project_id": "proj_wf",
                    "name": "Gated Release Pipeline",
                    "dag": dag,
                },
            )
            assert r_wf.status_code == 201, r_wf.text
            wf_id = r_wf.json()["workflow_id"]

            r_vers = client.get(
                f"/workflows/{wf_id}/versions",
                headers=hdrs,
                params={"project_id": "proj_wf"},
            )
            assert r_vers.status_code == 200
            assert len(r_vers.json()["versions"]) == 1

            r_run = client.post(
                f"/workflows/{wf_id}/runs",
                headers=hdrs,
                json={"project_id": "proj_wf", "trigger_input": {"reason": "QA sign-off"}},
            )
            assert r_run.status_code == 202, r_run.text
            run_id = r_run.json()["run_id"]

            def _has_pending() -> bool:
                resp = client.get(
                    "/workflows/approvals",
                    headers=hdrs,
                    params={"project_id": "proj_wf", "status": "pending"},
                )
                return resp.status_code == 200 and len(resp.json()["approvals"]) == 1

            assert _wait_for_condition(_has_pending, timeout=5.0), "Run did not pause at approval gate"
            approvals = client.get(
                "/workflows/approvals",
                headers=hdrs,
                params={"project_id": "proj_wf", "status": "pending"},
            ).json()["approvals"]
            approval_id = approvals[0]["approval_id"]
            step_run_id = approvals[0]["step_run_id"]

            r_dec = client.post(
                f"/workflows/approvals/{approval_id}/decide",
                headers=hdrs,
                json={"decision": "approved", "comment": "Looks good"},
            )
            assert r_dec.status_code == 200, r_dec.text

            def _run_done() -> bool:
                resp = client.get(f"/workflows/runs/{run_id}", headers=hdrs)
                return resp.status_code == 200 and resp.json()["run"]["status"] == "done"

            assert _wait_for_condition(_run_done, timeout=5.0), "Run did not reach done after approval"

            # Artifact store + download with nosniff & attachment
            art = wf_artifacts.store_artifact(
                project_id="proj_wf",
                run_id=run_id,
                step_run_id=step_run_id,
                filename="proof.png",
                data=_VALID_PNG_BYTES,
                content_type="image/png",
            )
            r_art = client.get(
                f"/workflows/artifacts/{art['artifact_id']}",
                headers=hdrs,
                params={"project_id": "proj_wf"},
            )
            assert r_art.status_code == 200, r_art.text
            assert r_art.content == _VALID_PNG_BYTES
            assert r_art.headers.get("x-content-type-options") == "nosniff"
            assert "attachment" in (r_art.headers.get("content-disposition") or "").lower()

            r_audit = client.get(
                "/workflows/audit-logs",
                headers=hdrs,
                params={"project_id": "proj_wf"},
            )
            assert r_audit.status_code == 200
            events = {entry["event_type"] for entry in r_audit.json()["logs"]}
            assert "approval.requested" in events
            assert "approval.approved" in events

    def test_cyclic_dag_and_self_loop_rejected(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))
            hdrs = _auth_header(admin_tok)

            two_cycle = {
                "nodes": [
                    {"node_id": "A", "node_type": "sink"},
                    {"node_id": "B", "node_type": "sink"},
                ],
                "edges": [{"from": "A", "to": "B"}, {"from": "B", "to": "A"}],
            }
            self_loop = {
                "nodes": [{"node_id": "A", "node_type": "sink"}],
                "edges": [{"from": "A", "to": "A"}],
            }
            for bad_dag in (two_cycle, self_loop):
                r = client.post(
                    "/workflows",
                    headers=hdrs,
                    json={"project_id": "proj_wf", "name": "Cyclic", "dag": bad_dag},
                )
                assert r.status_code in (400, 422), r.text

    def test_invalid_dag_dangling_edge_unknown_type_and_missing_start(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))
            hdrs = _auth_header(admin_tok)

            bad_dags = [
                (
                    "dangling_edge",
                    {
                        "nodes": [{"node_id": "start", "node_type": "trigger"}],
                        "edges": [{"from": "start", "to": "nonexistent"}],
                    },
                ),
                (
                    "unknown_node_type",
                    {
                        "nodes": [{"node_id": "bad", "node_type": "exec_shell"}],
                        "edges": [],
                    },
                ),
                ("empty_nodes", {"nodes": [], "edges": []}),
                (
                    "missing_start_trigger",
                    {
                        "nodes": [{"node_id": "only_sink", "node_type": "sink"}],
                        "edges": [],
                    },
                ),
            ]
            accepted: List[str] = []
            for label, dag in bad_dags:
                r = client.post(
                    "/workflows",
                    headers=hdrs,
                    json={"project_id": "proj_wf", "name": label, "dag": dag},
                )
                if r.status_code not in (400, 422):
                    accepted.append(f"{label}={r.status_code}")
            assert not accepted, f"Invalid DAG(s) accepted instead of 400/422: {accepted}"

    @pytest.mark.parametrize(
        "evil_expr",
        [
            "__import__('os').system('id')",
            "eval('1+1')",
            "().__class__.__base__.__subclasses__()",
            "open('/etc/passwd')",
            "steps.a.__globals__",
            "(" * 12 + "trigger.input.x" + ")" * 12,
            "trigger.input.a == '" + ("x" * 600) + "'",
        ],
    )
    def test_expression_sandbox_adversarial_rce_rejected(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        evil_expr: str,
    ) -> None:
        with pytest.raises(wf_expr.UnsafeExpressionError):
            wf_expr.validate_condition(evil_expr)
        with pytest.raises(wf_expr.UnsafeExpressionError):
            wf_expr.evaluate_condition(evil_expr, {"trigger": {"input": {"x": 1}}, "steps": {}})
        with pytest.raises(wf_expr.UnsafeExpressionError):
            wf_expr.validate_template("{{" + evil_expr + "}}")

        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))
            r = client.post(
                "/workflows",
                headers=_auth_header(admin_tok),
                json={
                    "project_id": "proj_wf",
                    "name": "Evil Expr DAG",
                    "dag": {
                        "nodes": [
                            {"node_id": "start", "node_type": "trigger"},
                            {
                                "node_id": "cond",
                                "node_type": "condition",
                                "config": {"expr": evil_expr},
                            },
                        ],
                        "edges": [{"from": "start", "to": "cond"}],
                    },
                },
            )
            assert r.status_code in (400, 422), (
                f"Unsafe expr accepted via POST /workflows: {evil_expr!r} -> {r.status_code}"
            )

    def test_double_approve_and_reject_after_decision_returns_409(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            get_workflow_engine().reset()
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))
            hdrs = _auth_header(admin_tok)

            r_wf = client.post(
                "/workflows",
                headers=hdrs,
                json={
                    "project_id": "proj_wf",
                    "name": "Double Approve Check",
                    "dag": {
                        "nodes": [
                            {"node_id": "start", "node_type": "trigger"},
                            {"node_id": "gate", "node_type": "approval", "input": {"summary": "Check"}},
                        ],
                        "edges": [{"from": "start", "to": "gate"}],
                    },
                },
            )
            wf_id = r_wf.json()["workflow_id"]
            client.post(f"/workflows/{wf_id}/runs", headers=hdrs, json={"project_id": "proj_wf"})

            assert _wait_for_condition(
                lambda: len(
                    client.get("/workflows/approvals", headers=hdrs, params={"project_id": "proj_wf", "status": "pending"}).json()["approvals"]
                )
                == 1
            )
            approval_id = client.get(
                "/workflows/approvals",
                headers=hdrs,
                params={"project_id": "proj_wf", "status": "pending"},
            ).json()["approvals"][0]["approval_id"]

            # Reject with empty comment -> 400
            r_empty_rej = client.post(
                f"/workflows/approvals/{approval_id}/decide",
                headers=hdrs,
                json={"decision": "rejected", "comment": "   "},
            )
            assert r_empty_rej.status_code == 400

            assert (
                client.post(
                    f"/workflows/approvals/{approval_id}/decide",
                    headers=hdrs,
                    json={"decision": "approved", "comment": "first"},
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/workflows/approvals/{approval_id}/decide",
                    headers=hdrs,
                    json={"decision": "approved", "comment": "second"},
                ).status_code
                == 409
            )
            assert (
                client.post(
                    f"/workflows/approvals/{approval_id}/decide",
                    headers=hdrs,
                    json={"decision": "rejected", "comment": "too late"},
                ).status_code
                == 409
            )

    def test_workflow_cross_project_idor_blocked(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            get_workflow_engine().reset()
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))
            user_a = seed_account("user_a", role_preset="pm", allowed_projects="proj_a")

            r_wf = client.post(
                "/workflows",
                headers=_auth_header(admin_tok),
                json={
                    "project_id": "proj_b",
                    "name": "Secret B WF",
                    "dag": {
                        "nodes": [
                            {"node_id": "start", "node_type": "trigger"},
                            {"node_id": "gate", "node_type": "approval", "input": {"summary": "B"}},
                        ],
                        "edges": [{"from": "start", "to": "gate"}],
                    },
                },
            )
            wf_b = r_wf.json()["workflow_id"]
            r_run = client.post(
                f"/workflows/{wf_b}/runs",
                headers=_auth_header(admin_tok),
                json={"project_id": "proj_b"},
            )
            run_b = r_run.json()["run_id"]
            step_b = r_run.json()["steps"][0]["step_run_id"]
            art_b = wf_artifacts.store_artifact(
                project_id="proj_b",
                run_id=run_b,
                step_run_id=step_b,
                filename="b.png",
                data=_VALID_PNG_BYTES,
                content_type="image/png",
            )

            hdrs_a = _auth_header(user_a["token"])
            assert client.get(f"/workflows/{wf_b}", headers=hdrs_a, params={"project_id": "proj_b"}).status_code in (403, 404)
            assert client.get(f"/workflows/{wf_b}", headers=hdrs_a, params={"project_id": "proj_a"}).status_code in (403, 404)
            assert client.get(f"/workflows/runs/{run_b}", headers=hdrs_a).status_code in (403, 404)
            assert client.post(f"/workflows/runs/{run_b}/kill", headers=hdrs_a).status_code in (403, 404)
            assert client.get(f"/workflows/artifacts/{art_b['artifact_id']}", headers=hdrs_a, params={"project_id": "proj_b"}).status_code in (403, 404)
            assert client.get(f"/workflows/artifacts/{art_b['artifact_id']}", headers=hdrs_a, params={"project_id": "proj_a"}).status_code in (403, 404)

    @pytest.mark.parametrize("role_kind", ["client", "auditor", "trainee", "kb_reader", "doc_reader"])
    def test_restricted_roles_cannot_create_run_or_kill_workflows(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, role_kind: str
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            get_workflow_engine().reset()
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))

            r_wf = client.post(
                "/workflows",
                headers=_auth_header(admin_tok),
                json={
                    "project_id": "proj_a",
                    "name": "Operator WF",
                    "dag": {
                        "nodes": [
                            {"node_id": "start", "node_type": "trigger"},
                            {"node_id": "gate", "node_type": "approval", "input": {"summary": "wait"}},
                        ],
                        "edges": [{"from": "start", "to": "gate"}],
                    },
                },
            )
            wf_id = r_wf.json()["workflow_id"]
            run_id = client.post(
                f"/workflows/{wf_id}/runs",
                headers=_auth_header(admin_tok),
                json={"project_id": "proj_a"},
            ).json()["run_id"]

            if role_kind in ("kb_reader", "doc_reader"):
                acct = seed_account(f"wf_{role_kind}", role_preset="developer", allowed_projects="proj_a")
                client.put(
                    f"/pm/team/projects/proj_a/memberships/wf_{role_kind}",
                    headers=_auth_header(admin_tok),
                    json={"membership_role": role_kind},
                )
            else:
                acct = seed_account(f"wf_{role_kind}", role_preset=role_kind, allowed_projects="proj_a")

            hdrs = _auth_header(acct["token"])
            assert (
                client.post(
                    "/workflows",
                    headers=hdrs,
                    json={
                        "project_id": "proj_a",
                        "name": "Denied",
                        "dag": {"nodes": [{"node_id": "s", "node_type": "trigger"}], "edges": []},
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/workflows/{wf_id}/runs",
                    headers=hdrs,
                    json={"project_id": "proj_a"},
                ).status_code
                == 403
            )
            assert client.post(f"/workflows/runs/{run_id}/kill", headers=hdrs).status_code == 403


# ===========================================================================
# Subsystem 13 — M8 v2 Hindsight Self-Learning, Client Portal & Onboarding Hub
# ===========================================================================


class TestSubsystem13LearningPortalOnboarding:
    """Deep happy, portal:only cross-system sweep, sign-off IDOR, RBAC & read-only tests."""

    def test_learning_feedback_review_rule_rating_and_pitfalls_page(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))
            dev = seed_account("fb_dev", role_preset="developer", allowed_projects="proj_learn")
            ba = seed_account("fb_ba", role_preset="ba", allowed_projects="proj_learn")

            r_fb = client.post(
                "/learning/feedback",
                headers=_auth_header(dev["token"]),
                json={
                    "project_id": "proj_learn",
                    "source_surface": "copilot",
                    "feedback_type": "wrong_fact",
                    "user_correction_text": "Tax rate for EU orders is 20% VAT.",
                    "rationale": "Verified with finance spec v2.",
                    "visibility": "client_visible",
                },
            )
            assert r_fb.status_code == 200, r_fb.text
            fb_id = r_fb.json()["feedback"]["id"]

            r_rev = client.post(
                f"/learning/feedback/{fb_id}/review",
                headers=_auth_header(admin_tok),
                json={
                    "project_id": "proj_learn",
                    "decision": "approve",
                    "visibility": "client_visible",
                },
            )
            assert r_rev.status_code == 200, r_rev.text

            r_rules = client.get(
                "/learning/rules",
                headers=_auth_header(dev["token"]),
                params={"project_id": "proj_learn"},
            )
            assert r_rules.status_code == 200, r_rules.text
            rules = r_rules.json()["rules"]
            assert len(rules) >= 1
            rule_id = rules[0]["id"]

            # Helpful vote by dev + flagged_wrong vote by ba
            r_up = client.post(
                f"/learning/rules/{rule_id}/rate",
                headers=_auth_header(dev["token"]),
                json={"project_id": "proj_learn", "outcome": "helpful"},
            )
            assert r_up.status_code == 200, r_up.text
            r_dn = client.post(
                f"/learning/rules/{rule_id}/rate",
                headers=_auth_header(ba["token"]),
                json={"project_id": "proj_learn", "outcome": "flagged_wrong"},
            )
            assert r_dn.status_code == 200, r_dn.text

            r_pit = client.get(
                "/learning/pitfalls-page",
                headers=_auth_header(dev["token"]),
                params={"project_id": "proj_learn"},
            )
            assert r_pit.status_code == 200, r_pit.text

    def test_portal_summary_client_signoff_and_release_pack_zip(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            cl = seed_account("portal_client", role_preset="client", allowed_projects="proj_portal")
            cyc = qc_uat.create_uat_cycle(
                "proj_portal",
                "UAT Cycle 1",
                release_tag="v1.0.0",
                cycle_type="uat",
                actor_username="qc_lead",
            )
            qc_uat.signoff_uat_cycle(
                "proj_portal",
                cyc["id"],
                actor_username="qc_lead",
                decision="signed_off",
                force_override=True,
                notes="Ready for client UAT",
            )

            hdrs = _auth_header(cl["token"])
            r_sum = client.get(
                "/portal/summary",
                headers=hdrs,
                params={"project_id": "proj_portal", "release_tag": "v1.0.0"},
            )
            assert r_sum.status_code == 200, r_sum.text
            assert r_sum.json()["project_id"] == "proj_portal"

            r_so = client.post(
                f"/portal/uat/cycles/{cyc['id']}/client-signoff",
                headers=hdrs,
                json={
                    "project_id": "proj_portal",
                    "decision": "approved",
                    "notes": "Accepted for launch",
                },
            )
            assert r_so.status_code == 200, r_so.text
            assert r_so.json()["client_signoff_status"] == "approved"

            r_zip = client.get(
                "/portal/release-pack.zip",
                headers=hdrs,
                params={"project_id": "proj_portal", "release_tag": "v1.0.0"},
            )
            assert r_zip.status_code == 200, r_zip.text
            assert r_zip.headers.get("x-content-type-options") == "nosniff"
            with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
                names = set(zf.namelist())
                assert "README_EXECUTIVE_SUMMARY.md" in names
                assert "RELEASE_NOTES.md" in names
                assert "UAT_SIGNOFF_SUMMARY.json" in names

    def test_onboarding_kit_and_handover_pack_happy(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            dev = seed_account("onb_dev", role_preset="developer", allowed_projects="proj_a")
            hdrs = _auth_header(dev["token"])

            r_kit = client.get(
                "/pm/projects/proj_a/onboarding-kit",
                headers=hdrs,
                params={"include_token": "true", "client_type": "cli"},
            )
            assert r_kit.status_code == 200, r_kit.text
            assert "no-store" in (r_kit.headers.get("cache-control") or "").lower()
            assert "issued_key" in r_kit.json()

            r_pack = client.get(
                "/pm/projects/proj_a/handover-pack",
                headers=hdrs,
                params={"role": "developer"},
            )
            assert r_pack.status_code == 200, r_pack.text
            assert "no-store" in (r_pack.headers.get("cache-control") or "").lower()

    def test_client_portal_only_cross_system_403_sweep(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Verify portal:only client gets 403 across ALL internal subsystems and leaks zero internal items."""
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env=_base_wf_extra_env(tmp_path),
        ) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))
            cl = seed_account("sweep_client", role_preset="client", allowed_projects="proj_a")
            dev = seed_account("sweep_dev", role_preset="developer", allowed_projects="proj_a")

            # Seed an internal rule so we confirm GET /learning/rules never leaks internal entries to client
            fb = learning_engine.submit_feedback(
                "proj_a",
                source_surface="copilot",
                feedback_type="domain_rule",
                user_correction_text="INTERNAL-SECRET-RULE-XYZ",
                submitted_by_username="sweep_dev",
                visibility="internal",
            )
            # Ensure rule exists via admin approval
            client.post(
                f"/learning/feedback/{fb['id']}/review",
                headers=_auth_header(admin_tok),
                json={"project_id": "proj_a", "decision": "approve", "visibility": "internal"},
            )

            hdrs = _auth_header(cl["token"])
            forbidden_gets = [
                "/auth/accounts",
                "/admin/gateway/upstreams",
                "/pm/team/users",
                "/ba/requirements?project_id=proj_a",
                "/qa/comparisons?project_id=proj_a",
                "/translate/glossary?project_id=proj_a",
                "/templates?project_id=proj_a",
                "/workflows?project_id=proj_a",
                "/workflows/templates?project_id=proj_a",
                "/learning/attribution?project_id=proj_a",
                "/learning/episodes?project_id=proj_a",
                "/learning/observations?project_id=proj_a",
                "/pm/projects/proj_a/onboarding-kit",
                "/pm/projects/proj_a/handover-pack",
            ]
            for path in forbidden_gets:
                r = client.get(path, headers=hdrs)
                assert r.status_code == 403, f"client GET {path} expected 403, got {r.status_code}"

            # Client cannot mutate documents or approve/revoke learning rules
            assert (
                client.post(
                    f"/learning/feedback/{fb['id']}/review",
                    headers=hdrs,
                    json={"project_id": "proj_a", "decision": "approve"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/learning/rules/fake_rule/revoke",
                    headers=hdrs,
                    json={"project_id": "proj_a", "reason": "nope"},
                ).status_code
                == 403
            )
            assert (
                client.get(
                    "/sources/documents?project_id=proj_a",
                    headers=hdrs,
                ).status_code
                in (200, 403)
            )
            # If /learning/rules is allowed for portal clients, internal rules MUST be filtered out
            r_rules = client.get("/learning/rules?project_id=proj_a", headers=hdrs)
            assert r_rules.status_code in (200, 403)
            if r_rules.status_code == 200:
                assert "INTERNAL-SECRET-RULE-XYZ" not in r_rules.text

            # Also verify client cannot access /sources/documents for a foreign project
            assert (
                client.get("/sources/documents?project_id=proj_b", headers=hdrs).status_code == 403
            )
            # Suppress unused variable warning
            assert dev["username"] == "sweep_dev"

    def test_client_signoff_foreign_project_uat_cycle_denied(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            cl_a = seed_account("cl_alpha", role_preset="client", allowed_projects="proj_a")
            cyc_b = qc_uat.create_uat_cycle(
                "proj_b",
                "Foreign UAT Cycle",
                release_tag="v2.0.0",
                cycle_type="uat",
                actor_username="qc_b",
            )
            hdrs = _auth_header(cl_a["token"])
            # Targeting foreign project_id explicitly -> 403
            r_for = client.post(
                f"/portal/uat/cycles/{cyc_b['id']}/client-signoff",
                headers=hdrs,
                json={"project_id": "proj_b", "decision": "approved"},
            )
            assert r_for.status_code == 403
            # Spoofing own project_id with foreign cycle_id -> 404
            r_spoof = client.post(
                f"/portal/uat/cycles/{cyc_b['id']}/client-signoff",
                headers=hdrs,
                json={"project_id": "proj_a", "decision": "approved"},
            )
            assert r_spoof.status_code == 404

    def test_learning_invalid_rating_empty_fields_nonexistent_rule_and_rbac(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("admin", role_preset="admin")
            admin_tok = rotate_admin_token(client, login_session(client, "admin"))
            dev = seed_account("lr_dev", role_preset="developer", allowed_projects="proj_l")
            ba = seed_account("lr_ba", role_preset="ba", allowed_projects="proj_l")
            trainee = seed_account("lr_trainee", role_preset="trainee", allowed_projects="proj_l")
            auditor = seed_account("lr_auditor", role_preset="auditor", allowed_projects="proj_l")

            # Empty user_correction_text -> 400
            r_empty = client.post(
                "/learning/feedback",
                headers=_auth_header(dev["token"]),
                json={
                    "project_id": "proj_l",
                    "source_surface": "copilot",
                    "feedback_type": "wrong_fact",
                    "user_correction_text": "   ",
                    "rationale": "",
                },
            )
            assert r_empty.status_code == 400

            # Submit valid feedback & test self-approval blocked
            r_fb = client.post(
                "/learning/feedback",
                headers=_auth_header(ba["token"]),
                json={
                    "project_id": "proj_l",
                    "source_surface": "copilot",
                    "feedback_type": "wrong_fact",
                    "user_correction_text": "Rule body here.",
                    "rationale": "Doc evidence",
                },
            )
            assert r_fb.status_code == 200
            fb_id = r_fb.json()["feedback"]["id"]

            assert (
                client.post(
                    f"/learning/feedback/{fb_id}/review",
                    headers=_auth_header(ba["token"]),
                    json={"project_id": "proj_l", "decision": "approve"},
                ).status_code
                == 403
            )

            # Trainee & auditor cannot approve or revoke
            for restricted in (trainee, auditor):
                r_hdrs = _auth_header(restricted["token"])
                assert (
                    client.post(
                        f"/learning/feedback/{fb_id}/review",
                        headers=r_hdrs,
                        json={"project_id": "proj_l", "decision": "approve"},
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        "/learning/rules/nonexistent_rule/revoke",
                        headers=r_hdrs,
                        json={"project_id": "proj_l", "reason": "bad"},
                    ).status_code
                    == 403
                )

            # Approve via admin, then test invalid rating outcome & empty revoke reason & 404 rule ID
            client.post(
                f"/learning/feedback/{fb_id}/review",
                headers=_auth_header(admin_tok),
                json={"project_id": "proj_l", "decision": "approve"},
            )
            rule_id = client.get(
                "/learning/rules",
                headers=_auth_header(admin_tok),
                params={"project_id": "proj_l"},
            ).json()["rules"][0]["id"]

            assert (
                client.post(
                    f"/learning/rules/{rule_id}/rate",
                    headers=_auth_header(dev["token"]),
                    json={"project_id": "proj_l", "outcome": "thumbs_up"},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/learning/rules/does_not_exist/rate",
                    headers=_auth_header(dev["token"]),
                    json={"project_id": "proj_l", "outcome": "helpful"},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/learning/rules/{rule_id}/revoke",
                    headers=_auth_header(admin_tok),
                    json={"project_id": "proj_l", "reason": "   "},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/learning/rules/does_not_exist/revoke",
                    headers=_auth_header(admin_tok),
                    json={"project_id": "proj_l", "reason": "cleanup"},
                ).status_code
                == 404
            )

    def test_read_only_mode_blocks_mutations(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env={"PB_READ_ONLY": "true"},
        ) as (client, _env):
            cl = seed_account("ro_client", role_preset="client", allowed_projects="proj_ro")
            dev = seed_account("ro_dev", role_preset="developer", allowed_projects="proj_ro")
            cyc = qc_uat.create_uat_cycle(
                "proj_ro",
                "RO UAT Cycle",
                release_tag="v1.0.0",
                cycle_type="uat",
                actor_username="qc_ro",
            )

            assert (
                client.post(
                    f"/portal/uat/cycles/{cyc['id']}/client-signoff",
                    headers=_auth_header(cl["token"]),
                    json={"project_id": "proj_ro", "decision": "approved"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/templates",
                    headers=_auth_header(dev["token"]),
                    json={
                        "project_id": "proj_ro",
                        "template_key": "ro_tpl",
                        "title": "Blocked",
                        "markdown_template": "# Blocked",
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/ba/requirements",
                    headers=_auth_header(dev["token"]),
                    json={"project_id": "proj_ro", "title": "Blocked req"},
                ).status_code
                == 403
            )
            r_fb = client.post(
                "/learning/feedback",
                headers=_auth_header(dev["token"]),
                json={
                    "project_id": "proj_ro",
                    "source_surface": "copilot",
                    "feedback_type": "wrong_fact",
                    "user_correction_text": "Should be blocked in read-only mode.",
                },
            )
            assert r_fb.status_code == 403, (
                f"POST /learning/feedback allowed mutation while PB_READ_ONLY=true "
                f"(got {r_fb.status_code}: {r_fb.text})"
            )
