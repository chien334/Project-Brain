"""GES ODC Gateway & Hierarchical IAM Stage 4 Test Suite (GES-40).

Covers spec INV-01, INV-02, INV-03, INV-04, INV-05, and INV-12 with positive
and negative regression tests. Every test names its invariant in its ID.

Strictly read-only against production code; isolated SQLite Master DBs only.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import uuid
from typing import Any, Dict, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context
from projectbrain.gateway import presets as gateway_presets
from projectbrain.gateway.oauth_service import issue_gateway_key
from projectbrain.gateway.presets import ODC_ROLE_PRESETS
from projectbrain.server.routes import auth as auth_routes

from ges_helpers import (
    login_session,
    make_ges_client,
    make_pkce_pair,
    rotate_admin_token,
    seed_account,
)

ADMIN_PW = "AdminPass!1234"
USER_PW = "Password!1234"
PROJECT_ID = "ges-alpha"
FOREIGN_PROJECT_ID = "ges-foreign"

PM_ASSIGNABLE_NAMES = ("tech_lead", "ba", "developer", "qc", "trainee")
ADMIN_ONLY_NAMES = ("admin", "pm", "auditor", "client")

EXPECTED_OPERATOR_PRESETS: Dict[str, Dict[str, Any]] = {
    "admin": {
        "base_role": "admin",
        "capabilities": (
            "doc:write",
            "doc:approve",
            "doc:baseline",
            "doc:comment",
            "req:write",
            "rtm:export",
            "copilot:publish",
            "code:sync",
            "kb:build",
            "graph:build",
            "qa:run",
            "qa:etl",
            "qa:oracle",
            "qa:rca",
            "uat:write",
            "uat:signoff",
            "release:gate",
            "release:waive",
            "adr:approve",
            "contract:approve",
            "learning:approve",
            "learning:submit_feedback",
            "tracker:sync",
            "tracker:push",
            "export:download",
            "iam:admin",
            "iam:manage_team",
            "gateway:admin",
            "audit:read_global",
            "audit:read",
            "dlp:read",
            "usage:read",
            "iam:read",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "workflow:manage_clients",
            "workflow:approve_high_risk",
            "docs:import_server",
            "docs:manage_folders",
        ),
        "default_route": "/app/overview",
        "allowed_tools": "*",
        "llm_enabled": True,
        "creatable_by": ("admin",),
    },
    "pm": {
        "base_role": "collaborator",
        "capabilities": (
            "doc:write",
            "doc:approve",
            "doc:baseline",
            "doc:comment",
            "release:gate",
            "release:waive",
            "learning:approve",
            "learning:submit_feedback",
            "uat:signoff",
            "tracker:sync",
            "graph:build",
            "export:download",
            "iam:manage_team",
            "audit:read_project",
            "dlp:read_project",
            "usage:read_project",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "workflow:manage_clients",
            "workflow:approve_high_risk",
            "docs:import_server",
            "docs:manage_folders",
        ),
        "default_route": "/app/pm/release-gate",
        "allowed_tools": "*",
        "llm_enabled": True,
        "creatable_by": ("admin",),
    },
    "tech_lead": {
        "base_role": "collaborator",
        "capabilities": (
            "doc:write",
            "doc:approve",
            "doc:baseline",
            "doc:comment",
            "adr:approve",
            "contract:approve",
            "release:waive",
            "learning:approve",
            "learning:submit_feedback",
            "code:sync",
            "graph:build",
            "export:download",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "docs:import_server",
            "docs:manage_folders",
        ),
        "default_route": "/app/docs?view=approvals",
        "allowed_tools": "*",
        "llm_enabled": True,
        "creatable_by": ("admin", "pm"),
    },
    "ba": {
        "base_role": "collaborator",
        "capabilities": (
            "doc:write",
            "doc:approve",
            "doc:baseline",
            "doc:comment",
            "req:write",
            "rtm:export",
            "copilot:publish",
            "learning:approve",
            "learning:submit_feedback",
            "export:download",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "docs:import_server",
            "docs:manage_folders",
        ),
        "default_route": "/app/ba/requirements",
        "allowed_tools": "*",
        "llm_enabled": True,
        "creatable_by": ("admin", "pm"),
    },
    "developer": {
        "base_role": "collaborator",
        "capabilities": (
            "doc:write",
            "doc:comment",
            "code:sync",
            "kb:build",
            "qa:run",
            "export:download",
            "learning:submit_feedback",
            "onboarding:read",
            "copilot:ask",
        ),
        "default_route": "/app/overview",
        "allowed_tools": "*",
        "llm_enabled": True,
        "creatable_by": ("admin", "pm"),
    },
    "qc": {
        "base_role": "collaborator",
        "capabilities": (
            "doc:write",
            "doc:comment",
            "qa:etl",
            "qa:oracle",
            "qa:rca",
            "qa:run",
            "uat:write",
            "uat:signoff",
            "tracker:push",
            "export:download",
            "learning:submit_feedback",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "docs:import_server",
            "docs:manage_folders",
        ),
        "default_route": "/app/qa/workbench",
        "allowed_tools": "*",
        "llm_enabled": True,
        "creatable_by": ("admin", "pm"),
    },
    "trainee": {
        "base_role": "reader",
        "capabilities": (
            "doc:read_approved",
            "onboarding:read",
            "copilot:ask",
        ),
        "default_route": "/app/onboarding",
        "allowed_tools": (
            "memory_search,codegraph_query,graphify_query,"
            "doc_list_accessible,doc_read_approved"
        ),
        "llm_enabled": True,
        "creatable_by": ("admin", "pm"),
    },
    "auditor": {
        "base_role": "reader",
        "capabilities": (
            "audit:read",
            "audit:read_global",
            "dlp:read",
            "usage:read",
            "iam:read",
        ),
        "default_route": "/app/admin/audit",
        "allowed_tools": "__none__",
        "llm_enabled": False,
        "creatable_by": ("admin",),
    },
}


# ---------------------------------------------------------------------------
# Shared Fixtures & Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def ges_client(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Yield ``(TestClient(create_app()), env_info)`` with isolated SQLite env."""
    with make_ges_client(monkeypatch, tmp_path) as (client, env_info):
        yield client, env_info


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _setup_admin(client: TestClient) -> Tuple[str, str]:
    """Seed a password-bearing admin, login, rotate the seed token, return (token, session)."""
    seed_account(
        "admin",
        password=ADMIN_PW,
        role_preset="admin",
        allowed_projects="*",
    )
    session_token = login_session(client, "admin", ADMIN_PW)
    rotated_token = rotate_admin_token(client, session_token)
    return rotated_token, session_token


def _put_policy(
    client: TestClient,
    admin_token: str,
    project_id: str = PROJECT_ID,
    **overrides: Any,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "display_name": f"Policy {project_id}",
        "allow_all_models": False,
        "allowed_models": ["ges-fast"],
        "max_rpm_limit": 30,
        "max_tpm_limit": 100_000,
        "max_daily_token_limit": 1_000_000,
        "project_daily_token_limit": 5_000_000,
        "max_concurrent_requests": 2,
        "max_key_ttl_days": 30,
        "block_secrets": True,
    }
    payload.update(overrides)
    resp = client.put(
        f"/admin/gateway/project-policies/{project_id}",
        json=payload,
        headers=_bearer(admin_token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "success"
    return body["policy"]


def _create_team_user(
    client: TestClient,
    actor_token: str,
    username: str,
    role_preset: str,
    allowed_projects,
    **extra: Any,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "username": username,
        "password": USER_PW,
        "role_preset": role_preset,
        "allowed_projects": list(allowed_projects),
    }
    payload.update(extra)
    resp = client.post(
        "/pm/team/users",
        json=payload,
        headers=_bearer(actor_token),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "success"
    return body["user"]


def _bootstrap_pm(
    client: TestClient,
    *,
    project_id: str = PROJECT_ID,
    pm_username: str = "pm_alpha",
    policy_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    admin_token, admin_session = _setup_admin(client)
    policy = _put_policy(
        client,
        admin_token,
        project_id=project_id,
        **(policy_overrides or {}),
    )
    pm_user = _create_team_user(
        client,
        admin_token,
        pm_username,
        "pm",
        [project_id],
    )
    pm_token = login_session(client, pm_username, USER_PW)
    return {
        "admin_token": admin_token,
        "admin_session": admin_session,
        "pm_user": pm_user,
        "pm_token": pm_token,
        "policy": policy,
        "project_id": project_id,
    }


def _assert_error_code(resp, expected_status: int, expected_code: str) -> None:
    assert resp.status_code == expected_status, resp.text
    # FastAPI HTTPException detail strings from policy violations are prefixed with code.
    detail = str(resp.json().get("detail", ""))
    assert expected_code in detail, f"Expected {expected_code!r} in detail: {detail!r}"


def _seed_draft_document(project_id: str, doc_key: str = "draft_secret_doc") -> None:
    """Seed a draft document row strictly inside the tenant DB for trainee tests."""
    now_ms = int(time.time() * 1000)
    with tenant_context(project_id, "main"):
        ensure_doc_versioning_tables()
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                total_units, status, created_at, source_id, scope, doc_role,
                title, author, created_by_username, change_summary, tags_json,
                folder_path, owner, approval_status, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"dv_{uuid.uuid4().hex}",
                project_id,
                "main",
                doc_key,
                "v1",
                f"{doc_key}.md",
                f"sha_{doc_key}",
                1,
                "draft",
                now_ms,
                "__default__",
                "source",
                "general",
                "Draft Secret Document",
                "admin",
                "admin",
                "draft isolated",
                json.dumps(["document"]),
                "/",
                "admin",
                "draft",
                now_ms,
            ),
        )
        db.commit()


def _seed_oauth_artifacts(
    username: str,
    project_id: str,
    *,
    user_code: str = "ABCD-EFGH",
) -> Dict[str, str]:
    now = int(time.time())
    verifier, challenge = make_pkce_pair()
    refresh_raw = f"pbrt_{secrets.token_urlsafe(32)}"
    refresh_id = f"rt_{secrets.token_hex(8)}"
    family_id = f"fam_{secrets.token_hex(8)}"
    db.execute(
        """
        INSERT INTO oauth_refresh_tokens (
            token_id, token_hash, family_id, parent_id, username, project_id,
            device_id, client_type, expires_at, consumed_at, revoked_at, created_at
        ) VALUES (?, ?, ?, NULL, ?, ?, NULL, 'cli', ?, NULL, NULL, ?)
        """,
        (
            refresh_id,
            _sha256_hex(refresh_raw),
            family_id,
            username,
            project_id,
            now + 3600,
            now,
        ),
    )

    code_raw = f"pbac_{secrets.token_urlsafe(32)}"
    redirect_uri = "http://127.0.0.1:53682/callback"
    db.execute(
        """
        INSERT INTO oauth_codes (
            code_hash, username, client_id, redirect_uri, code_challenge,
            code_challenge_method, device_id, client_type, project_id,
            expires_at, consumed_at, created_at
        ) VALUES (?, ?, 'codevista', ?, ?, 'S256', 'dev-test', 'cli', ?, ?, NULL, ?)
        """,
        (
            _sha256_hex(code_raw),
            username,
            redirect_uri,
            challenge,
            project_id,
            now + 300,
            now,
        ),
    )

    device_raw = f"pbdc_{secrets.token_urlsafe(32)}"
    device_row_id = f"dc_{secrets.token_hex(8)}"
    db.execute(
        """
        INSERT INTO oauth_device_codes (
            id, device_code_hash, user_code, client_id, username, status,
            device_id, client_type, interval_seconds, slow_down_count,
            last_polled_at, decided_at, expires_at, consumed_at, created_at
        ) VALUES (?, ?, ?, 'codevista', ?, 'pending', 'dev-test', 'cli',
                  5, 0, NULL, NULL, ?, NULL, ?)
        """,
        (
            device_row_id,
            _sha256_hex(device_raw),
            user_code,
            username,
            now + 600,
            now,
        ),
    )
    db.commit()
    return {
        "refresh_token": refresh_raw,
        "refresh_id": refresh_id,
        "family_id": family_id,
        "code": code_raw,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
        "device_code": device_raw,
        "device_id": device_row_id,
        "user_code": user_code,
    }


def _seed_all_credentials(
    client: TestClient,
    admin_token: str,
    username: str,
    project_id: str = PROJECT_ID,
    *,
    user_code: str = "ABCD-EFGH",
) -> Dict[str, str]:
    """Seed an active account and one of every credential type (INV-05)."""
    account = seed_account(
        username,
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[project_id],
        managed_by="admin",
    )
    session_token = login_session(client, username, USER_PW)

    pat_resp = client.post(
        f"/pm/team/users/{username}/keys",
        json={"key_type": "pat", "project_id": project_id, "ttl_days": 30},
        headers=_bearer(admin_token),
    )
    assert pat_resp.status_code == 201, pat_resp.text
    pat_token = pat_resp.json()["api_key"]
    assert pat_token.startswith("pb_pat_")

    gw_resp = client.post(
        f"/pm/team/users/{username}/keys",
        json={"key_type": "gw", "project_id": project_id, "ttl_days": 30},
        headers=_bearer(admin_token),
    )
    assert gw_resp.status_code == 201, gw_resp.text
    gateway_token = gw_resp.json()["api_key"]
    assert gateway_token.startswith("pb_gw_")

    oauth = _seed_oauth_artifacts(username, project_id, user_code=user_code)
    return {
        "username": username,
        "primary_token": account["token"],
        "session_token": session_token,
        "pat_token": pat_token,
        "gateway_token": gateway_token,
        **oauth,
    }


def _assert_credentials_work_before_offboard(
    client: TestClient, creds: Dict[str, str]
) -> None:
    for label, token in (
        ("session", creds["session_token"]),
        ("pat", creds["pat_token"]),
        ("primary", creds["primary_token"]),
    ):
        resp = client.get("/auth/me", headers=_bearer(token))
        assert resp.status_code == 200, f"{label} credential should work before offboard: {resp.text}"
    resp = client.get("/v1/models", headers=_bearer(creds["gateway_token"]))
    assert resp.status_code == 200, resp.text


def _assert_db_offboarded(username: str, old_primary_token: str) -> None:
    row = db.fetchone(
        "SELECT status, token, disabled_at, disabled_by, disabled_reason "
        "FROM mcp_accounts WHERE username = ?",
        (username,),
    )
    assert row is not None
    assert row["status"] == "disabled"
    assert str(row["token"]).startswith("__revoked__")
    assert row["token"] != old_primary_token
    assert row["disabled_at"] is not None
    assert row["disabled_by"] is not None

    for table in (
        "auth_sessions",
        "auth_api_keys",
        "oauth_refresh_tokens",
        "gateway_keys",
        "oauth_codes",
        "oauth_device_codes",
    ):
        col = "consumed_at" if table == "oauth_codes" else "revoked_at"
        if table == "oauth_device_codes":
            rows = db.fetchall(
                "SELECT status, decided_at FROM oauth_device_codes WHERE username = ?",
                (username,),
            )
            assert rows, f"Expected device code rows for {username}"
            assert all(r["status"] == "denied" for r in rows)
            assert all(r["decided_at"] is not None for r in rows)
        else:
            rows = db.fetchall(
                f"SELECT {col} AS revoked_val FROM {table} WHERE username = ?",
                (username,),
            )
            assert rows, f"Expected rows in {table} for {username}"
            assert all(r["revoked_val"] is not None for r in rows), (
                f"Expected all {table} rows for {username} to be revoked/consumed"
            )


def _assert_immediate_revocation(
    client: TestClient, creds: Dict[str, str]
) -> None:
    username = creds["username"]

    for label, token in (
        ("session", creds["session_token"]),
        ("pat", creds["pat_token"]),
        ("primary", creds["primary_token"]),
    ):
        resp = client.get("/auth/me", headers=_bearer(token))
        assert resp.status_code == 401, f"{label} token must be 401 after offboard: {resp.text}"

    for label, token in (
        ("gateway", creds["gateway_token"]),
        ("pat", creds["pat_token"]),
    ):
        resp = client.get("/v1/models", headers=_bearer(token))
        assert resp.status_code == 401, f"{label} token must be 401 on /v1: {resp.text}"
        assert resp.json()["error"]["code"] == "invalid_token"

    refresh_resp = client.post(
        "/oauth/token",
        json={
            "grant_type": "refresh_token",
            "client_id": "codevista",
            "refresh_token": creds["refresh_token"],
        },
    )
    assert refresh_resp.status_code == 400, refresh_resp.text
    assert refresh_resp.json()["error"] == "invalid_grant"

    code_resp = client.post(
        "/oauth/token",
        json={
            "grant_type": "authorization_code",
            "client_id": "codevista",
            "code": creds["code"],
            "code_verifier": creds["code_verifier"],
            "redirect_uri": creds["redirect_uri"],
        },
    )
    assert code_resp.status_code == 400, code_resp.text
    assert code_resp.json()["error"] == "invalid_grant"

    device_resp = client.post(
        "/oauth/token",
        json={
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": "codevista",
            "device_code": creds["device_code"],
        },
    )
    assert device_resp.status_code == 400, device_resp.text
    assert device_resp.json()["error"] == "access_denied"

    login_resp = client.post(
        "/auth/login",
        json={"identifier": username, "password": USER_PW},
    )
    assert login_resp.status_code == 403, login_resp.text
    assert "disabled" in str(login_resp.json().get("detail", "")).lower()


# ---------------------------------------------------------------------------
# INV-01 & INV-02: Hierarchical IAM & Delegation Boundary Lock
# ---------------------------------------------------------------------------


def test_inv01_admin_creates_project_policy_and_pm(ges_client):
    client, _ = ges_client
    admin_token, _ = _setup_admin(client)

    policy = _put_policy(client, admin_token)
    assert policy["project_id"] == PROJECT_ID
    assert policy["allowed_models"] == ["ges-fast"]
    assert policy["max_rpm_limit"] == 30

    resp = client.post(
        "/pm/team/users",
        json={
            "username": "pm_alpha",
            "password": USER_PW,
            "role_preset": "pm",
            "allowed_projects": [PROJECT_ID],
        },
        headers=_bearer(admin_token),
    )
    assert resp.status_code == 201, resp.text
    user = resp.json()["user"]
    assert user["username"] == "pm_alpha"
    assert user["role_preset"] == "pm"
    assert user["role"] == "collaborator"
    assert user["allowed_projects"] == [PROJECT_ID]
    assert user["managed_by"] == "admin"
    assert user["status"] == "active"

    # Created PM can authenticate and use the session token.
    pm_session = login_session(client, "pm_alpha", USER_PW)
    assert pm_session.startswith("pb_sess_")
    me = client.get("/auth/me", headers=_bearer(pm_session))
    assert me.status_code == 200, me.text
    assert me.json()["account"]["primary_persona"] == "pm"


def test_inv01_pm_lists_only_five_assignable_presets(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)

    pm_resp = client.get("/pm/team/presets", headers=_bearer(ctx["pm_token"]))
    assert pm_resp.status_code == 200, pm_resp.text
    presets = pm_resp.json()["presets"]
    names = [p["role_preset"] for p in presets]
    expected_pm_assignable = ["tech_lead", "ba", "developer", "dev_fe", "dev_be", "qc", "trainee"]
    assert len(names) == 7
    assert names == expected_pm_assignable
    assert set(names) == set(expected_pm_assignable)
    for admin_only in ADMIN_ONLY_NAMES:
        assert admin_only not in names

    # PM cannot request policy summary for foreign project.
    denied = client.get(
        "/pm/team/presets",
        params={"project_id": FOREIGN_PROJECT_ID},
        headers=_bearer(ctx["pm_token"]),
    )
    assert denied.status_code == 403, denied.text

    # Admin receives all 10 DB-seeded ODC presets (8 canonical + dev_fe, dev_be).
    admin_resp = client.get(
        "/pm/team/presets",
        headers=_bearer(ctx["admin_token"]),
    )
    assert admin_resp.status_code == 200, admin_resp.text
    admin_names = [p["role_preset"] for p in admin_resp.json()["presets"]]
    assert len(admin_names) == 10
    assert set(admin_names) == set(ODC_ROLE_PRESETS.keys()) | {"dev_fe", "dev_be"}


def test_inv01_pm_creates_tier3_users_inside_pm_project(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)
    expected_base = {
        "tech_lead": "collaborator",
        "ba": "collaborator",
        "developer": "collaborator",
        "qc": "collaborator",
        "trainee": "reader",
    }

    for role in PM_ASSIGNABLE_NAMES:
        username = f"tier3_{role}"
        user = _create_team_user(
            client,
            ctx["pm_token"],
            username,
            role,
            [PROJECT_ID],
        )
        assert user["username"] == username
        assert user["role_preset"] == role
        assert user["role"] == expected_base[role]
        assert user["allowed_projects"] == [PROJECT_ID]
        assert user["managed_by"] == "pm_alpha"
        assert user["status"] == "active"


def test_inv02_pm_cannot_assign_admin_pm_auditor_or_client(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)

    for role in ADMIN_ONLY_NAMES:
        resp = client.post(
            "/pm/team/users",
            json={
                "username": f"forbidden_{role}",
                "password": USER_PW,
                "role_preset": role,
                "allowed_projects": [PROJECT_ID],
            },
            headers=_bearer(ctx["pm_token"]),
        )
        _assert_error_code(resp, 403, "role_escalation_denied")


def test_inv01_pm_cannot_create_patch_or_offboard_outside_project_scope(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)

    shared_dev = seed_account(
        "shared_dev",
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[PROJECT_ID, FOREIGN_PROJECT_ID],
        managed_by="pm_alpha",
    )
    seed_account(
        "in_scope_dev",
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[PROJECT_ID],
        managed_by="pm_alpha",
    )

    # Create outside PM project scope -> 403.
    create_out = client.post(
        "/pm/team/users",
        json={
            "username": "outside_dev",
            "password": USER_PW,
            "role_preset": "developer",
            "allowed_projects": [FOREIGN_PROJECT_ID],
        },
        headers=_bearer(ctx["pm_token"]),
    )
    _assert_error_code(create_out, 403, "pm_cross_project_denied")

    # Create requesting both in-scope and out-of-scope -> 403.
    create_mixed = client.post(
        "/pm/team/users",
        json={
            "username": "mixed_dev",
            "password": USER_PW,
            "role_preset": "developer",
            "allowed_projects": [PROJECT_ID, FOREIGN_PROJECT_ID],
        },
        headers=_bearer(ctx["pm_token"]),
    )
    _assert_error_code(create_mixed, 403, "pm_cross_project_denied")

    # Patch target that also belongs to a project outside PM scope -> 403.
    patch_outside_target = client.patch(
        "/pm/team/users/shared_dev",
        json={"display_name": "Hijacked"},
        headers=_bearer(ctx["pm_token"]),
    )
    _assert_error_code(patch_outside_target, 403, "pm_cross_project_denied")

    # Patch in-scope target to add a foreign project -> 403.
    patch_outside_scope = client.patch(
        "/pm/team/users/in_scope_dev",
        json={"allowed_projects": [PROJECT_ID, FOREIGN_PROJECT_ID]},
        headers=_bearer(ctx["pm_token"]),
    )
    _assert_error_code(patch_outside_scope, 403, "pm_cross_project_denied")

    # Offboard target with projects outside PM scope -> 403 and still active.
    offboard_outside = client.post(
        "/pm/team/users/shared_dev/offboard",
        json={"reason": "scope violation"},
        headers=_bearer(ctx["pm_token"]),
    )
    _assert_error_code(offboard_outside, 403, "pm_cross_project_denied")
    row = db.fetchone("SELECT status FROM mcp_accounts WHERE username = ?", (shared_dev["username"],))
    assert row is not None and row["status"] == "active"


def test_inv01_pm_shared_developer_view_masks_foreign_projects(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)
    seed_account(
        "shared_dev",
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[PROJECT_ID, FOREIGN_PROJECT_ID],
        primary_project_id=FOREIGN_PROJECT_ID,
        managed_by="admin",
    )
    seed_account(
        "foreign_only_dev",
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[FOREIGN_PROJECT_ID],
        primary_project_id=FOREIGN_PROJECT_ID,
        managed_by="admin",
    )

    resp = client.get("/pm/team/users", headers=_bearer(ctx["pm_token"]))
    assert resp.status_code == 200, resp.text
    users = resp.json()["users"]
    usernames = {u["username"] for u in users}
    assert "shared_dev" in usernames
    assert "foreign_only_dev" not in usernames

    shared = next(u for u in users if u["username"] == "shared_dev")
    assert shared["allowed_projects"] == [PROJECT_ID]
    assert shared["external_projects_count"] == 1
    assert shared["primary_project_id"] == PROJECT_ID
    assert shared["can_manage"] is False
    assert FOREIGN_PROJECT_ID not in json.dumps(shared)

    # Filtering by a foreign project is denied.
    denied = client.get(
        "/pm/team/users",
        params={"project_id": FOREIGN_PROJECT_ID},
        headers=_bearer(ctx["pm_token"]),
    )
    assert denied.status_code == 403, denied.text

    # Shared developer keys are also masked to the PM's own project.
    issue_gateway_key(
        "shared_dev",
        project_id=FOREIGN_PROJECT_ID,
        ttl_seconds=3600,
        issued_by="admin",
        client_type="pm_issued",
    )
    issue_gateway_key(
        "shared_dev",
        project_id=PROJECT_ID,
        ttl_seconds=3600,
        issued_by="admin",
        client_type="pm_issued",
    )
    keys_resp = client.get(
        "/pm/team/users/shared_dev/keys",
        headers=_bearer(ctx["pm_token"]),
    )
    assert keys_resp.status_code == 200, keys_resp.text
    gw_keys = keys_resp.json()["gateway_keys"]
    assert len(gw_keys) == 1
    assert gw_keys[0]["project_id"] == PROJECT_ID
    assert FOREIGN_PROJECT_ID not in json.dumps(gw_keys)


def test_inv02_pm_cannot_mutate_personas_or_admin_routes(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)
    seed_account(
        "target_dev",
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[PROJECT_ID],
    )
    pm_headers = _bearer(ctx["pm_token"])

    # PM cannot mutate /auth/personas/* regardless of target/persona.
    p1 = client.put(
        "/auth/personas/target_dev",
        json={"primary_persona": "developer", "allowed_personas": ["developer"]},
        headers=pm_headers,
    )
    assert p1.status_code == 403, p1.text

    p2 = client.put(
        "/auth/personas/pm_alpha",
        json={"primary_persona": "trainee", "allowed_personas": ["trainee"]},
        headers=pm_headers,
    )
    assert p2.status_code == 403, p2.text

    # PM cannot mutate other admin surfaces.
    acct = client.post(
        "/auth/accounts",
        json={
            "username": "evil_admin",
            "password": USER_PW,
            "role": "admin",
            "allowed_projects": "*",
        },
        headers=pm_headers,
    )
    assert acct.status_code == 403, acct.text

    settings = client.put(
        "/auth/settings",
        json={"allow_registration": True},
        headers=pm_headers,
    )
    assert settings.status_code == 403, settings.text

    policy = client.put(
        f"/admin/gateway/project-policies/{PROJECT_ID}",
        json={"allowed_models": ["ges-fast"]},
        headers=pm_headers,
    )
    assert policy.status_code == 403, policy.text

    ai_settings = client.put(
        "/pm/ai-settings",
        json={"provider": "gateway"},
        headers=pm_headers,
    )
    assert ai_settings.status_code == 403, ai_settings.text


# ---------------------------------------------------------------------------
# INV-03: 8 ODC Role Presets & Strict Read-Only Personas
# ---------------------------------------------------------------------------


def test_inv03_eight_presets_capability_matrix(ges_client):
    client, _ = ges_client
    admin_token, _ = _setup_admin(client)

    assert set(ODC_ROLE_PRESETS.keys()) == set(EXPECTED_OPERATOR_PRESETS.keys())
    for name, expected in EXPECTED_OPERATOR_PRESETS.items():
        preset = ODC_ROLE_PRESETS[name]
        assert preset.role_preset == name
        assert preset.base_role == expected["base_role"]
        assert tuple(preset.capabilities) == tuple(expected["capabilities"])
        assert preset.default_route == expected["default_route"]
        assert preset.allowed_tools == expected["allowed_tools"]
        assert bool(preset.llm_enabled) is expected["llm_enabled"]
        assert tuple(preset.creatable_by) == tuple(expected["creatable_by"])

    resp = client.get("/pm/team/presets", headers=_bearer(admin_token))
    assert resp.status_code == 200, resp.text
    presets = resp.json()["presets"]
    assert len(presets) == 10
    by_name = {p["role_preset"]: p for p in presets}
    assert set(by_name.keys()) == set(EXPECTED_OPERATOR_PRESETS.keys()) | {"dev_fe", "dev_be"}
    for name, expected in EXPECTED_OPERATOR_PRESETS.items():
        got = by_name[name]
        assert got["base_role"] == expected["base_role"]
        assert list(got["capabilities"]) == list(expected["capabilities"])
        assert got["default_route"] == expected["default_route"]
        if name == "admin":
            assert got["allowed_tools"] == "*"
        elif name == "auditor":
            assert got["allowed_tools"] == "__none__"
        else:
            assert got["allowed_tools"] not in ("*", "__none__", "")
        assert bool(got["llm_enabled"]) is expected["llm_enabled"]
        assert list(got["creatable_by"]) == list(expected["creatable_by"])
    for spec_dev in ("dev_fe", "dev_be"):
        got = by_name[spec_dev]
        assert got["base_role"] == "collaborator"
        assert got["creatable_by"] == ["admin", "pm"]
        assert got["allowed_tools"] not in ("*", "__none__", "")

    # Trainee capability set is strictly read-only allowlist.
    assert set(ODC_ROLE_PRESETS["trainee"].capabilities) == {
        "doc:read_approved",
        "onboarding:read",
        "copilot:ask",
    }
    assert "export:download" not in ODC_ROLE_PRESETS["trainee"].capabilities
    assert "export:download" not in ODC_ROLE_PRESETS["auditor"].capabilities
    assert ODC_ROLE_PRESETS["auditor"].llm_enabled is False


def test_inv03_trainee_cannot_export_or_list_kb_exports(ges_client):
    client, _ = ges_client
    trainee = seed_account(
        "trainee_ro",
        password=USER_PW,
        role_preset="trainee",
        allowed_projects=[PROJECT_ID],
    )
    headers = _bearer(trainee["token"])

    export_resp = client.post(
        "/kb/export",
        json={"project_id": PROJECT_ID},
        headers=headers,
    )
    assert export_resp.status_code == 403, export_resp.text

    list_resp = client.get(
        "/kb/exports/list",
        params={"project_id": PROJECT_ID},
        headers=headers,
    )
    assert list_resp.status_code == 403, list_resp.text

    download_resp = client.get(
        "/kb/exports/download",
        params={"project_id": PROJECT_ID, "filename": "report.docx"},
        headers=headers,
    )
    assert download_resp.status_code == 403, download_resp.text


def test_inv03_trainee_cannot_read_draft_can_stream_and_handover_clamped(ges_client):
    client, _ = ges_client
    trainee = seed_account(
        "trainee_read",
        password=USER_PW,
        role_preset="trainee",
        allowed_projects=[PROJECT_ID],
    )
    headers = _bearer(trainee["token"])
    _seed_draft_document(PROJECT_ID, "draft_secret_doc")

    # Draft docs must be inaccessible to trainee (approved-only enforcement).
    draft_resp = client.get(
        "/sources/documents/draft_secret_doc/versions/v1/content",
        params={"project_id": PROJECT_ID},
        headers=headers,
    )
    assert draft_resp.status_code == 403, draft_resp.text

    # Trainee CAN call read-only streaming Q&A.
    stream_resp = client.post(
        "/pm/search/stream",
        json={
            "query": "What is the project architecture?",
            "project_id": PROJECT_ID,
            "branch": "main",
            "include_source_code": False,
        },
        headers=headers,
    )
    assert stream_resp.status_code == 200, stream_resp.text
    assert stream_resp.headers.get("content-type", "").startswith("text/event-stream")
    assert "event: meta" in stream_resp.text

    # Handover pack is clamped to trainee even if a broader role is requested.
    pack_resp = client.get(
        f"/pm/projects/{PROJECT_ID}/handover-pack",
        params={"role": "developer", "branch": "main"},
        headers=headers,
    )
    assert pack_resp.status_code == 200, pack_resp.text
    assert pack_resp.headers.get("cache-control") == "no-store"
    pack = pack_resp.json()
    assert pack["role"] == "trainee"
    assert pack["approved_only"] is True
    assert pack["approved_only_enforced_for_trainee"] is True
    assert pack["blind_spots"] == []
    assert pack["stack_risks"] == []
    assert pack["can_download_markdown"] is False


def test_inv03_auditor_read_only_audit_and_forbidden_endpoints(ges_client):
    client, _ = ges_client
    auditor = seed_account(
        "auditor_ro",
        password=USER_PW,
        role_preset="auditor",
        allowed_projects="*",
    )
    headers = _bearer(auditor["token"])

    for path in (
        "/audit/gateway-logs",
        "/audit/dlp-alerts",
        "/audit/access-matrix",
        "/audit/usage",
    ):
        resp = client.get(path, headers=headers)
        assert resp.status_code == 200, f"{path}: {resp.text}"

    # Auditor is denied LLM inference on /v1/models (403 llm_forbidden).
    gw_key, _ = issue_gateway_key(
        "auditor_ro",
        project_id=PROJECT_ID,
        ttl_seconds=3600,
        issued_by="admin",
        client_type="pm_issued",
    )
    models_resp = client.get("/v1/models", headers=_bearer(gw_key))
    assert models_resp.status_code == 403, models_resp.text
    err = models_resp.json()["error"]
    assert err["code"] == "llm_forbidden"
    assert err["type"] == "permission_error"

    # Auditor cannot bulk export KB or fetch the onboarding kit.
    export_resp = client.post(
        "/kb/export",
        json={"project_id": PROJECT_ID},
        headers=headers,
    )
    assert export_resp.status_code == 403, export_resp.text

    kit_resp = client.get(
        f"/pm/projects/{PROJECT_ID}/onboarding-kit",
        headers=headers,
    )
    assert kit_resp.status_code == 403, kit_resp.text


# ---------------------------------------------------------------------------
# INV-04: Quota & Model Ceiling Enforcement
# ---------------------------------------------------------------------------


def test_inv04_pm_model_ceiling_enforced_on_create_and_patch(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)
    pm_headers = _bearer(ctx["pm_token"])

    create_denied = client.post(
        "/pm/team/users",
        json={
            "username": "dev_model_bad",
            "password": USER_PW,
            "role_preset": "developer",
            "allowed_projects": [PROJECT_ID],
            "allowed_models": ["ges-other"],
        },
        headers=pm_headers,
    )
    _assert_error_code(create_denied, 403, "model_exceeds_project_ceiling")

    wildcard_denied = client.post(
        "/pm/team/users",
        json={
            "username": "dev_model_wild",
            "password": USER_PW,
            "role_preset": "developer",
            "allowed_projects": [PROJECT_ID],
            "allowed_models": ["*"],
        },
        headers=pm_headers,
    )
    _assert_error_code(wildcard_denied, 403, "model_exceeds_project_ceiling")

    created = _create_team_user(
        client,
        ctx["pm_token"],
        "dev_model_ok",
        "developer",
        [PROJECT_ID],
        allowed_models=["ges-fast"],
        rpm_limit=30,
    )
    assert created["username"] == "dev_model_ok"

    patch_outside = client.patch(
        "/pm/team/users/dev_model_ok",
        json={"allowed_models": ["ges-other"]},
        headers=pm_headers,
    )
    _assert_error_code(patch_outside, 403, "model_exceeds_project_ceiling")

    patch_wildcard = client.patch(
        "/pm/team/users/dev_model_ok",
        json={"allowed_models": ["*"]},
        headers=pm_headers,
    )
    _assert_error_code(patch_wildcard, 403, "model_exceeds_project_ceiling")

    patch_ok = client.patch(
        "/pm/team/users/dev_model_ok",
        json={"allowed_models": ["ges-fast"]},
        headers=pm_headers,
    )
    assert patch_ok.status_code == 200, patch_ok.text
    policy = patch_ok.json()["user"]["llm_policy"]
    assert policy["allowed_models"] == ["ges-fast"]


def test_inv04_pm_rpm_ceiling_and_explicit_null_quota_bypass(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)
    pm_headers = _bearer(ctx["pm_token"])

    # Explicit rpm above project ceiling -> 403.
    rpm_too_high = client.post(
        "/pm/team/users",
        json={
            "username": "dev_rpm_high",
            "password": USER_PW,
            "role_preset": "developer",
            "allowed_projects": [PROJECT_ID],
            "rpm_limit": 31,
        },
        headers=pm_headers,
    )
    _assert_error_code(rpm_too_high, 403, "quota_exceeds_project_ceiling")

    # Explicit null quota to bypass enforced project ceiling -> 400.
    null_bypass = client.post(
        "/pm/team/users",
        json={
            "username": "dev_rpm_null",
            "password": USER_PW,
            "role_preset": "developer",
            "allowed_projects": [PROJECT_ID],
            "rpm_limit": None,
        },
        headers=pm_headers,
    )
    _assert_error_code(null_bypass, 400, "quota_bypass_attempt")

    null_daily_bypass = client.post(
        "/pm/team/users",
        json={
            "username": "dev_daily_null",
            "password": USER_PW,
            "role_preset": "developer",
            "allowed_projects": [PROJECT_ID],
            "daily_token_limit": None,
        },
        headers=pm_headers,
    )
    _assert_error_code(null_daily_bypass, 400, "quota_bypass_attempt")

    negative_quota = client.post(
        "/pm/team/users",
        json={
            "username": "dev_rpm_neg",
            "password": USER_PW,
            "role_preset": "developer",
            "allowed_projects": [PROJECT_ID],
            "rpm_limit": -1,
        },
        headers=pm_headers,
    )
    _assert_error_code(negative_quota, 400, "quota_bypass_attempt")

    # Within ceiling succeeds.
    _create_team_user(
        client,
        ctx["pm_token"],
        "dev_quota_ok",
        "developer",
        [PROJECT_ID],
        rpm_limit=30,
        tpm_limit=100_000,
        daily_token_limit=1_000_000,
    )

    # PATCH enforces the same model/quota ceilings.
    patch_high = client.patch(
        "/pm/team/users/dev_quota_ok",
        json={"rpm_limit": 31},
        headers=pm_headers,
    )
    _assert_error_code(patch_high, 403, "quota_exceeds_project_ceiling")

    patch_null = client.patch(
        "/pm/team/users/dev_quota_ok",
        json={"rpm_limit": None},
        headers=pm_headers,
    )
    _assert_error_code(patch_null, 400, "quota_bypass_attempt")

    patch_negative = client.patch(
        "/pm/team/users/dev_quota_ok",
        json={"rpm_limit": -5},
        headers=pm_headers,
    )
    _assert_error_code(patch_negative, 400, "quota_bypass_attempt")

    patch_ok = client.patch(
        "/pm/team/users/dev_quota_ok",
        json={"rpm_limit": 10, "tpm_limit": 50_000},
        headers=pm_headers,
    )
    assert patch_ok.status_code == 200, patch_ok.text
    llm_policy = patch_ok.json()["user"]["llm_policy"]
    assert llm_policy["rpm_limit"] == 10
    assert llm_policy["tpm_limit"] == 50_000


# ---------------------------------------------------------------------------
# INV-05: 1-Click Offboarding Kill Switch
# ---------------------------------------------------------------------------


def test_inv05_pm_offboard_revokes_all_credentials_immediately(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)
    target_username = "target_pm_offboard"
    creds = _seed_all_credentials(
        client,
        ctx["admin_token"],
        target_username,
        PROJECT_ID,
        user_code="ABCD-EFGH",
    )

    _assert_credentials_work_before_offboard(client, creds)

    resp = client.post(
        f"/pm/team/users/{target_username}/offboard",
        json={"reason": "contract ended"},
        headers=_bearer(ctx["pm_token"]),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "success"
    assert body["username"] == target_username
    assert body["sessions_revoked"] >= 1
    assert body["api_keys_revoked"] >= 1
    assert body["refresh_tokens_revoked"] >= 1
    assert body["gateway_keys_revoked"] >= 1
    assert body["oauth_codes_invalidated"] >= 1
    assert body["device_codes_denied"] >= 1
    assert "active_streams_cancelled" in body

    _assert_db_offboarded(target_username, creds["primary_token"])
    _assert_immediate_revocation(client, creds)

    # Offboarding audit row is present.
    audit = db.fetchone(
        "SELECT event_type, status, actor_username, target_username, details "
        "FROM auth_audit_logs WHERE event_type = 'user_offboarded' "
        "AND target_username = ? ORDER BY created_at DESC LIMIT 1",
        (target_username,),
    )
    assert audit is not None
    assert audit["status"] == "success"
    assert audit["actor_username"] == "pm_alpha"
    details = json.loads(audit["details"])
    assert details["sessions_revoked"] >= 1
    assert details["device_codes_denied"] >= 1


def test_inv05_admin_offboard_endpoint_revokes_all_credentials_immediately(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)
    target_username = "target_admin_offboard"
    creds = _seed_all_credentials(
        client,
        ctx["admin_token"],
        target_username,
        PROJECT_ID,
        user_code="JKLM-NPQR",
    )
    _assert_credentials_work_before_offboard(client, creds)

    # PM cannot use the admin-only /auth/accounts/{u}/offboard alias.
    pm_denied = client.post(
        f"/auth/accounts/{target_username}/offboard",
        json={"reason": "not allowed"},
        headers=_bearer(ctx["pm_token"]),
    )
    assert pm_denied.status_code == 403, pm_denied.text

    resp = client.post(
        f"/auth/accounts/{target_username}/offboard",
        json={"reason": "admin offboard"},
        headers=_bearer(ctx["admin_token"]),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "success"
    assert body["username"] == target_username
    assert body["account_status"] == "disabled"
    assert body["sessions_revoked"] >= 1
    assert body["api_keys_revoked"] >= 1
    assert body["refresh_tokens_revoked"] >= 1
    assert body["gateway_keys_revoked"] >= 1
    assert body["oauth_codes_invalidated"] >= 1
    assert body["device_codes_denied"] >= 1

    _assert_db_offboarded(target_username, creds["primary_token"])
    _assert_immediate_revocation(client, creds)


def test_inv05_pm_cannot_reactivate_disabled_admin_can(ges_client):
    client, _ = ges_client
    ctx = _bootstrap_pm(client)
    target_username = "disabled_reactivate_target"
    seed_account(
        target_username,
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[PROJECT_ID],
        managed_by="pm_alpha",
    )

    offboard_resp = client.post(
        f"/pm/team/users/{target_username}/offboard",
        json={"reason": "temporary"},
        headers=_bearer(ctx["pm_token"]),
    )
    assert offboard_resp.status_code == 200, offboard_resp.text

    # PM cannot reactivate a permanently disabled account.
    pm_reactivate = client.patch(
        f"/pm/team/users/{target_username}/status",
        json={"status": "active"},
        headers=_bearer(ctx["pm_token"]),
    )
    _assert_error_code(pm_reactivate, 403, "disabled_reactivation_denied")

    # Admin is permitted to reactivate.
    admin_reactivate = client.patch(
        f"/pm/team/users/{target_username}/status",
        json={"status": "active"},
        headers=_bearer(ctx["admin_token"]),
    )
    assert admin_reactivate.status_code == 200, admin_reactivate.text
    assert admin_reactivate.json()["account_status"] == "active"
    row = db.fetchone(
        "SELECT status, disabled_at, disabled_by, disabled_reason "
        "FROM mcp_accounts WHERE username = ?",
        (target_username,),
    )
    assert row is not None
    assert row["status"] == "active"
    assert row["disabled_at"] is None
    assert row["disabled_by"] is None
    assert row["disabled_reason"] is None


def test_inv05_last_active_admin_protected(ges_client):
    client, _ = ges_client
    admin_token, _ = _setup_admin(client)

    # Offboarding the sole active admin (self) via auth alias -> 400.
    offboard_resp = client.post(
        "/auth/accounts/admin/offboard",
        json={"reason": "self"},
        headers=_bearer(admin_token),
    )
    assert offboard_resp.status_code == 400, offboard_resp.text
    assert "last active admin" in str(offboard_resp.json().get("detail", "")).lower()

    # Disabling the last active admin via status route -> 400.
    disable_resp = client.patch(
        "/auth/accounts/admin/status",
        json={"status": "disabled"},
        headers=_bearer(admin_token),
    )
    assert disable_resp.status_code == 400, disable_resp.text
    assert "last active admin" in str(disable_resp.json().get("detail", "")).lower()

    # Suspending the last active admin via PM team status route -> 400.
    suspend_resp = client.patch(
        "/pm/team/users/admin/status",
        json={"status": "suspended"},
        headers=_bearer(admin_token),
    )
    assert suspend_resp.status_code == 400, suspend_resp.text

    row = db.fetchone("SELECT status, role FROM mcp_accounts WHERE username = 'admin'")
    assert row is not None
    assert row["role"] == "admin"
    assert row["status"] == "active"


# ---------------------------------------------------------------------------
# INV-12: Onboarding Kit Hygiene & Role-Tailored Handover Pack
# ---------------------------------------------------------------------------


def test_inv12_onboarding_kit_default_placeholders_no_store(ges_client):
    client, _ = ges_client
    developer = seed_account(
        "dev_kit",
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[PROJECT_ID],
    )
    headers = _bearer(developer["token"])

    resp = client.get(
        f"/pm/projects/{PROJECT_ID}/onboarding-kit",
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("cache-control") == "no-store"
    body = resp.json()

    assert body["project_id"] == PROJECT_ID
    assert body["token_embedded"] is False
    assert body["can_issue_token"] is True
    assert "issued_key" not in body
    assert "lockdown_mcp_note" in body
    assert "lockProviders" in body["lockdown_mcp_note"]
    assert "PB_MCP_TOKEN" in body["lockdown_mcp_note"]

    gateway = body["codevista_json"]["gateway"]
    assert gateway["url"] == "http://testserver/v1"
    assert gateway["requireAuth"] is True
    assert gateway["lockProviders"] is True

    assert (
        body["mcp_json"]["mcpServers"]["project-brain"]["headers"]["Authorization"]
        == "Bearer ${PB_MCP_TOKEN}"
    )
    assert (
        body["mcp_json"]["mcpServers"]["project-brain-proxy"]["env"]["PB_TOKEN"]
        == "${PB_MCP_TOKEN}"
    )
    assert (
        body["codevista_mcp_snippet"]["mcp"]["servers"]["project-brain"]["headers"][
            "Authorization"
        ]
        == "Bearer ${PB_MCP_TOKEN}"
    )

    # No minted PAT is embedded (docs may mention the literal pb_pat_* prefix).
    serialized = json.dumps(body)
    assert re.search(r"pb_pat_[A-Za-z0-9_-]{16,}", serialized) is None
    key_count = db.fetchone(
        "SELECT COUNT(*) AS cnt FROM auth_api_keys WHERE username = ?",
        ("dev_kit",),
    )
    assert int(key_count["cnt"]) == 0


@pytest.mark.parametrize(
    "username,role_preset",
    [
        ("kit_developer", "developer"),
        ("kit_pm", "pm"),
    ],
)
def test_inv12_onboarding_kit_include_token_mints_once_and_audits(
    ges_client, username, role_preset
):
    client, _ = ges_client
    account = seed_account(
        username,
        password=USER_PW,
        role_preset=role_preset,
        allowed_projects=[PROJECT_ID],
    )
    headers = _bearer(account["token"])

    resp = client.get(
        f"/pm/projects/{PROJECT_ID}/onboarding-kit",
        params={"include_token": "true", "ttl_days": 7, "client_type": "cli"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("cache-control") == "no-store"
    body = resp.json()

    assert body["token_embedded"] is True
    token = body["mcp_json"]["mcpServers"]["project-brain-proxy"]["env"]["PB_TOKEN"]
    assert token.startswith("pb_pat_")
    assert len(token) > 20
    assert (
        body["mcp_json"]["mcpServers"]["project-brain"]["headers"]["Authorization"]
        == f"Bearer {token}"
    )
    assert body["ttl_days"] == 7
    issued_key = body["issued_key"]
    assert issued_key["username"] == username
    assert issued_key["allowed_projects"] == PROJECT_ID

    row = db.fetchone(
        "SELECT * FROM auth_api_keys WHERE key_id = ?",
        (issued_key["key_id"],),
    )
    assert row is not None
    assert row["username"] == username
    assert row["token_hash"] == _sha256_hex(token)
    assert row["allowed_projects"] == PROJECT_ID
    assert row["revoked_at"] is None
    # Plaintext token is never stored.
    assert token not in json.dumps(dict(row), default=str)

    audit = db.fetchone(
        "SELECT * FROM auth_audit_logs WHERE event_type = 'onboarding_kit_token_issued' "
        "AND actor_username = ? ORDER BY created_at DESC LIMIT 1",
        (username,),
    )
    assert audit is not None
    assert audit["status"] == "success"
    assert audit["target_username"] == username
    audit_details = json.loads(audit["details"])
    assert audit_details["project_id"] == PROJECT_ID
    assert audit_details["key_id"] == issued_key["key_id"]
    assert audit_details["ttl_days"] == 7

    # Default (non-tokenized) call returns placeholders and mints nothing further.
    resp2 = client.get(
        f"/pm/projects/{PROJECT_ID}/onboarding-kit",
        headers=headers,
    )
    assert resp2.status_code == 200, resp2.text
    body2 = resp2.json()
    assert body2["token_embedded"] is False
    assert token not in json.dumps(body2)

    count_row = db.fetchone(
        "SELECT COUNT(*) AS cnt FROM auth_api_keys WHERE username = ?",
        (username,),
    )
    assert int(count_row["cnt"]) == 1


def test_inv12_onboarding_kit_include_token_refused_for_trainee_auditor_client(ges_client):
    client, _ = ges_client
    accounts = {
        "trainee": seed_account(
            "kit_trainee",
            password=USER_PW,
            role_preset="trainee",
            allowed_projects=[PROJECT_ID],
        ),
        "auditor": seed_account(
            "kit_auditor",
            password=USER_PW,
            role_preset="auditor",
            allowed_projects=[PROJECT_ID],
        ),
        "client": seed_account(
            "kit_client",
            password=USER_PW,
            role_preset="client",
            allowed_projects=[PROJECT_ID],
        ),
    }

    for role, account in accounts.items():
        resp = client.get(
            f"/pm/projects/{PROJECT_ID}/onboarding-kit",
            params={"include_token": "true"},
            headers=_bearer(account["token"]),
        )
        assert resp.status_code == 403, f"{role}: {resp.text}"
        count_row = db.fetchone(
            "SELECT COUNT(*) AS cnt FROM auth_api_keys WHERE username = ?",
            (account["username"],),
        )
        assert int(count_row["cnt"]) == 0, f"{role} must not be minted a PAT"

    # Trainee can still fetch the default template kit (placeholder, no token).
    trainee_resp = client.get(
        f"/pm/projects/{PROJECT_ID}/onboarding-kit",
        headers=_bearer(accounts["trainee"]["token"]),
    )
    assert trainee_resp.status_code == 200, trainee_resp.text
    assert trainee_resp.headers.get("cache-control") == "no-store"
    trainee_body = trainee_resp.json()
    assert trainee_body["token_embedded"] is False
    assert trainee_body["can_issue_token"] is False
    assert re.search(r"pb_pat_[A-Za-z0-9_-]{16,}", json.dumps(trainee_body)) is None

    # Auditor and client are denied the onboarding kit entirely.
    for role in ("auditor", "client"):
        denied = client.get(
            f"/pm/projects/{PROJECT_ID}/onboarding-kit",
            headers=_bearer(accounts[role]["token"]),
        )
        assert denied.status_code == 403, f"{role}: {denied.text}"


def test_inv12_handover_pack_returns_role_specific_pack(ges_client):
    client, _ = ges_client
    admin_token, _ = _setup_admin(client)
    headers = _bearer(admin_token)

    dev_resp = client.get(
        f"/pm/projects/{PROJECT_ID}/handover-pack",
        params={"role": "developer", "branch": "main"},
        headers=headers,
    )
    assert dev_resp.status_code == 200, dev_resp.text
    assert dev_resp.headers.get("cache-control") == "no-store"
    dev_pack = dev_resp.json()
    assert dev_pack["project_id"] == PROJECT_ID
    assert dev_pack["branch"] == "main"
    assert dev_pack["role"] == "developer"
    assert dev_pack["role_label"] == "Developer"
    assert isinstance(dev_pack["markdown"], str) and dev_pack["markdown"].strip()
    dev_checklist_ids = [item["id"] for item in dev_pack["checklist"]]
    assert "dev-login" in dev_checklist_ids

    ba_resp = client.get(
        f"/pm/projects/{PROJECT_ID}/handover-pack",
        params={"role": "ba", "branch": "main"},
        headers=headers,
    )
    assert ba_resp.status_code == 200, ba_resp.text
    assert ba_resp.headers.get("cache-control") == "no-store"
    ba_pack = ba_resp.json()
    assert ba_pack["role"] == "ba"
    assert ba_pack["role_label"] == "Business Analyst (BA)"
    ba_checklist_ids = [item["id"] for item in ba_pack["checklist"]]
    assert "ba-docs" in ba_checklist_ids

    assert dev_pack["role_summary"] != ba_pack["role_summary"]
    assert dev_checklist_ids != ba_checklist_ids
    assert dev_pack["markdown"] != ba_pack["markdown"]


def test_sec04_handover_pack_fails_closed_on_acl_error_and_filters_rules(
    ges_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SEC-04: Handover pack fails closed (empty set) when M9 ACL raises or returns
    malformed data, and filters learned rules by visibility and target_doc_key."""
    from projectbrain.gateway import onboarding as gw_onboarding
    from projectbrain.graphify_engine import doc_scope_engine, doc_versioning, learning_engine

    sample_docs = [
        {
            "doc_key": "doc_allowed",
            "title": "Allowed Doc",
            "version": "v1",
            "status": "active",
            "approval_status": "approved",
        },
        {
            "doc_key": "doc_secret",
            "title": "Restricted Secret Doc",
            "version": "v1",
            "status": "active",
            "approval_status": "approved",
        },
    ]
    sample_rules = [
        {
            "rule_code": "LR-PUB-ALLOWED",
            "status": "active",
            "visibility": "client_visible",
            "target_doc_key": "doc_allowed",
            "trigger_pattern": "auth",
            "verified_correction": "Use PKCE",
        },
        {
            "rule_code": "LR-INT-ALLOWED",
            "status": "active",
            "visibility": "internal",
            "target_doc_key": "doc_allowed",
            "trigger_pattern": "internal",
            "verified_correction": "Internal note",
        },
        {
            "rule_code": "LR-PUB-SECRET",
            "status": "active",
            "visibility": "client_visible",
            "target_doc_key": "doc_secret",
            "trigger_pattern": "secret",
            "verified_correction": "Secret doc rule",
        },
        {
            "rule_code": "LR-PUB-GLOBAL",
            "status": "active",
            "visibility": "client_visible",
            "target_doc_key": "",
            "trigger_pattern": "global",
            "verified_correction": "General guideline",
        },
        {
            "rule_code": "LR-CUSTOM-RESTRICTED",
            "status": "active",
            "visibility": "restricted",
            "target_doc_key": "",
            "trigger_pattern": "ops",
            "verified_correction": "Admin only",
        },
    ]
    monkeypatch.setattr(doc_versioning, "list_documents", lambda *a, **kw: sample_docs)
    monkeypatch.setattr(learning_engine, "list_learned_rules", lambda *a, **kw: sample_rules)

    dev_actor = {"username": "dev_x", "role": "collaborator", "primary_persona": "developer"}
    trainee_actor = {"username": "tr_x", "role": "reader", "primary_persona": "trainee"}

    # 1. Exception in resolve_authorized_doc_keys -> fail CLOSED (zero docs, zero doc-scoped rules)
    def _boom(*a, **kw):
        raise RuntimeError("transient ACL db failure")

    monkeypatch.setattr(doc_scope_engine, "resolve_authorized_doc_keys", _boom)
    pack_exc = gw_onboarding.build_handover_pack(PROJECT_ID, "developer", actor=dev_actor)
    assert pack_exc["approved_docs"] == []
    exc_rule_codes = [r["rule_code"] for r in pack_exc["learned_rules"]]
    assert "LR-PUB-ALLOWED" not in exc_rule_codes
    assert "LR-PUB-SECRET" not in exc_rule_codes
    assert "LR-CUSTOM-RESTRICTED" not in exc_rule_codes
    assert "LR-PUB-GLOBAL" in exc_rule_codes

    # 2. Malformed dict (restricted missing & authorized_doc_keys None) -> fail CLOSED
    monkeypatch.setattr(
        doc_scope_engine,
        "resolve_authorized_doc_keys",
        lambda *a, **kw: {"authorized_doc_keys": None},
    )
    pack_bad = gw_onboarding.build_handover_pack(PROJECT_ID, "developer", actor=dev_actor)
    assert pack_bad["approved_docs"] == []

    # 3. Restricted ACL allows only doc_allowed; trainee sees only client_visible rules
    monkeypatch.setattr(
        doc_scope_engine,
        "resolve_authorized_doc_keys",
        lambda *a, **kw: {"restricted": True, "authorized_doc_keys": ["doc_allowed"]},
    )
    pack_trainee = gw_onboarding.build_handover_pack(
        PROJECT_ID, "trainee", actor=trainee_actor, enforce_trainee_scope=True
    )
    assert [d["doc_key"] for d in pack_trainee["approved_docs"]] == ["doc_allowed"]
    trainee_rules = [r["rule_code"] for r in pack_trainee["learned_rules"]]
    assert trainee_rules == ["LR-PUB-ALLOWED", "LR-PUB-GLOBAL"]

    # 4. Explicit restricted=False allows all approved docs and internal/client_visible rules for dev
    monkeypatch.setattr(
        doc_scope_engine,
        "resolve_authorized_doc_keys",
        lambda *a, **kw: {"restricted": False, "authorized_doc_keys": None},
    )
    pack_open = gw_onboarding.build_handover_pack(PROJECT_ID, "developer", actor=dev_actor)
    assert {d["doc_key"] for d in pack_open["approved_docs"]} == {"doc_allowed", "doc_secret"}
    open_rules = {r["rule_code"] for r in pack_open["learned_rules"]}
    assert "LR-INT-ALLOWED" in open_rules
    assert "LR-PUB-SECRET" in open_rules
    assert "LR-CUSTOM-RESTRICTED" not in open_rules
