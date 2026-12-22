"""Tests for GES-ROLES-BE: DB-Seeded Role Catalog & Per-User Custom Permissions Engine."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.db import _MASTER_ONLY_TABLES, db
from projectbrain.gateway import role_catalog, schema as gateway_schema
from projectbrain.gateway.presets import ODC_ROLE_PRESETS
from projectbrain.graphify_engine import doc_versioning

from ges_helpers import make_ges_client, rotate_admin_token, seed_account

USER_PW = "RoleCatalog!1234"
PROJECT_A = "rc-proj-alpha"
PROJECT_B = "rc-proj-beta"


@pytest.fixture
def rc_client(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Yield ``(TestClient, env_info)`` with an isolated SQLite Master DB."""
    with make_ges_client(monkeypatch, tmp_path) as (client, env_info):
        yield client, env_info


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _setup_admin_and_pm(client: TestClient) -> Dict[str, Any]:
    admin_token = rotate_admin_token(client, "pb_tok_admin")
    pm = seed_account(
        "pm_alpha",
        password=USER_PW,
        role_preset="pm",
        allowed_projects=[PROJECT_A],
    )
    return {
        "admin_token": admin_token,
        "admin_headers": _bearer(admin_token),
        "pm_token": pm["token"],
        "pm_headers": _bearer(pm["token"]),
    }


def _find_citation(docs: List[Dict[str, Any]], doc_key: str) -> Dict[str, Any]:
    for item in docs:
        if item.get("doc_key") == doc_key:
            return item
    raise AssertionError(f"Citation '{doc_key}' not found in {[d.get('doc_key') for d in docs]}")


# ---------------------------------------------------------------------------
# 1. Startup Seeding, Master DB Registration & Persistence Across Restart
# ---------------------------------------------------------------------------


def test_role_definitions_registered_and_auto_seeded_idempotently(
    rc_client, monkeypatch: pytest.MonkeyPatch
):
    client, _ = rc_client
    assert "role_definitions" in _MASTER_ONLY_TABLES
    assert "role_definitions" in gateway_schema.GATEWAY_MASTER_TABLES
    assert gateway_schema.gateway_tables_present()["role_definitions"] is True

    # All 10 system roles auto-seeded (8 canonical + dev_fe, dev_be with tailored MCP toolsets).
    roles = role_catalog.list_roles()
    role_ids = [r["role_id"] for r in roles]
    assert role_ids == [
        "admin",
        "pm",
        "tech_lead",
        "ba",
        "developer",
        "dev_fe",
        "dev_be",
        "qc",
        "trainee",
        "auditor",
    ]
    by_id = {r["role_id"]: r for r in roles}
    for name, preset in ODC_ROLE_PRESETS.items():
        got = by_id[name]
        assert got["is_system"] is True
        assert got["base_role"] == preset.base_role
        assert got["capabilities"] == list(preset.capabilities)
        assert got["default_route"] == preset.default_route
        if name == "admin":
            assert got["allowed_tools"] == "*"
        elif name == "auditor":
            assert got["allowed_tools"] == "__none__"
        else:
            assert got["allowed_tools"] not in ("*", "__none__", "")
            assert set(got["mcp_tools"]).issubset(role_catalog.ALL_MCP_TOOL_IDS)
        assert got["llm_enabled"] is bool(preset.llm_enabled)
        assert got["creatable_by_pm"] is ("pm" in preset.creatable_by)
    for spec_dev in ("dev_fe", "dev_be"):
        got = by_id[spec_dev]
        assert got["is_system"] is True
        assert got["base_role"] == "collaborator"
        assert got["creatable_by_pm"] is True
        assert got["allowed_tools"] not in ("*", "__none__", "")
        assert set(got["mcp_tools"]).issubset(role_catalog.ALL_MCP_TOOL_IDS)

    # Admin customizes a system role.
    ctx = _setup_admin_and_pm(client)
    r_patch = client.patch(
        "/admin/gateway/roles/developer",
        json={"display_name": "Custom Developer Name", "default_rpm_limit": 77},
        headers=ctx["admin_headers"],
    )
    assert r_patch.status_code == 200, r_patch.text

    # Simulate restart by clearing schema ensure cache and calling ensure_gateway_schema().
    monkeypatch.setattr(gateway_schema, "_ensured_conn", None)
    monkeypatch.setattr(gateway_schema, "_ensured_db_url", None)
    gateway_schema.ensure_gateway_schema()
    assert role_catalog.seed_default_roles(force_reset=False) == 0

    dev_after = role_catalog.get_role("developer")
    assert dev_after is not None
    assert dev_after["display_name"] == "Custom Developer Name"
    assert dev_after["default_rpm_limit"] == 77


# ---------------------------------------------------------------------------
# 2. Admin Role Catalog CRUD, Protections & Reset Defaults
# ---------------------------------------------------------------------------


def test_admin_role_crud_protections_and_reset_defaults(rc_client):
    client, _ = rc_client
    ctx = _setup_admin_and_pm(client)
    admin_hdr = ctx["admin_headers"]

    # Non-admin (PM) rejected on /admin/gateway/roles.
    assert client.get("/admin/gateway/roles", headers=ctx["pm_headers"]).status_code == 403

    # Permissions catalog exposes all 8 domains.
    r_cat = client.get("/admin/gateway/roles/permissions-catalog", headers=admin_hdr)
    assert r_cat.status_code == 200, r_cat.text
    cat_body = r_cat.json()
    group_ids = [g["id"] for g in cat_body["groups"]]
    assert group_ids == [
        "knowledge_docs",
        "download_export",
        "pm_ba_qc",
        "code_mcp",
        "llm_gateway",
        "team_iam",
        "audit_security",
        "workflow_automation",
    ]
    perm_ids = {p["id"] for p in cat_body["permission_catalog"]}
    assert {"export:download", "iam:admin", "gateway:admin", "audit:read_global"}.issubset(
        perm_ids
    )

    # Reject unknown capability, portal:only, bad role_id, admin+creatable_by_pm, and admin_only+creatable_by_pm.
    bad_payloads: List[Dict[str, Any]] = [
        {
            "role_id": "Invalid ID!",
            "display_name": "Bad",
            "capabilities": ["doc:read_approved"],
        },
        {
            "role_id": "bad_cap_role",
            "display_name": "Bad Cap",
            "capabilities": ["nonexistent:perm"],
        },
        {
            "role_id": "bad_portal_role",
            "display_name": "Bad Portal",
            "capabilities": ["portal:only", "doc:read_approved"],
        },
        {
            "role_id": "bad_admin_pm",
            "display_name": "Bad Admin PM",
            "base_role": "admin",
            "creatable_by_pm": True,
            "capabilities": ["doc:write"],
        },
        {
            "role_id": "bad_pm_priv",
            "display_name": "Bad PM Priv",
            "base_role": "collaborator",
            "creatable_by_pm": True,
            "capabilities": ["doc:write", "iam:manage_team"],
        },
    ]
    for bad in bad_payloads:
        resp = client.post("/admin/gateway/roles", json=bad, headers=admin_hdr)
        assert resp.status_code == 400, f"Expected 400 for {bad['role_id']}: {resp.text}"

    # Create valid custom role (creatable_by_pm=True).
    r_create = client.post(
        "/admin/gateway/roles",
        json={
            "role_id": "senior_dev",
            "display_name": "Senior Developer / Lập trình viên cao cấp",
            "description": "Senior engineer with ADR review rights.",
            "base_role": "collaborator",
            "creatable_by_pm": True,
            "capabilities": [
                "doc:write",
                "doc:comment",
                "adr:approve",
                "code:sync",
                "export:download",
                "copilot:ask",
            ],
            "default_route": "/app/overview",
            "allowed_tools": "*",
            "llm_enabled": True,
            "default_rpm_limit": 50,
            "sort_order": 45,
        },
        headers=admin_hdr,
    )
    assert r_create.status_code == 201, r_create.text
    assert r_create.json()["role"]["is_system"] is False
    assert r_create.json()["role"]["creatable_by_pm"] is True

    # Duplicate role_id -> 409.
    r_dup = client.post(
        "/admin/gateway/roles",
        json={
            "role_id": "senior_dev",
            "display_name": "Dup",
            "capabilities": ["doc:write"],
        },
        headers=admin_hdr,
    )
    assert r_dup.status_code == 409, r_dup.text

    # Patch custom role.
    r_upd = client.patch(
        "/admin/gateway/roles/senior_dev",
        json={"description": "Updated description", "default_rpm_limit": 65},
        headers=admin_hdr,
    )
    assert r_upd.status_code == 200, r_upd.text
    assert r_upd.json()["role"]["description"] == "Updated description"
    assert r_upd.json()["role"]["default_rpm_limit"] == 65

    # System admin lockout protection (400).
    r_lock1 = client.patch(
        "/admin/gateway/roles/admin",
        json={"capabilities": ["doc:write", "gateway:admin"]},
        headers=admin_hdr,
    )
    assert r_lock1.status_code == 400, r_lock1.text
    assert "admin_lockout_prevented" in r_lock1.json()["detail"]

    r_lock2 = client.patch(
        "/admin/gateway/roles/admin",
        json={"capabilities": ["doc:write", "iam:admin"]},
        headers=admin_hdr,
    )
    assert r_lock2.status_code == 400, r_lock2.text
    assert "admin_lockout_prevented" in r_lock2.json()["detail"]

    # Auditor cannot enable LLM (400).
    r_aud = client.patch(
        "/admin/gateway/roles/auditor",
        json={"llm_enabled": True},
        headers=admin_hdr,
    )
    assert r_aud.status_code == 400, r_aud.text

    # System role delete protection (400).
    r_del_sys = client.delete("/admin/gateway/roles/developer", headers=admin_hdr)
    assert r_del_sys.status_code == 400, r_del_sys.text
    assert "system_role_protected" in r_del_sys.json()["detail"]

    # Customize a system role then reset defaults (custom role preserved!).
    assert (
        client.patch(
            "/admin/gateway/roles/qc",
            json={"display_name": "Temp QC"},
            headers=admin_hdr,
        ).status_code
        == 200
    )
    r_reset = client.post("/admin/gateway/roles/reset-defaults", headers=admin_hdr)
    assert r_reset.status_code == 200, r_reset.text
    assert r_reset.json()["reset_count"] == 10
    qc_after = role_catalog.get_role("qc")
    assert qc_after is not None and qc_after["display_name"].startswith("QC Engineer")
    assert role_catalog.get_role("senior_dev") is not None

    # Delete custom role -> 200.
    r_del = client.delete("/admin/gateway/roles/senior_dev", headers=admin_hdr)
    assert r_del.status_code == 200, r_del.text
    assert role_catalog.get_role("senior_dev") is None


# ---------------------------------------------------------------------------
# 3. Per-User Custom Permissions & Download Enforcement (403 / 200 / Search)
# ---------------------------------------------------------------------------


def test_admin_revokes_export_download_on_developer_enforced_live(rc_client):
    client, _ = rc_client
    ctx = _setup_admin_and_pm(client)
    admin_hdr = ctx["admin_headers"]

    dev = seed_account(
        "dev_custom",
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[PROJECT_A],
    )
    dev_hdr = _bearer(dev["token"])
    trainee = seed_account(
        "trainee_custom",
        password=USER_PW,
        role_preset="trainee",
        allowed_projects=[PROJECT_A],
    )

    # Ingest an active approved document in PROJECT_A.
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="payment-api-spec.md",
            markdown_content=(
                "# Payment API Spec\n\n"
                "## Webhook Signature\n"
                "Verify HMAC-SHA256 webhook signature on payment callback.\n"
            ),
            project_id=PROJECT_A,
            branch="main",
            author="ba_lead",
            created_by_username="ba_lead",
            doc_key="payment-api-spec",
            doc_version="v1.0.0",
            scope="source",
            doc_role="spec",
            initial_status="active",
            title="payment-api-spec.md",
            folder_path="/payments",
            change_summary="Initial spec",
        )
    )
    time.sleep(0.02)

    # Baseline: developer can search with can_download=True and download -> 200.
    r_s0 = client.post(
        "/pm/search",
        json={"project_id": PROJECT_A, "query": "HMAC webhook signature", "branch": "main"},
        headers=dev_hdr,
    )
    assert r_s0.status_code == 200, r_s0.text
    cit0 = _find_citation(r_s0.json()["source_documents"], "payment-api-spec")
    assert cit0["can_download"] is True
    assert client.get(cit0["download_api"], headers=dev_hdr).status_code == 200

    # Admin revokes export:download from dev_custom.
    dev_no_dl = [c for c in ODC_ROLE_PRESETS["developer"].capabilities if c != "export:download"]
    r_put = client.put(
        "/admin/gateway/users/dev_custom/permissions",
        json={"capabilities": dev_no_dl},
        headers=admin_hdr,
    )
    assert r_put.status_code == 200, r_put.text
    perms = r_put.json()
    assert perms["is_customized"] is True
    assert perms["removed_capabilities"] == ["export:download"]
    assert perms["added_capabilities"] == []
    assert "export:download" not in perms["effective_capabilities"]

    # Verify audit log recorded user_permissions_customized.
    aud = db.fetchone(
        "SELECT event_type, actor_username, target_username, status "
        "FROM auth_audit_logs WHERE event_type = ? AND target_username = ? "
        "ORDER BY created_at DESC LIMIT 1",
        ("user_permissions_customized", "dev_custom"),
    )
    assert aud is not None and aud["status"] == "success"

    # Enforced live: /pm/search returns can_download=False, /content stays 200, /download returns 403!
    r_s1 = client.post(
        "/pm/search",
        json={"project_id": PROJECT_A, "query": "HMAC webhook signature", "branch": "main"},
        headers=dev_hdr,
    )
    assert r_s1.status_code == 200, r_s1.text
    cit1 = _find_citation(r_s1.json()["source_documents"], "payment-api-spec")
    assert cit1["can_view"] is True
    assert cit1["can_download"] is False
    assert cit1["download_api"] is None
    assert client.get(cit1["content_api"], headers=dev_hdr).status_code == 200
    r_dl_denied = client.get(
        f"/sources/documents/payment-api-spec/versions/v1.0.0/download?project_id={PROJECT_A}&branch=main",
        headers=dev_hdr,
    )
    assert r_dl_denied.status_code == 403, r_dl_denied.text
    assert "export:download" in r_dl_denied.json()["detail"]

    # Reset dev_custom back to role defaults -> download restored (200).
    r_reset = client.put(
        "/admin/gateway/users/dev_custom/permissions",
        json={"reset_to_role_default": True},
        headers=admin_hdr,
    )
    assert r_reset.status_code == 200, r_reset.text
    assert r_reset.json()["is_customized"] is False
    assert "export:download" in r_reset.json()["effective_capabilities"]
    r_dl_ok = client.get(
        f"/sources/documents/payment-api-spec/versions/v1.0.0/download?project_id={PROJECT_A}&branch=main",
        headers=dev_hdr,
    )
    assert r_dl_ok.status_code == 200, r_dl_ok.text

    # Admin can persist an explicit export:download override on a specific trainee
    # while preserving base_role='reader'.
    r_tr = client.put(
        f"/admin/gateway/users/{trainee['username']}/permissions",
        json={
            "capabilities": ["doc:read_approved", "onboarding:read", "copilot:ask", "export:download"]
        },
        headers=admin_hdr,
    )
    assert r_tr.status_code == 200, r_tr.text
    assert r_tr.json()["base_role"] == "reader"
    assert r_tr.json()["added_capabilities"] == ["export:download"]
    assert r_tr.json()["is_customized"] is True

    # Last active admin lockout protection on self.
    r_self_lock = client.put(
        "/admin/gateway/users/admin/permissions",
        json={"capabilities": ["doc:write", "doc:approve"]},
        headers=admin_hdr,
    )
    assert r_self_lock.status_code == 400, r_self_lock.text
    assert "admin_lockout_prevented" in r_self_lock.json()["detail"]


# ---------------------------------------------------------------------------
# 4. PM Delegated Custom Role Assignment & Strict Anti-Escalation Boundaries
# ---------------------------------------------------------------------------


def test_pm_custom_role_assignment_and_permission_anti_escalation(rc_client):
    client, _ = rc_client
    ctx = _setup_admin_and_pm(client)
    admin_hdr = ctx["admin_headers"]
    pm_hdr = ctx["pm_headers"]

    # Admin creates one PM-assignable custom role and one Admin-only custom role.
    assert (
        client.post(
            "/admin/gateway/roles",
            json={
                "role_id": "data_engineer",
                "display_name": "Data Engineer / Kỹ sư dữ liệu",
                "base_role": "collaborator",
                "creatable_by_pm": True,
                "capabilities": ["doc:write", "doc:comment", "qa:etl", "code:sync", "export:download"],
                "sort_order": 55,
            },
            headers=admin_hdr,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/admin/gateway/roles",
            json={
                "role_id": "sec_reviewer",
                "display_name": "Security Reviewer",
                "base_role": "collaborator",
                "creatable_by_pm": False,
                "capabilities": ["doc:comment", "audit:read_project", "dlp:read_project"],
                "sort_order": 85,
            },
            headers=admin_hdr,
        ).status_code
        == 201
    )

    # PM presets endpoint includes live data_engineer, excludes sec_reviewer and admin_only permissions.
    r_presets = client.get("/pm/team/presets", headers=pm_hdr)
    assert r_presets.status_code == 200, r_presets.text
    p_body = r_presets.json()
    pm_role_ids = [r["role_id"] for r in p_body["roles"]]
    assert "data_engineer" in pm_role_ids
    assert "sec_reviewer" not in pm_role_ids
    assert "admin" not in pm_role_ids
    assert "pm" not in pm_role_ids
    assert "auditor" not in pm_role_ids
    for perm in p_body["permission_catalog"]:
        assert perm["admin_only"] is False

    # PM cannot assign Admin-only custom role.
    r_denied_role = client.post(
        "/pm/team/users",
        json={
            "username": "pm_bad_role",
            "password": USER_PW,
            "role_preset": "sec_reviewer",
            "allowed_projects": [PROJECT_A],
        },
        headers=pm_hdr,
    )
    assert r_denied_role.status_code == 403, r_denied_role.text

    # PM cannot grant admin_only capabilities during create (atomic rollback — no orphan row!).
    for priv_cap in ("iam:admin", "gateway:admin", "audit:read_global", "iam:manage_team"):
        r_priv = client.post(
            "/pm/team/users",
            json={
                "username": "pm_escalate_try",
                "password": USER_PW,
                "role_preset": "data_engineer",
                "allowed_projects": [PROJECT_A],
                "custom_capabilities": ["doc:write", priv_cap],
            },
            headers=pm_hdr,
        )
        assert r_priv.status_code == 403, f"Expected 403 for {priv_cap}: {r_priv.text}"
    assert (
        db.fetchone("SELECT username FROM mcp_accounts WHERE username = ?", ("pm_escalate_try",))
        is None
    )

    # PM creates member with custom role data_engineer and toggled non-admin capabilities.
    r_ok = client.post(
        "/pm/team/users",
        json={
            "username": "de_member",
            "password": USER_PW,
            "role_preset": "data_engineer",
            "allowed_projects": [PROJECT_A],
            "custom_capabilities": ["doc:write", "doc:comment", "qa:etl", "code:sync"],
        },
        headers=pm_hdr,
    )
    assert r_ok.status_code == 201, r_ok.text

    # PM lists team users and sees can_manage=True for the custom role.
    r_list = client.get("/pm/team/users", headers=pm_hdr)
    assert r_list.status_code == 200, r_list.text
    de_row = next(u for u in r_list.json()["users"] if u["username"] == "de_member")
    assert de_row["role_preset"] == "data_engineer"
    assert de_row["can_manage"] is True

    # Inspect permissions diff via PM endpoint.
    r_gp = client.get("/pm/team/users/de_member/permissions", headers=pm_hdr)
    assert r_gp.status_code == 200, r_gp.text
    assert r_gp.json()["is_customized"] is True
    assert r_gp.json()["removed_capabilities"] == ["export:download"]

    # PM patches member capabilities (re-adds export:download, adds docs:import_server which PM holds) -> 200.
    r_patch = client.patch(
        "/pm/team/users/de_member",
        json={
            "custom_capabilities": [
                "doc:write",
                "doc:comment",
                "qa:etl",
                "code:sync",
                "export:download",
                "docs:import_server",
            ]
        },
        headers=pm_hdr,
    )
    assert r_patch.status_code == 200, r_patch.text
    r_gp2 = client.get("/pm/team/users/de_member/permissions", headers=pm_hdr)
    assert r_gp2.json()["added_capabilities"] == ["docs:import_server"]
    assert r_gp2.json()["removed_capabilities"] == []

    # INV-IAM-03: PM cannot grant unheld non-admin capability (qa:run) -> 403 role_escalation_denied.
    r_unheld = client.patch(
        "/pm/team/users/de_member",
        json={
            "custom_capabilities": [
                "doc:write",
                "doc:comment",
                "qa:etl",
                "qa:run",
                "code:sync",
                "export:download",
            ]
        },
        headers=pm_hdr,
    )
    assert r_unheld.status_code == 403, r_unheld.text
    assert "role_escalation_denied" in r_unheld.text

    # PM cannot escalate existing member with admin_only capability -> 403.
    r_patch_priv = client.patch(
        "/pm/team/users/de_member",
        json={"custom_capabilities": ["doc:write", "gateway:admin"]},
        headers=pm_hdr,
    )
    assert r_patch_priv.status_code == 403, r_patch_priv.text

    # PM resets member back to custom role defaults -> 200.
    r_reset_pm = client.patch(
        "/pm/team/users/de_member",
        json={"reset_capabilities_to_role": True},
        headers=pm_hdr,
    )
    assert r_reset_pm.status_code == 200, r_reset_pm.text
    assert client.get("/pm/team/users/de_member/permissions", headers=pm_hdr).json()[
        "is_customized"
    ] is False

    # Deleting custom role while assigned -> 409 role_in_use.
    r_in_use = client.delete("/admin/gateway/roles/data_engineer", headers=admin_hdr)
    assert r_in_use.status_code == 409, r_in_use.text

    # PM cannot customize cross-project member -> 403.
    cross_dev = seed_account(
        "dev_proj_b",
        password=USER_PW,
        role_preset="developer",
        allowed_projects=[PROJECT_B],
    )
    r_cross = client.patch(
        f"/pm/team/users/{cross_dev['username']}",
        json={"custom_capabilities": ["doc:write", "doc:comment"]},
        headers=pm_hdr,
    )
    assert r_cross.status_code == 403, r_cross.text
    assert client.get(f"/pm/team/users/{cross_dev['username']}/permissions", headers=pm_hdr).status_code == 403

    # PM cannot customize auditor or admin -> 403.
    aud = seed_account(
        "auditor_x",
        password=USER_PW,
        role_preset="auditor",
        allowed_projects=[PROJECT_A],
    )
    assert (
        client.patch(
            f"/pm/team/users/{aud['username']}",
            json={"custom_capabilities": ["audit:read"]},
            headers=pm_hdr,
        ).status_code
        == 403
    )
    assert (
        client.patch(
            "/pm/team/users/admin",
            json={"custom_capabilities": ["doc:write"]},
            headers=pm_hdr,
        ).status_code
        == 403
    )
