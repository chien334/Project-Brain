"""Tests for GES-MCP-ROLES-BE: 10 ODC roles with tailored, least-privilege MCP toolsets."""

from __future__ import annotations

import ast
import json
import pathlib
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.db import db
from projectbrain.gateway import role_catalog, schema as gateway_schema
from projectbrain.gateway.presets import ODC_ROLE_PRESETS
from projectbrain.server.api import _filter_tools_list

from ges_helpers import make_ges_client, rotate_admin_token, seed_account

USER_PW = "McpRoleTest!1234"
PROJECT_A = "mcp-proj-alpha"


@pytest.fixture
def mcp_client(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Yield ``(TestClient, env_info)`` with an isolated SQLite Master DB."""
    with make_ges_client(monkeypatch, tmp_path) as (client, env_info):
        yield client, env_info


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _setup_admin_and_pm(client: TestClient) -> Dict[str, Any]:
    admin_token = rotate_admin_token(client, "pb_tok_admin")
    pm_spec = role_catalog.get_role("pm")
    assert pm_spec is not None
    pm = seed_account(
        "pm_alpha",
        password=USER_PW,
        role_preset="pm",
        allowed_projects=[PROJECT_A],
        allowed_tools=pm_spec["allowed_tools"],
    )
    return {
        "admin_token": admin_token,
        "admin_headers": _bearer(admin_token),
        "pm_token": pm["token"],
        "pm_headers": _bearer(pm["token"]),
    }


def _registered_mcp_tool_names() -> List[str]:
    mcp_path = pathlib.Path(__file__).resolve().parents[1] / "src" / "projectbrain" / "ai" / "mcp.py"
    tree = ast.parse(mcp_path.read_text(encoding="utf-8"))
    names: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "tool"
                ):
                    for kw in dec.keywords:
                        if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                            names.append(str(kw.value.value))
    return sorted(set(names))


def _all_catalog_tool_dicts() -> List[Dict[str, Any]]:
    return [
        {"name": item["id"], "description": item["description"]}
        for item in role_catalog.MCP_TOOL_CATALOG
    ]


# ---------------------------------------------------------------------------
# 1. Catalog Integrity & 10 Seeded ODC Init Roles
# ---------------------------------------------------------------------------


def test_mcp_tool_catalog_matches_registered_ai_mcp_tools():
    registered = set(_registered_mcp_tool_names())
    catalog_ids = {item["id"] for item in role_catalog.MCP_TOOL_CATALOG}
    assert catalog_ids == registered
    assert len(role_catalog.MCP_TOOL_CATALOG) == 64

    group_ids = [g["id"] for g in role_catalog.MCP_TOOL_GROUPS]
    assert group_ids == [
        "codegraph_read",
        "codegraph_write",
        "documents_rag",
        "memory_learning",
        "ba_pm_governance",
        "qa_testing",
        "system_admin",
    ]
    valid_groups = set(group_ids)
    for item in role_catalog.MCP_TOOL_CATALOG:
        assert set(item.keys()) == {"id", "group", "label", "description", "access", "admin_only"}
        assert item["group"] in valid_groups
        assert item["access"] in {"read", "write", "admin"}
        assert isinstance(item["admin_only"], bool)
    assert "projectbrain_toggle_plugin" in role_catalog.ADMIN_ONLY_MCP_TOOL_IDS
    assert "projectbrain_delete_all" in role_catalog.ADMIN_ONLY_MCP_TOOL_IDS
    assert len(ODC_ROLE_PRESETS) == 8


def test_ten_init_roles_seeded_with_distinct_tailored_mcp_toolsets(mcp_client):
    client, _ = mcp_client
    ctx = _setup_admin_and_pm(client)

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

    # admin="*" and auditor="__none__"
    assert by_id["admin"]["allowed_tools"] == "*"
    assert by_id["admin"]["mcp_tools"] == ["*"]
    assert by_id["auditor"]["allowed_tools"] == "__none__"
    assert by_id["auditor"]["mcp_tools"] == []

    # Non-admin roles NEVER default to "*" and contain only valid non-admin tools.
    codegraph_write_ids = {
        t["id"] for t in role_catalog.MCP_TOOL_CATALOG if t["group"] == "codegraph_write"
    }
    qa_write_ids = {
        t["id"]
        for t in role_catalog.MCP_TOOL_CATALOG
        if t["group"] == "qa_testing" and t["access"] == "write"
    }
    for rid in ("pm", "tech_lead", "ba", "developer", "dev_fe", "dev_be", "qc", "trainee"):
        role = by_id[rid]
        assert role["is_system"] is True
        assert role["allowed_tools"] not in ("*", "__none__", "")
        tools = set(role["mcp_tools"])
        assert tools.issubset(role_catalog.ALL_MCP_TOOL_IDS), f"Invalid tools on {rid}"
        assert tools.isdisjoint(role_catalog.ADMIN_ONLY_MCP_TOOL_IDS), (
            f"Admin-only tools leaked onto {rid}: {tools & role_catalog.ADMIN_ONLY_MCP_TOOL_IDS}"
        )

    # Distinct least-privilege boundaries per role.
    assert set(by_id["pm"]["mcp_tools"]).isdisjoint(codegraph_write_ids)
    assert "projectbrain_delete" not in by_id["pm"]["mcp_tools"]
    assert "projectbrain_query_rtm" in by_id["pm"]["mcp_tools"]
    assert "projectbrain_get_release_readiness" in by_id["pm"]["mcp_tools"]

    assert codegraph_write_ids.issubset(set(by_id["tech_lead"]["mcp_tools"]))
    assert set(by_id["ba"]["mcp_tools"]).isdisjoint(codegraph_write_ids)
    assert set(by_id["ba"]["mcp_tools"]).isdisjoint(qa_write_ids)
    assert "projectbrain_query_rtm" in by_id["ba"]["mcp_tools"]

    assert "projectbrain_rollback_document_version" not in by_id["developer"]["mcp_tools"]
    assert "projectbrain_delete" not in by_id["developer"]["mcp_tools"]
    assert "projectbrain_v3_rca_triage" in by_id["developer"]["mcp_tools"]

    assert by_id["dev_fe"]["creatable_by_pm"] is True
    assert by_id["dev_fe"]["base_role"] == "collaborator"
    assert by_id["dev_be"]["creatable_by_pm"] is True
    assert by_id["dev_be"]["base_role"] == "collaborator"
    assert len(by_id["dev_fe"]["mcp_tools"]) < len(by_id["dev_be"]["mcp_tools"])
    assert "projectbrain_database_topology" not in by_id["dev_fe"]["mcp_tools"]
    assert "projectbrain_database_topology" in by_id["dev_be"]["mcp_tools"]
    assert "projectbrain_store" in by_id["dev_be"]["mcp_tools"]
    assert "projectbrain_sync_graphify" in by_id["dev_fe"]["mcp_tools"]

    assert set(by_id["qc"]["mcp_tools"]).isdisjoint(codegraph_write_ids)
    assert "projectbrain_v3_plan_test_dag" in by_id["qc"]["mcp_tools"]
    assert "projectbrain_get_uat_status" in by_id["qc"]["mcp_tools"]

    # Trainee strictly read-only.
    expected_trainee = {
        "projectbrain_query_codegraph",
        "projectbrain_query_graphify",
        "projectbrain_hybrid_query",
        "projectbrain_list_sources",
        "projectbrain_discover_documents",
        "projectbrain_get_document_content",
        "projectbrain_query",
        "projectbrain_query_learned_rules",
        "projectbrain_get_project_pitfalls",
    }
    assert set(by_id["trainee"]["mcp_tools"]) == expected_trainee
    for t in by_id["trainee"]["mcp_tools"]:
        meta = next(x for x in role_catalog.MCP_TOOL_CATALOG if x["id"] == t)
        assert meta["access"] == "read", f"Non-read tool on trainee: {t}"

    # M8 v2 pitfalls read granted across read-capable roles; report_mistake restricted to write roles.
    for rid in ("pm", "tech_lead", "ba", "developer", "dev_fe", "dev_be", "qc", "trainee"):
        assert "projectbrain_get_project_pitfalls" in by_id[rid]["mcp_tools"]
    for rid in ("pm", "tech_lead", "developer", "dev_fe", "dev_be", "qc"):
        assert "projectbrain_report_mistake" in by_id[rid]["mcp_tools"]
    for rid in ("ba", "trainee", "auditor"):
        assert "projectbrain_report_mistake" not in by_id[rid]["mcp_tools"]

    # Catalog endpoints expose mcp_tool_catalog & mcp_tool_groups (PM excludes admin_only).
    r_adm = client.get("/admin/gateway/roles", headers=ctx["admin_headers"])
    assert r_adm.status_code == 200, r_adm.text
    assert len(r_adm.json()["mcp_tool_catalog"]) == 64
    assert len(r_adm.json()["mcp_tool_groups"]) == 7

    r_cat = client.get("/admin/gateway/roles/permissions-catalog", headers=ctx["admin_headers"])
    assert r_cat.status_code == 200, r_cat.text
    assert len(r_cat.json()["mcp_tool_catalog"]) == 64
    assert len(r_cat.json()["mcp_tool_groups"]) == 7

    r_pm = client.get("/pm/team/presets", headers=ctx["pm_headers"])
    assert r_pm.status_code == 200, r_pm.text
    pm_catalog = r_pm.json()["mcp_tool_catalog"]
    assert len(pm_catalog) == 64 - len(role_catalog.ADMIN_ONLY_MCP_TOOL_IDS)
    assert all(not item["admin_only"] for item in pm_catalog)
    pm_role_ids = [r["role_id"] for r in r_pm.json()["roles"]]
    assert "dev_fe" in pm_role_ids and "dev_be" in pm_role_ids


def test_seed_default_roles_upgrades_untouched_legacy_rows_without_clobbering_admin_edits(
    mcp_client, monkeypatch: pytest.MonkeyPatch
):
    _, _ = mcp_client
    # Simulate legacy untouched rows (updated_by='system_seed' / NULL) and one admin-edited row.
    db.execute(
        "UPDATE role_definitions SET allowed_tools = '*', updated_by = NULL WHERE role_id = 'pm'"
    )
    db.execute(
        "UPDATE role_definitions SET allowed_tools = '*', updated_by = 'system_seed' WHERE role_id = 'developer'"
    )
    db.execute(
        "UPDATE role_definitions SET allowed_tools = ?, updated_by = 'system_seed' WHERE role_id = 'trainee'",
        ("memory_search,codegraph_query,graphify_query,doc_list_accessible,doc_read_approved",),
    )
    db.execute(
        "UPDATE role_definitions SET allowed_tools = 'projectbrain_query', updated_by = 'admin' WHERE role_id = 'ba'"
    )
    db.commit()

    # Calling seed_default_roles directly upgrades all 3 untouched legacy rows (not admin-edited ba).
    upgraded = role_catalog.seed_default_roles(force_reset=False)
    assert upgraded == 3

    # Simulated restart (ensure_gateway_schema -> seed_default_roles) is idempotent.
    monkeypatch.setattr(gateway_schema, "_ensured_conn", None)
    monkeypatch.setattr(gateway_schema, "_ensured_db_url", None)
    gateway_schema.ensure_gateway_schema()
    assert role_catalog.seed_default_roles(force_reset=False) == 0

    pm_after = role_catalog.get_role("pm")
    dev_after = role_catalog.get_role("developer")
    tr_after = role_catalog.get_role("trainee")
    ba_after = role_catalog.get_role("ba")
    assert pm_after is not None and pm_after["allowed_tools"] != "*"
    assert dev_after is not None and dev_after["allowed_tools"] != "*"
    assert tr_after is not None and "projectbrain_query_codegraph" in tr_after["mcp_tools"]
    # Admin edit MUST remain untouched!
    assert ba_after is not None and ba_after["allowed_tools"] == "projectbrain_query"


# ---------------------------------------------------------------------------
# 2. Live /mcp-http & /mcp/sse Tool Filtering via _filter_tools_list()
# ---------------------------------------------------------------------------


def test_filter_tools_list_enforces_tailored_role_mcp_sets(mcp_client):
    _, _ = mcp_client
    all_tools = _all_catalog_tool_dicts()
    annotated_tools = [
        {
            **t,
            **(
                {"annotations": {"readOnlyHint": True}}
                if t["name"] == "projectbrain_query_learned_rules"
                else {}
            ),
        }
        for t in all_tools
    ]

    for role_id in ("dev_fe", "dev_be", "ba", "qc"):
        role = role_catalog.get_role(role_id)
        assert role is not None
        exposed = _filter_tools_list(all_tools, role["base_role"], role["allowed_tools"])
        exposed_names = {t["name"] for t in exposed}
        assert exposed_names == set(role["mcp_tools"]), f"Mismatch for {role_id}"
        assert exposed_names.isdisjoint(role_catalog.ADMIN_ONLY_MCP_TOOL_IDS)

    # Trainee (base_role=reader): with readOnlyHint=True on learned_rules all 8 read-only tools appear;
    # without annotations api.py's conservative "learn" keyword check strips learned_rules leaving 7 read-only tools.
    trainee_role = role_catalog.get_role("trainee")
    assert trainee_role is not None
    exposed_annotated = {
        t["name"]
        for t in _filter_tools_list(annotated_tools, "reader", trainee_role["allowed_tools"])
    }
    assert exposed_annotated == set(trainee_role["mcp_tools"])
    exposed_plain = {
        t["name"]
        for t in _filter_tools_list(all_tools, "reader", trainee_role["allowed_tools"])
    }
    assert exposed_plain == set(trainee_role["mcp_tools"]) - {"projectbrain_query_learned_rules"}

    # Auditor receives empty list.
    auditor_role = role_catalog.get_role("auditor")
    assert auditor_role is not None
    assert _filter_tools_list(all_tools, "reader", auditor_role["allowed_tools"]) == []

    # Admin receives all 64 tools.
    admin_exposed = _filter_tools_list(all_tools, "admin", "*")
    assert len(admin_exposed) == 64


# ---------------------------------------------------------------------------
# 3. PAT Inheritance, Onboarding Kit, Per-User Customization & Propagation
# ---------------------------------------------------------------------------


def test_pat_and_onboarding_kit_inherit_role_allowed_tools_and_propagate_updates(mcp_client):
    client, _ = mcp_client
    ctx = _setup_admin_and_pm(client)
    pm_hdr = ctx["pm_headers"]
    admin_hdr = ctx["admin_headers"]

    # PM creates dev_fe, dev_be, and qc users (PM's own toolset does NOT strip QC/Dev tools!).
    for uname, r_preset in (
        ("fe_alice", "dev_fe"),
        ("be_bob", "dev_be"),
        ("qc_carol", "qc"),
    ):
        role_def = role_catalog.get_role(r_preset)
        assert role_def is not None
        r_create = client.post(
            "/pm/team/users",
            json={
                "username": uname,
                "password": USER_PW,
                "role_preset": r_preset,
                "allowed_projects": [PROJECT_A],
                "issue_pat": True,
            },
            headers=pm_hdr,
        )
        assert r_create.status_code == 201, r_create.text
        created = r_create.json()
        assert created["user"]["allowed_tools"] == role_def["allowed_tools"]
        assert created["key"]["allowed_tools"] == role_def["allowed_tools"]
        assert created["key"]["allowed_tools"] != "*"

    # Mint an additional PAT via /pm/team/users/{u}/keys -> inherits exact dev_fe tools.
    dev_fe_def = role_catalog.get_role("dev_fe")
    assert dev_fe_def is not None
    r_key = client.post(
        "/pm/team/users/fe_alice/keys",
        json={"key_type": "pat", "project_id": PROJECT_A, "name": "codevista-fe"},
        headers=pm_hdr,
    )
    assert r_key.status_code == 201, r_key.text
    assert r_key.json()["key"]["allowed_tools"] == dev_fe_def["allowed_tools"]
    assert r_key.json()["key"]["allowed_tools"] != "*"

    # Also seed a revoked key to prove customization only updates ACTIVE keys.
    db.execute(
        """
        INSERT INTO auth_api_keys (
            key_id, key_prefix, token_hash, name, username, role_scope,
            allowed_tools, allowed_projects, expires_at, last_used_at, created_at, revoked_at
        ) VALUES ('key_revoked_fe', 'pb_pat_rev...', 'hash_rev_fe', 'old', 'fe_alice', 'collaborator',
                  'projectbrain_query', ?, 9999999999, NULL, 1000, 2000)
        """,
        (PROJECT_A,),
    )
    db.commit()

    # Onboarding kit (?include_token=true) for fe_alice inherits dev_fe's exact tools!
    r_login = client.post("/auth/login", json={"username": "fe_alice", "password": USER_PW})
    assert r_login.status_code == 200, r_login.text
    fe_sess_hdr = _bearer(r_login.json()["session_token"])
    r_kit = client.get(
        f"/pm/projects/{PROJECT_A}/onboarding-kit?include_token=true",
        headers=fe_sess_hdr,
    )
    assert r_kit.status_code == 200, r_kit.text
    kit = r_kit.json()
    assert kit["role_preset"] == "dev_fe"
    assert kit["allowed_tools"] == dev_fe_def["allowed_tools"]
    assert kit["allowed_mcp_tools"] == dev_fe_def["mcp_tools"]
    assert kit["issued_key"]["allowed_tools"] == dev_fe_def["allowed_tools"]
    assert kit["issued_key"]["allowed_tools"] != "*"

    # Admin customizes fe_alice's mcp_tools ONLY (without overwriting existing capabilities).
    r_cap_setup = client.put(
        "/admin/gateway/users/fe_alice/permissions",
        json={"capabilities": ["doc:write", "doc:comment", "copilot:ask"]},
        headers=admin_hdr,
    )
    assert r_cap_setup.status_code == 200, r_cap_setup.text

    custom_fe_tools = ["projectbrain_query_codegraph", "projectbrain_query_graphify", "projectbrain_database_topology"]
    r_adm_put = client.put(
        "/admin/gateway/users/fe_alice/permissions",
        json={"mcp_tools": custom_fe_tools},
        headers=admin_hdr,
    )
    assert r_adm_put.status_code == 200, r_adm_put.text
    adm_body = r_adm_put.json()
    assert adm_body["is_mcp_customized"] is True
    assert adm_body["added_mcp_tools"] == ["projectbrain_database_topology"]
    assert "projectbrain_sync_graphify" in adm_body["removed_mcp_tools"]
    assert adm_body["mcp_tools"] == custom_fe_tools
    assert adm_body["effective_mcp_tools"] == custom_fe_tools
    # Existing custom capabilities preserved!
    assert adm_body["effective_capabilities"] == ["doc:write", "doc:comment", "copilot:ask"]

    expected_csv = ",".join(custom_fe_tools)
    acct_row = db.fetchone("SELECT allowed_tools FROM mcp_accounts WHERE username = 'fe_alice'")
    assert acct_row is not None and acct_row["allowed_tools"] == expected_csv
    active_keys = db.fetchall(
        "SELECT allowed_tools FROM auth_api_keys WHERE username = 'fe_alice' AND revoked_at IS NULL"
    )
    assert len(active_keys) >= 3
    assert all(k["allowed_tools"] == expected_csv for k in active_keys)
    rev_key = db.fetchone("SELECT allowed_tools FROM auth_api_keys WHERE key_id = 'key_revoked_fe'")
    assert rev_key is not None and rev_key["allowed_tools"] == "projectbrain_query"

    # PM customizes be_bob's mcp_tools via PATCH /pm/team/users/be_bob -> updates account + active PAT.
    pm_custom_tools = ["projectbrain_query_codegraph", "projectbrain_query_rtm", "projectbrain_v3_plan_test_dag"]
    r_pm_patch = client.patch(
        "/pm/team/users/be_bob",
        json={"mcp_tools": pm_custom_tools},
        headers=pm_hdr,
    )
    assert r_pm_patch.status_code == 200, r_pm_patch.text
    expected_bob_csv = ",".join(pm_custom_tools)
    assert r_pm_patch.json()["user"]["allowed_tools"] == expected_bob_csv
    assert r_pm_patch.json()["user"]["mcp_tools"] == pm_custom_tools
    bob_active = db.fetchall(
        "SELECT allowed_tools FROM auth_api_keys WHERE username = 'be_bob' AND revoked_at IS NULL"
    )
    assert len(bob_active) >= 1
    assert all(k["allowed_tools"] == expected_bob_csv for k in bob_active)

    # Reset fe_alice's MCP tools back to dev_fe role default -> propagates to active PATs!
    r_reset_mcp = client.put(
        "/admin/gateway/users/fe_alice/permissions",
        json={"reset_mcp_tools_to_role": True},
        headers=admin_hdr,
    )
    assert r_reset_mcp.status_code == 200, r_reset_mcp.text
    assert r_reset_mcp.json()["is_mcp_customized"] is False
    assert r_reset_mcp.json()["allowed_tools"] == dev_fe_def["allowed_tools"]
    fe_active_after = db.fetchall(
        "SELECT allowed_tools FROM auth_api_keys WHERE username = 'fe_alice' AND revoked_at IS NULL"
    )
    assert all(k["allowed_tools"] == dev_fe_def["allowed_tools"] for k in fe_active_after)


# ---------------------------------------------------------------------------
# 4. Security Escalation & Validation Guards
# ---------------------------------------------------------------------------


def test_pm_cannot_assign_admin_only_or_wildcard_or_unknown_mcp_tools(mcp_client):
    client, _ = mcp_client
    ctx = _setup_admin_and_pm(client)
    pm_hdr = ctx["pm_headers"]
    admin_hdr = ctx["admin_headers"]

    # Seed valid target inside PM's project.
    r_ok = client.post(
        "/pm/team/users",
        json={
            "username": "dev_guard",
            "password": USER_PW,
            "role_preset": "dev_fe",
            "allowed_projects": [PROJECT_A],
        },
        headers=pm_hdr,
    )
    assert r_ok.status_code == 201, r_ok.text

    # PM blocked from assigning admin-only tools or wildcard "*" on create and patch.
    for bad_tools in (
        ["projectbrain_query", "projectbrain_toggle_plugin"],
        ["projectbrain_delete_all"],
        ["projectbrain_ingest"],
        ["projectbrain_register_mcp"],
        ["projectbrain_register_external_mcp"],
        ["*"],
    ):
        r_create_bad = client.post(
            "/pm/team/users",
            json={
                "username": "dev_escalate",
                "password": USER_PW,
                "role_preset": "dev_fe",
                "allowed_projects": [PROJECT_A],
                "mcp_tools": bad_tools,
            },
            headers=pm_hdr,
        )
        assert r_create_bad.status_code == 403, f"Expected 403 for {bad_tools}: {r_create_bad.text}"

        r_patch_bad = client.patch(
            "/pm/team/users/dev_guard",
            json={"mcp_tools": bad_tools},
            headers=pm_hdr,
        )
        assert r_patch_bad.status_code == 403, f"Expected 403 for {bad_tools}: {r_patch_bad.text}"

    # String allowed_tools="*" also rejected with 403 for PM.
    assert (
        client.patch(
            "/pm/team/users/dev_guard",
            json={"allowed_tools": "*"},
            headers=pm_hdr,
        ).status_code
        == 403
    )

    # Unknown tool name rejected with 400 for both PM and Admin.
    r_unknown_pm = client.patch(
        "/pm/team/users/dev_guard",
        json={"mcp_tools": ["projectbrain_does_not_exist"]},
        headers=pm_hdr,
    )
    assert r_unknown_pm.status_code == 400, r_unknown_pm.text

    r_unknown_adm = client.put(
        "/admin/gateway/users/dev_guard/permissions",
        json={"mcp_tools": ["projectbrain_does_not_exist"]},
        headers=admin_hdr,
    )
    assert r_unknown_adm.status_code == 400, r_unknown_adm.text

    # Admin role create/update validates mcp_tools and locks auditor to "__none__".
    r_role_bad = client.post(
        "/admin/gateway/roles",
        json={
            "role_id": "bad_mcp_role",
            "display_name": "Bad MCP Role",
            "capabilities": ["doc:read_approved"],
            "mcp_tools": ["nonexistent_tool"],
        },
        headers=admin_hdr,
    )
    assert r_role_bad.status_code == 400, r_role_bad.text

    r_role_ok = client.post(
        "/admin/gateway/roles",
        json={
            "role_id": "mobile_fe",
            "display_name": "Mobile FE",
            "base_role": "collaborator",
            "creatable_by_pm": True,
            "capabilities": ["doc:write", "copilot:ask"],
            "mcp_tools": ["projectbrain_query_codegraph", "projectbrain_query_graphify"],
        },
        headers=admin_hdr,
    )
    assert r_role_ok.status_code == 201, r_role_ok.text
    assert r_role_ok.json()["role"]["allowed_tools"] == "projectbrain_query_codegraph,projectbrain_query_graphify"
    assert r_role_ok.json()["role"]["mcp_tools"] == [
        "projectbrain_query_codegraph",
        "projectbrain_query_graphify",
    ]

    r_aud = client.patch(
        "/admin/gateway/roles/auditor",
        json={"mcp_tools": ["projectbrain_query"]},
        headers=admin_hdr,
    )
    assert r_aud.status_code == 200, r_aud.text
    assert r_aud.json()["role"]["allowed_tools"] == "__none__"
    assert r_aud.json()["role"]["mcp_tools"] == []
