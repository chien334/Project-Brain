"""M9 REST API & Security Middleware Test Suite (`routes/doc_scope.py`, `api.py`, `docs_governance.py`).

Verifies:
- GET/POST/DELETE /dms/acl (admin & pm only, 403 for dev/client, verified granted_by_username)
- PUT/GET /dms/governance-policy with `enforce_doc_acl=True`
- GET /dms/my-accessible-docs (ACL filtering, deny-overrides, approved_only for client)
- POST /dms/discover (never leaks unauthorized or unapproved client docs)
- Working Sets CRUD: create, 403 on unauthorized doc, 409 duplicate, list, detail, patch,
  activate, deactivate (both `/deactivate` and `/{ws_id}/deactivate`), live `revoked_count`
  after ACL revocation, and delete
- `portal:only` (`client`) middleware allowlist on `/dms/my-accessible-docs`, `/dms/discover`,
  and own `/dms/working-sets`, while blocked 403 on `/dms/acl`, `/dms/baselines`,
  `/dms/templates`, and `/dms/governance-policy`
- `_is_write_tool("projectbrain_manage_working_set")` and sanitized 500 correlation_id
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import doc_governance as gov
from projectbrain.graphify_engine import doc_scope_engine as dse
from projectbrain.graphify_engine import doc_versioning
from projectbrain.graphify_engine.v31_contracts import (
    register_audit_hook,
    reset_v31_contracts,
)
from projectbrain.plugins import reset_default_registry
from projectbrain.server import api as server_api
from projectbrain.server.api import _is_write_tool, create_app
from projectbrain.server.routes import auth as auth_routes


@pytest.fixture(autouse=True)
def isolated_doc_scope_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_multi_db = getattr(env, "multi_db_enabled", True)
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_GRAPH_DB_PATH",
        "OM_GRAPH_DB_PATH",
        "PB_DOC_BLOB_ROOT",
        "PB_DOC_BLOBS_DIR",
        "PB_MULTI_DB_ENABLED",
        "OM_MULTI_DB_ENABLED",
        "OM_EMBED_PROVIDER",
        "PB_REQUIRE_REST_AUTH",
        "PB_REQUIRE_DOC_APPROVAL",
        "PB_READ_ONLY",
        "OM_READ_ONLY",
        "PB_CLIENT_WRITE_RATE_LIMIT",
        "PB_CLIENT_WRITE_WINDOW_SECONDS",
    )
    orig_env = {k: os.environ.get(k) for k in env_keys}

    temp_db_path = tmp_path / "doc_scope_routes.sqlite"
    blobs_dir = tmp_path / "doc_blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("PB_DB_PATH", str(temp_db_path))
    monkeypatch.setenv("OM_DB_PATH", str(temp_db_path))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(temp_db_path))
    monkeypatch.setenv("OM_GRAPH_DB_PATH", str(temp_db_path))
    monkeypatch.setenv("PB_DOC_BLOB_ROOT", str(blobs_dir))
    monkeypatch.setenv("PB_DOC_BLOBS_DIR", str(blobs_dir))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_EMBED_PROVIDER", "synthetic")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setenv("PB_REQUIRE_DOC_APPROVAL", "false")
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("OM_READ_ONLY", "false")
    monkeypatch.setenv("PB_CLIENT_WRITE_RATE_LIMIT", "100")
    monkeypatch.setenv("PB_CLIENT_WRITE_WINDOW_SECONDS", "60")

    monkeypatch.setattr(env, "database_url", f"sqlite:///{temp_db_path}")
    monkeypatch.setattr(env, "db_path", str(temp_db_path))
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "require_rest_auth", True)

    tenant_manager.reset()
    reset_default_registry()
    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    tenant_manager.bind_master_db(db)
    tenant_manager.ensure_master_catalog()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)

    try:
        yield temp_db_path
    finally:
        tenant_manager.reset()
        reset_default_registry()
        reset_v31_contracts()
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.multi_db_enabled = orig_multi_db
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.require_rest_auth = orig_require_rest
        for key, prev_val in orig_env.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


def _seed_account(
    client: TestClient,
    username: str,
    token: str,
    role: str,
    *,
    persona: str | None = None,
    allowed_personas: List[str] | None = None,
    allowed_projects: str = "*",
) -> Dict[str, str]:
    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    res = client.post(
        "/auth/accounts",
        json={
            "username": username,
            "token": token,
            "role": role,
            "allowed_projects": allowed_projects,
            "allowed_tools": "*",
            "password": "StrongPassword123!",
        },
        headers=admin_hdr,
    )
    assert res.status_code == 200, res.text
    if persona is not None:
        rp = client.put(
            f"/auth/personas/{username}",
            json={
                "primary_persona": persona,
                "allowed_personas": allowed_personas or [persona],
            },
            headers=admin_hdr,
        )
        assert rp.status_code == 200, rp.text
    return {"Authorization": f"Bearer {token}"}


async def _seed_doc(
    project_id: str,
    doc_key: str,
    title: str,
    markdown: str,
    *,
    doc_role: str = "spec",
    folder_path: str = "/specs",
    approved: bool = True,
) -> None:
    await doc_versioning.ingest_document_versioned(
        filename=f"{doc_key}.md",
        file_bytes=markdown.encode("utf-8"),
        project_id=project_id,
        branch="main",
        doc_key=doc_key,
        doc_version="v1",
        doc_role=doc_role,
        title=title,
        folder_path=folder_path,
        initial_status="draft",
    )
    await doc_versioning.activate_document_version(
        project_id=project_id,
        doc_key=doc_key,
        version="v1",
        branch="main",
        approval_status="approved" if approved else "draft",
        approved_by="admin" if approved else None,
    )


@pytest.mark.asyncio
async def test_doc_acl_policy_accessible_docs_and_discover_end_to_end():
    app = create_app()
    client = TestClient(app)

    proj = "proj_m9_acl"
    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    pm_hdr = _seed_account(
        client, "pm_alice", "pb_tok_pm_alice", "collaborator",
        persona="pm", allowed_projects=proj,
    )
    dev_hdr = _seed_account(
        client, "dev_bob", "pb_tok_dev_bob", "collaborator",
        persona="developer", allowed_projects=proj,
    )

    await _seed_doc(
        proj,
        "payments_api",
        "Payments API Specification",
        "# Payments API\n\n## Refund Webhook\nIdempotent refund webhook retries and HMAC validation.\n",
        doc_role="spec",
        folder_path="/payments",
        approved=True,
    )
    await _seed_doc(
        proj,
        "payroll_secret",
        "Executive Payroll Secrets",
        "# Executive Payroll\n\n## Confidential Compensation\nTop secret executive bonus and refund ledger.\n",
        doc_role="architecture",
        folder_path="/hr/secret",
        approved=True,
    )
    await _seed_doc(
        proj,
        "payments_deny_me",
        "Payments Internal Audit",
        "# Payments Internal Audit\n\n## Restricted Ledger\nInternal audit findings for refund webhook.\n",
        doc_role="spec",
        folder_path="/payments/audit",
        approved=True,
    )

    # 1. Enable enforce_doc_acl via PUT /dms/governance-policy
    r_pol = client.put(
        "/dms/governance-policy",
        json={"project_id": proj, "enforce_doc_acl": True},
        headers=pm_hdr,
    )
    assert r_pol.status_code == 200, r_pol.text
    assert r_pol.json()["policy"]["enforce_doc_acl"] is True

    r_pol_get = client.get(f"/dms/governance-policy?project_id={proj}", headers=pm_hdr)
    assert r_pol_get.status_code == 200
    assert r_pol_get.json()["policy"]["enforce_doc_acl"] is True

    # Non-admin/pm (developer) blocked 403 on GET/POST/DELETE /dms/acl
    assert client.get(f"/dms/acl?project_id={proj}", headers=dev_hdr).status_code == 403
    assert (
        client.post(
            "/dms/acl",
            json={
                "project_id": proj,
                "subject_type": "username",
                "subject_value": "dev_bob",
                "target_type": "doc_key",
                "target_value": "payroll_secret",
            },
            headers=dev_hdr,
        ).status_code
        == 403
    )

    # Mandatory project_id check
    assert client.get("/dms/acl", headers=pm_hdr).status_code == 400
    assert client.get("/dms/my-accessible-docs", headers=dev_hdr).status_code == 400

    # Before any allow rules, dev_bob sees 0 docs under enforce_doc_acl=True
    r_empty = client.get(f"/dms/my-accessible-docs?project_id={proj}", headers=dev_hdr)
    assert r_empty.status_code == 200, r_empty.text
    body_empty = r_empty.json()
    assert body_empty["total_project_docs"] == 3
    assert body_empty["authorized_docs_count"] == 0
    assert body_empty["restricted"] is True
    assert body_empty["acl_mode"] == "allow_list_enforced"
    assert body_empty["documents"] == []

    # 2. PM grants folder_prefix=/payments allow + explicit deny on payments_deny_me
    r_allow = client.post(
        "/dms/acl",
        json={
            "project_id": proj,
            "subject_type": "username",
            "subject_value": "dev_bob",
            "target_type": "folder_prefix",
            "target_value": "/payments",
            "effect": "allow",
            "access_level": "read",
            "notes": "Payments team scope",
        },
        headers=pm_hdr,
    )
    assert r_allow.status_code == 200, r_allow.text
    allow_rule = r_allow.json()["rule"]
    assert allow_rule["granted_by_username"] == "pm_alice"
    allow_rule_id = allow_rule["id"]

    r_deny = client.post(
        "/dms/acl",
        json={
            "project_id": proj,
            "subject_type": "username",
            "subject_value": "dev_bob",
            "target_type": "doc_key",
            "target_value": "payments_deny_me",
            "effect": "deny",
        },
        headers=admin_hdr,
    )
    assert r_deny.status_code == 200, r_deny.text
    assert r_deny.json()["rule"]["granted_by_username"] == "admin"

    # List ACL rules
    r_list_acl = client.get(
        f"/dms/acl?project_id={proj}&subject_type=username&subject_value=dev_bob",
        headers=pm_hdr,
    )
    assert r_list_acl.status_code == 200
    assert r_list_acl.json()["total"] == 2

    # 3. dev_bob sees ONLY payments_api (deny overrides allow; payroll_secret excluded)
    r_acc = client.get(f"/dms/my-accessible-docs?project_id={proj}", headers=dev_hdr)
    assert r_acc.status_code == 200, r_acc.text
    acc_data = r_acc.json()
    assert acc_data["total_project_docs"] == 3
    assert acc_data["authorized_docs_count"] == 1
    assert [d["doc_key"] for d in acc_data["documents"]] == ["payments_api"]

    # 4. POST /dms/discover NEVER leaks unauthorized docs even on exact keyword match
    r_disc_secret = client.post(
        "/dms/discover",
        json={"project_id": proj, "query": "Executive Payroll Confidential Compensation"},
        headers=dev_hdr,
    )
    assert r_disc_secret.status_code == 200, r_disc_secret.text
    disc_secret = r_disc_secret.json()
    assert disc_secret["authorized_docs_count"] == 1
    assert disc_secret["candidates"] == []
    assert disc_secret["matches"] == []

    r_disc_ok = client.post(
        "/dms/discover",
        json={"project_id": proj, "query": "refund webhook", "top_k": 10},
        headers=dev_hdr,
    )
    assert r_disc_ok.status_code == 200, r_disc_ok.text
    disc_ok = r_disc_ok.json()
    assert [c["doc_key"] for c in disc_ok["candidates"]] == ["payments_api"]
    assert [m["doc_key"] for m in disc_ok["matches"]] == ["payments_api"]

    # 5. Revoke allow rule via DELETE /dms/acl/{rule_id}
    assert client.delete(f"/dms/acl/{allow_rule_id}?project_id={proj}", headers=dev_hdr).status_code == 403
    r_del = client.delete(f"/dms/acl/{allow_rule_id}?project_id={proj}", headers=pm_hdr)
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["revoked"] is True

    # Unknown rule_id -> 404
    assert client.delete(f"/dms/acl/acl_missing?project_id={proj}", headers=pm_hdr).status_code == 404

    # After revoke, dev_bob has 0 accessible docs again
    r_after_rev = client.get(f"/dms/my-accessible-docs?project_id={proj}", headers=dev_hdr)
    assert r_after_rev.status_code == 200
    assert r_after_rev.json()["authorized_docs_count"] == 0


@pytest.mark.asyncio
async def test_working_sets_full_crud_revoked_count_and_activation():
    app = create_app()
    client = TestClient(app)

    proj = "proj_m9_ws"
    pm_hdr = _seed_account(
        client, "pm_ws", "pb_tok_pm_ws", "collaborator",
        persona="pm", allowed_projects=proj,
    )
    dev_hdr = _seed_account(
        client, "dev_ws", "pb_tok_dev_ws", "collaborator",
        persona="developer", allowed_projects=proj,
    )
    other_dev_hdr = _seed_account(
        client, "dev_other", "pb_tok_dev_other", "collaborator",
        persona="developer", allowed_projects=proj,
    )

    await _seed_doc(proj, "doc_alpha", "Alpha Spec", "# Alpha\nCore billing flow.\n", approved=True)
    await _seed_doc(proj, "doc_beta", "Beta Spec", "# Beta\nCheckout flow.\n", approved=True)
    await _seed_doc(proj, "doc_secret", "Secret Spec", "# Secret\nRestricted roadmap.\n", approved=True)

    assert (
        client.put(
            "/dms/governance-policy",
            json={"project_id": proj, "enforce_doc_acl": True},
            headers=pm_hdr,
        ).status_code
        == 200
    )

    r_grant_a = client.post(
        "/dms/acl",
        json={
            "project_id": proj,
            "subject_type": "username",
            "subject_value": "dev_ws",
            "target_type": "doc_key",
            "target_value": "doc_alpha",
            "effect": "allow",
        },
        headers=pm_hdr,
    )
    assert r_grant_a.status_code == 200
    r_grant_b = client.post(
        "/dms/acl",
        json={
            "project_id": proj,
            "subject_type": "username",
            "subject_value": "dev_ws",
            "target_type": "doc_key",
            "target_value": "doc_beta",
            "effect": "allow",
        },
        headers=pm_hdr,
    )
    assert r_grant_b.status_code == 200
    rule_b_id = r_grant_b.json()["rule"]["id"]

    # 1. Creating a working set containing an unauthorized doc -> 403
    r_unauth = client.post(
        "/dms/working-sets",
        json={
            "project_id": proj,
            "name": "Bad Set",
            "doc_keys": ["doc_alpha", "doc_secret"],
        },
        headers=dev_hdr,
    )
    assert r_unauth.status_code == 403, r_unauth.text

    # 2. Create working set 1 with authorized docs -> 200 & active
    r_ws1 = client.post(
        "/dms/working-sets",
        json={
            "project_id": proj,
            "name": "Sprint Focus",
            "description": "Billing + checkout",
            "doc_keys": ["doc_alpha", "doc_beta"],
            "activate": True,
        },
        headers=dev_hdr,
    )
    assert r_ws1.status_code == 200, r_ws1.text
    ws1 = r_ws1.json()["working_set"]
    ws1_id = ws1["id"]
    assert ws1["is_active"] is True
    assert ws1["effective_docs_count"] == 2
    assert ws1["revoked_count"] == 0

    # Duplicate name for same user -> 409
    assert (
        client.post(
            "/dms/working-sets",
            json={"project_id": proj, "name": "Sprint Focus", "doc_keys": ["doc_alpha"]},
            headers=dev_hdr,
        ).status_code
        == 409
    )

    # Another non-admin user cannot view or patch private working set -> 403
    assert client.get(f"/dms/working-sets/{ws1_id}?project_id={proj}", headers=other_dev_hdr).status_code == 403
    assert (
        client.patch(
            f"/dms/working-sets/{ws1_id}",
            json={"project_id": proj, "name": "Hijacked"},
            headers=other_dev_hdr,
        ).status_code
        == 403
    )

    # 3. Create working set 2 (not active), then activate it -> ws1 deactivated
    r_ws2 = client.post(
        "/dms/working-sets",
        json={
            "project_id": proj,
            "name": "Alpha Only",
            "doc_keys": ["doc_alpha"],
            "activate": False,
        },
        headers=dev_hdr,
    )
    assert r_ws2.status_code == 200
    ws2_id = r_ws2.json()["id"]
    assert r_ws2.json()["is_active"] is False

    r_act = client.post(
        f"/dms/working-sets/{ws2_id}/activate",
        json={"project_id": proj},
        headers=dev_hdr,
    )
    assert r_act.status_code == 200, r_act.text
    assert r_act.json()["is_active"] is True

    # Deactivate via POST /dms/working-sets/deactivate
    r_deact1 = client.post(
        "/dms/working-sets/deactivate",
        json={"project_id": proj},
        headers=dev_hdr,
    )
    assert r_deact1.status_code == 200, r_deact1.text
    assert r_deact1.json()["deactivated"] is True
    assert ws2_id in r_deact1.json()["deactivated_ids"]

    # Re-activate ws1 and deactivate via POST /dms/working-sets/{ws_id}/deactivate (using X-PB-Project-Id header like UI)
    assert (
        client.post(
            f"/dms/working-sets/{ws1_id}/activate",
            json={"project_id": proj},
            headers=dev_hdr,
        ).status_code
        == 200
    )
    r_deact2 = client.post(
        f"/dms/working-sets/{ws1_id}/deactivate",
        headers={**dev_hdr, "X-PB-Project-Id": proj},
    )
    assert r_deact2.status_code == 200, r_deact2.text
    assert r_deact2.json()["deactivated"] is True
    assert ws1_id in r_deact2.json()["deactivated_ids"]

    # 4. PATCH working set metadata
    r_patch = client.patch(
        f"/dms/working-sets/{ws1_id}",
        json={"project_id": proj, "description": "Updated focus description"},
        headers=dev_hdr,
    )
    assert r_patch.status_code == 200, r_patch.text
    assert r_patch.json()["description"] == "Updated focus description"

    # 5. PM revokes doc_beta ACL -> ws1 live hydration shows revoked_count == 1
    assert client.delete(f"/dms/acl/{rule_b_id}?project_id={proj}", headers=pm_hdr).status_code == 200
    r_ws1_detail = client.get(f"/dms/working-sets/{ws1_id}?project_id={proj}", headers=dev_hdr)
    assert r_ws1_detail.status_code == 200, r_ws1_detail.text
    detail = r_ws1_detail.json()
    assert detail["revoked_count"] == 1
    assert detail["revoked_or_unauthorized_doc_keys"] == ["doc_beta"]
    assert detail["effective_doc_keys"] == ["doc_alpha"]
    assert detail["effective_docs_count"] == 1

    # 6. DELETE working set -> 200, subsequent GET -> 404
    r_del = client.delete(f"/dms/working-sets/{ws1_id}?project_id={proj}", headers=dev_hdr)
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["deleted"] is True
    assert client.get(f"/dms/working-sets/{ws1_id}?project_id={proj}", headers=dev_hdr).status_code == 404


@pytest.mark.asyncio
async def test_client_portal_only_permissions_isolation_and_write_tool_guard():
    app = create_app()
    client = TestClient(app)

    proj = "proj_m9_cli"
    pm_hdr = _seed_account(
        client, "pm_cli", "pb_tok_pm_cli", "collaborator",
        persona="pm", allowed_projects=proj,
    )
    # Unprofiled reader -> Q4 Option A client persona with portal:only
    cli_hdr = _seed_account(
        client, "client_u1", "pb_tok_client_u1", "reader",
        allowed_projects=proj,
    )

    await _seed_doc(
        proj,
        "approved_guide",
        "Client Onboarding Guide",
        "# Client Guide\n\n## Onboarding\nApproved customer onboarding workflow.\n",
        approved=True,
    )
    await _seed_doc(
        proj,
        "draft_internal",
        "Internal Draft Guide",
        "# Internal Draft\n\n## Onboarding\nUnreleased internal draft pricing.\n",
        approved=False,
    )

    # PM creates an internal shared working set (client must NOT see or read it)
    r_pm_ws = client.post(
        "/dms/working-sets",
        json={
            "project_id": proj,
            "name": "Internal Team Set",
            "doc_keys": ["approved_guide"],
            "is_shared": True,
        },
        headers=pm_hdr,
    )
    assert r_pm_ws.status_code == 200
    pm_ws_id = r_pm_ws.json()["id"]

    # 1. Client ALLOWED on GET /dms/my-accessible-docs (sees ONLY approved doc, never draft!)
    r_acc = client.get(f"/dms/my-accessible-docs?project_id={proj}", headers=cli_hdr)
    assert r_acc.status_code == 200, r_acc.text
    assert [d["doc_key"] for d in r_acc.json()["documents"]] == ["approved_guide"]

    # 2. Client ALLOWED on POST /dms/discover (never returns draft doc!)
    r_disc = client.post(
        "/dms/discover",
        json={"project_id": proj, "query": "Onboarding"},
        headers=cli_hdr,
    )
    assert r_disc.status_code == 200, r_disc.text
    assert [c["doc_key"] for c in r_disc.json()["candidates"]] == ["approved_guide"]

    # 3. Client ALLOWED on own working sets, but is_shared forced False & draft docs rejected 403
    r_cli_draft_ws = client.post(
        "/dms/working-sets",
        json={
            "project_id": proj,
            "name": "Sneaky Draft Set",
            "doc_keys": ["draft_internal"],
        },
        headers=cli_hdr,
    )
    assert r_cli_draft_ws.status_code == 403, r_cli_draft_ws.text

    r_cli_ws = client.post(
        "/dms/working-sets",
        json={
            "project_id": proj,
            "name": "Client Focus",
            "doc_keys": ["approved_guide"],
            "is_shared": True,  # MUST be forced False for client!
        },
        headers=cli_hdr,
    )
    assert r_cli_ws.status_code == 200, r_cli_ws.text
    cli_ws = r_cli_ws.json()["working_set"]
    cli_ws_id = cli_ws["id"]
    assert cli_ws["is_shared"] is False

    # Client GET /dms/working-sets sees ONLY own sets (not PM's internal shared set)
    r_cli_list = client.get(f"/dms/working-sets?project_id={proj}&include_shared=true", headers=cli_hdr)
    assert r_cli_list.status_code == 200, r_cli_list.text
    assert [w["id"] for w in r_cli_list.json()["working_sets"]] == [cli_ws_id]

    # Client blocked 403 reading PM's shared set directly
    assert client.get(f"/dms/working-sets/{pm_ws_id}?project_id={proj}", headers=cli_hdr).status_code == 403

    # Client PATCH own set (is_shared still forced False), activate, deactivate (both paths), delete
    r_cli_patch = client.patch(
        f"/dms/working-sets/{cli_ws_id}",
        json={"project_id": proj, "description": "My notes", "is_shared": True},
        headers=cli_hdr,
    )
    assert r_cli_patch.status_code == 200, r_cli_patch.text
    assert r_cli_patch.json()["description"] == "My notes"
    assert r_cli_patch.json()["is_shared"] is False

    assert (
        client.post(
            f"/dms/working-sets/{cli_ws_id}/activate",
            json={"project_id": proj},
            headers=cli_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/dms/working-sets/deactivate",
            json={"project_id": proj},
            headers=cli_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/dms/working-sets/{cli_ws_id}/deactivate",
            json={"project_id": proj},
            headers=cli_hdr,
        ).status_code
        == 200
    )
    assert client.delete(f"/dms/working-sets/{cli_ws_id}?project_id={proj}", headers=cli_hdr).status_code == 200

    # 4. Client STRICTLY BLOCKED (403) on /dms/acl, /dms/baselines, /dms/templates, /dms/governance-policy
    for method, path, body in (
        ("GET", f"/dms/acl?project_id={proj}", None),
        (
            "POST",
            "/dms/acl",
            {
                "project_id": proj,
                "subject_type": "all",
                "subject_value": "*",
                "target_type": "doc_key",
                "target_value": "draft_internal",
            },
        ),
        ("DELETE", f"/dms/acl/acl_fake?project_id={proj}", None),
        ("GET", f"/dms/baselines?project_id={proj}", None),
        ("POST", "/dms/baselines", {"project_id": proj, "release_tag": "v1.0"}),
        ("GET", f"/dms/templates?project_id={proj}", None),
        ("GET", f"/dms/governance-policy?project_id={proj}", None),
        ("PUT", "/dms/governance-policy", {"project_id": proj, "enforce_doc_acl": False}),
    ):
        resp = client.request(method, path, json=body, headers=cli_hdr)
        assert resp.status_code == 403, f"Expected 403 for client on {method} {path}, got {resp.status_code}: {resp.text}"

    # 5. Cross-project isolation for client on working sets -> 403
    assert (
        client.post(
            "/dms/working-sets",
            json={"project_id": "other_project", "name": "Cross", "doc_keys": []},
            headers=cli_hdr,
        ).status_code
        == 403
    )

    # 6. MCP write-tool classification guard for projectbrain_manage_working_set
    assert _is_write_tool("projectbrain_manage_working_set") is True


def test_doc_scope_sanitized_500_returns_correlation_id(monkeypatch: pytest.MonkeyPatch):
    app = create_app()
    client = TestClient(app, raise_server_exceptions=False)
    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}

    def _boom(*args, **kwargs):
        raise RuntimeError("SENSITIVE_INTERNAL_DB_ERROR_TOKEN")

    monkeypatch.setattr(
        "projectbrain.server.routes.doc_scope.list_document_access_rules",
        _boom,
    )
    r = client.get("/dms/acl?project_id=proj_err", headers=admin_hdr)
    assert r.status_code == 500
    body = r.json()
    assert "correlation_id" in body
    assert "SENSITIVE_INTERNAL_DB_ERROR_TOKEN" not in r.text
