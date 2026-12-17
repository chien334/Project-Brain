"""FastAPI TestClient suite for TASK-V31-20: PM Release Routes & Project-Jailed KB Exports."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import ba_rtm, doc_governance as gov, learning_engine as le, qc_uat
from projectbrain.graphify_engine.doc_governance import (
    add_baseline_item,
    create_baseline,
    freeze_baseline,
    upsert_governance_policy,
)
from projectbrain.graphify_engine.v31_contracts import (
    register_audit_hook,
    register_learned_rules_provider,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.memory.hsg import invalidate_source_query_cache
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes, pm as pm_routes


@pytest.fixture
def pm_kb_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_multi_db = env.multi_db_enabled
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws)

    # Create minimal source & docs so KB export / search has real workspace context
    (ws / "src").mkdir(exist_ok=True)
    (ws / "src" / "app.py").write_text(
        'def verify_payment(amount: int) -> bool:\n    """Verify payment amount."""\n    return amount > 0\n',
        encoding="utf-8",
    )
    (ws / "docs").mkdir(exist_ok=True)
    (ws / "docs" / "overview.md").write_text(
        "# Payment Service\n\nUses `verify_payment` to validate transactions.\n",
        encoding="utf-8",
    )

    db_file = tmp_path / "pm_kb_routes_v31.db"
    monkeypatch.setenv("PB_DB_PATH", str(db_file))
    monkeypatch.setenv("OM_DB_PATH", str(db_file))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(db_file))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("OM_READ_ONLY", "false")

    monkeypatch.setattr(env, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(env, "db_path", str(db_file))
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", False)

    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    tenant_manager.reset()
    db.connect()
    auth_routes.init_auth_system()
    invalidate_source_query_cache()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    register_uat_status_provider(qc_uat.uat_status_provider)
    register_learned_rules_provider(le.learned_rules_provider)

    app = create_app()
    client = TestClient(app)

    yield {"client": client, "workspace": ws, "db_file": db_file}

    reset_v31_contracts()
    tenant_manager.reset()
    invalidate_source_query_cache()
    if db.conn is not None and db.conn is not orig_conn:
        try:
            db.conn.close()
        except Exception:
            pass
    db.conn = orig_conn
    db.is_postgres = orig_is_postgres
    env.database_url = orig_db_url
    env.db_path = orig_db_path
    env.multi_db_enabled = orig_multi_db
    env.require_rest_auth = orig_require_rest
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None


def _seed_account(
    client: TestClient,
    username: str,
    token: str,
    role: str,
    *,
    persona: str | None = None,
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
        },
        headers=admin_hdr,
    )
    assert res.status_code == 200, res.text
    if persona:
        p_res = client.put(
            f"/auth/personas/{username}",
            json={"primary_persona": persona, "allowed_personas": [persona]},
            headers=admin_hdr,
        )
        assert p_res.status_code == 200, p_res.text
    return {"Authorization": f"Bearer {token}"}


def _insert_doc(
    project_id: str,
    doc_key: str,
    version: str,
    *,
    doc_role: str = "spec",
    status: str = "active",
    approval_status: str = "approved",
) -> None:
    now_ms = int(time.time() * 1000)
    with tenant_context(project_id, "main"):
        ensure_doc_versioning_tables()
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                total_units, status, created_at, source_id, scope, doc_role,
                title, author, created_by_username, owner, approval_status, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"dv_{uuid.uuid4().hex}",
                project_id,
                "main",
                doc_key,
                version,
                f"{doc_key}.md",
                f"sha_{doc_key}_{version}",
                1,
                status,
                now_ms,
                "__default__",
                "source",
                doc_role,
                f"{doc_key} {version}",
                "ba_alice",
                "ba_alice",
                "ba_alice",
                approval_status,
                now_ms,
            ),
        )
        db.commit()


# ---------------------------------------------------------------------------
# 1. PMDocRequest Backward Compatibility, Extended Templates, M8 & save_as_doc
# ---------------------------------------------------------------------------


def test_pm_generate_doc_backward_compat_templates_m8_and_save_as_doc(
    pm_kb_env: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client: TestClient = pm_kb_env["client"]
    proj = "proj_pm_routes_doc"
    pm_hdr = _seed_account(client, "pm_linh", "pb_tok_pm_linh", "collaborator", persona="pm")
    _seed_account(client, "admin_ops", "pb_tok_admin_ops", "admin", persona="admin")

    # Seed an active learned rule for M8 verification
    fb = le.submit_feedback(
        project_id=proj,
        source_surface="copilot",
        feedback_type="domain_rule",
        user_correction_text="Always enforce idempotency keys on payment retries.",
        query_text="payment retry srs specification",
        submitted_by_username="ba_minh",
        visibility="internal",
    )
    asyncio.run(
        le.review_feedback(
            proj,
            fb["id"],
            decision="approve",
            reviewer_username="pm_linh",
            trigger_pattern="payment retry",
            verified_correction="Always enforce idempotency keys on payment retries.",
        )
    )

    # Force Local RAG mode so test is 100% zero-key deterministic
    client.put("/pm/ai-settings", json={"provider": "local_rag"}, headers={"Authorization": "Bearer pb_tok_admin"})

    # A. Legacy aliases: user_id + doc_type
    res_legacy = client.post(
        "/pm/generate-doc",
        json={
            "prompt": "Payment retry architecture",
            "doc_type": "prd",
            "user_id": f"{proj}:main",
        },
        headers=pm_hdr,
    )
    assert res_legacy.status_code == 200, res_legacy.text
    legacy_data = res_legacy.json()
    assert legacy_data["doc_type"] == "prd"
    assert "Product Requirements Document" in legacy_data["document"]
    assert isinstance(legacy_data["applied_learned_rules"], list)
    assert any(r["rule_code"] == "LR-001" for r in legacy_data["applied_learned_rules"])

    # B. New v3.1 fields: project_id + template_key (extended template loaded from document_templates) + save_as_doc=True
    upsert_governance_policy(proj, require_doc_approval=True, actor_username="admin_ops")
    res_new = client.post(
        "/pm/generate-doc",
        json={
            "prompt": "Payment retry SRS specification",
            "template_key": "srs",
            "project_id": proj,
            "branch": "main",
            "save_as_doc": True,
            "doc_key": "payment-retry-srs",
            "title": "Payment Retry SRS",
            "scope": "project_shared",
            "change_summary": "Drafted via PM Copilot",
        },
        headers=pm_hdr,
    )
    assert res_new.status_code == 200, res_new.text
    new_data = res_new.json()
    assert new_data["template_key"] == "srs"
    assert new_data["template_loaded"] is True
    assert "Software Requirements Specification (SRS)" in new_data["document"]
    assert any(r["rule_code"] == "LR-001" for r in new_data["applied_learned_rules"])

    saved = new_data["saved_doc"]
    assert saved is not None
    assert saved["doc_key"] == "payment-retry-srs"
    assert saved["doc_role"] == "srs"
    # Q1 require_doc_approval=True -> starts in draft isolation with verified actor & auth_method
    assert saved["status"] == "draft"
    assert saved["approval_status"] == "draft"
    assert saved["created_by_username"] == "pm_linh"
    audit_entries = gov.list_audit_logs(proj, entity_key="payment-retry-srs")
    assert audit_entries and audit_entries[0]["auth_method"] == "account_token"
    assert audit_entries[0]["actor_username"] == "pm_linh"

    # C. Verify run_rag_chat & run_pm_doc_generation receive (project_id, persona, visibility_filter)
    captured_calls: List[Dict[str, Any]] = []

    async def _spy_rag(query, mems, nodes=None, **kwargs):
        captured_calls.append({"fn": "rag", **kwargs})
        return {
            "answer": "spy answer",
            "provider_used": "local_rag",
            "model_used": "local",
            "provider_label": "Local",
            "fallback_reason": None,
            "applied_learned_rules": [{"rule_code": "LR-001"}],
        }

    async def _spy_doc(prompt, doc_type, mems, nodes=None, **kwargs):
        captured_calls.append({"fn": "doc", **kwargs})
        return {
            "document": "# ADR-001",
            "provider_used": "local_rag",
            "model_used": "local",
            "provider_label": "Local",
            "fallback_reason": None,
            "applied_learned_rules": [{"rule_code": "LR-001"}],
        }

    monkeypatch.setattr(pm_routes, "run_rag_chat", _spy_rag)
    monkeypatch.setattr(pm_routes, "run_pm_doc_generation", _spy_doc)

    # Seed a memory so /pm/search invokes run_rag_chat
    asyncio.run(
        pm_routes.mem.add(
            "Payment retries must use idempotency keys",
            user_id=f"{proj}:main",
        )
    )
    s_res = client.post(
        "/pm/search",
        json={"query": "payment retry", "project_id": proj, "persona": "ba", "visibility_filter": "internal"},
        headers=pm_hdr,
    )
    assert s_res.status_code == 200, s_res.text
    assert s_res.json()["applied_learned_rules"] == [{"rule_code": "LR-001"}]

    d_res = client.post(
        "/pm/generate-doc",
        json={"prompt": "ADR payment retry", "template_key": "adr", "project_id": proj, "persona": "tech_lead"},
        headers=pm_hdr,
    )
    assert d_res.status_code == 200, d_res.text

    rag_call = next(c for c in captured_calls if c["fn"] == "rag")
    assert rag_call["project_id"] == proj
    assert rag_call["persona"] == "ba"
    assert rag_call["visibility_filter"] == "internal"

    doc_call = next(c for c in captured_calls if c["fn"] == "doc")
    assert doc_call["project_id"] == proj
    assert doc_call["persona"] == "tech_lead"
    assert doc_call["visibility_filter"] is None


# ---------------------------------------------------------------------------
# 2. PM Release Hub Routes (Readiness, Waivers + Dual Sign-Off, Notes, Radar)
# ---------------------------------------------------------------------------


def test_pm_release_readiness_waivers_notes_and_risk_radar_routes(
    pm_kb_env: Dict[str, Any],
) -> None:
    client: TestClient = pm_kb_env["client"]
    proj = "proj_pm_hub"

    pm_hdr = _seed_account(client, "pm_huy", "pb_tok_pm_huy", "collaborator", persona="pm")
    _seed_account(client, "lead_tuan", "pb_tok_lead_tuan", "collaborator", persona="tech_lead")
    dev_hdr = _seed_account(client, "dev_bob", "pb_tok_dev_bob", "collaborator", persona="developer")
    admin_rot_hdr = _seed_account(client, "admin_rot", "pb_tok_admin_rot", "admin", persona="admin")
    seed_admin_hdr = {"Authorization": "Bearer pb_tok_admin"}

    # Seed previous release v1.0.0 & current release v1.1.0 with 1 P0 UAT fail
    c_prev = qc_uat.create_uat_cycle(proj, "UAT 1.0", release_tag="v1.0.0", actor_username="qc_1")
    qc_uat.add_uat_execution(proj, c_prev["id"], "Case Prev", priority="P0", status="fail")

    c_cur = qc_uat.create_uat_cycle(proj, "UAT 1.1", release_tag="v1.1.0", actor_username="qc_1")
    p0_fail = qc_uat.add_uat_execution(proj, c_cur["id"], "P0 Checkout Fail", priority="P0", status="fail")
    qc_uat.add_uat_execution(proj, c_cur["id"], "P1 Login Pass", priority="P1", status="pass")
    qc_uat.signoff_uat_cycle(proj, c_cur["id"], actor_username="qc_1", decision="signed_off", force_override=True)
    qc_uat.client_signoff_uat_cycle(proj, c_cur["id"], actor_username="client_exec", decision="approved")

    _insert_doc(proj, "prd-main", "v1", doc_role="prd", status="active", approval_status="approved")
    ba_rtm.create_requirement(proj, "REQ-P0-1", "Checkout Flow", priority="P0", status="verified", owner="qc_1")

    # 1. GET /pm/release-readiness
    r_get = client.get(
        "/pm/release-readiness",
        params={"project_id": proj, "release_tag": "v1.1.0", "previous_release_tag": "v1.0.0"},
        headers=pm_hdr,
    )
    assert r_get.status_code == 200, r_get.text
    r_data = r_get.json()
    assert r_data["verdict"] == "NO_GO"
    assert r_data["p0_uat_failures"] == 1
    assert r_data["trend_delta"]["previous_release_tag"] == "v1.0.0"

    # 2. POST /pm/release-readiness/waive enforcement
    # Developer lacking release:gate -> 403
    assert (
        client.post(
            "/pm/release-readiness/waive",
            json={
                "project_id": proj,
                "release_tag": "v1.1.0",
                "blocker_type": "p0_uat",
                "blocker_ref": p0_fail["id"],
                "severity": "critical",
                "reason": "Mitigated",
                "second_approver_username": "lead_tuan",
            },
            headers=dev_hdr,
        ).status_code
        == 403
    )

    # Default seed token pb_tok_admin -> 403
    assert (
        client.post(
            "/pm/release-readiness/waive",
            json={
                "project_id": proj,
                "release_tag": "v1.1.0",
                "blocker_type": "p0_uat",
                "blocker_ref": p0_fail["id"],
                "severity": "critical",
                "reason": "Mitigated",
                "second_approver_username": "lead_tuan",
            },
            headers=seed_admin_hdr,
        ).status_code
        == 403
    )

    # Missing dual sign-off on P0 critical waiver -> 403
    assert (
        client.post(
            "/pm/release-readiness/waive",
            json={
                "project_id": proj,
                "release_tag": "v1.1.0",
                "blocker_type": "p0_uat",
                "blocker_ref": p0_fail["id"],
                "severity": "critical",
                "reason": "Mitigated",
            },
            headers=pm_hdr,
        ).status_code
        == 403
    )

    # Empty reason -> 400 ValidationError
    assert (
        client.post(
            "/pm/release-readiness/waive",
            json={
                "project_id": proj,
                "release_tag": "v1.1.0",
                "blocker_type": "p0_uat",
                "blocker_ref": p0_fail["id"],
                "severity": "critical",
                "reason": "   ",
                "second_approver_username": "lead_tuan",
            },
            headers=pm_hdr,
        ).status_code
        == 400
    )

    # Valid dual sign-off (PM + Tech Lead) -> 200
    w_ok = client.post(
        "/pm/release-readiness/waive",
        json={
            "project_id": proj,
            "release_tag": "v1.1.0",
            "blocker_type": "p0_uat",
            "blocker_ref": p0_fail["id"],
            "severity": "critical",
            "reason": "Feature flag off in prod",
            "second_approver_username": "lead_tuan",
        },
        headers=pm_hdr,
    )
    assert w_ok.status_code == 200, w_ok.text
    waiver_id = w_ok.json()["id"]
    assert w_ok.json()["co_approved_by"] == "lead_tuan"

    # List waivers & verify readiness transitions to GO_WITH_WAIVERS
    w_list = client.get(
        "/pm/release-readiness/waivers",
        params={"project_id": proj, "release_tag": "v1.1.0"},
        headers=pm_hdr,
    )
    assert w_list.status_code == 200
    assert w_list.json()["total"] == 1

    r_after = client.get(
        "/pm/release-readiness",
        params={"project_id": proj, "release_tag": "v1.1.0"},
        headers=pm_hdr,
    )
    assert r_after.status_code == 200
    assert r_after.json()["verdict"] == "GO_WITH_WAIVERS"

    # Revoke waiver -> reverts to NO_GO
    rev_res = client.post(
        f"/pm/release-readiness/waivers/{waiver_id}/revoke",
        json={"project_id": proj, "reason": "Re-opened by QA"},
        headers=admin_rot_hdr,
    )
    assert rev_res.status_code == 200, rev_res.text
    assert rev_res.json()["status"] == "revoked"

    # 3. POST /pm/release-notes/generate (client_summary leak-free)
    _insert_doc(proj, "prd-main", "v2", doc_role="prd", status="active", approval_status="approved")
    create_baseline(proj, "v1.0.0", "B1", actor_username="pm_huy")
    add_baseline_item(proj, "v1.0.0", "prd-main", "v1")
    freeze_baseline(proj, "v1.0.0", actor_username="pm_huy")
    create_baseline(proj, "v1.1.0", "B2", actor_username="pm_huy")
    add_baseline_item(proj, "v1.1.0", "prd-main", "v2")
    freeze_baseline(proj, "v1.1.0", actor_username="pm_huy")

    fb_int = le.submit_feedback(
        project_id=proj,
        source_surface="pm_search",
        feedback_type="domain_rule",
        user_correction_text="INTERNAL_ONLY_TOKEN: legacy cron secret",
        query_text="release notes v1.1.0 prd-main",
        submitted_by_username="lead_tuan",
        visibility="internal",
    )
    asyncio.run(
        le.review_feedback(
            proj,
            fb_int["id"],
            decision="approve",
            reviewer_username="pm_huy",
            trigger_pattern="release notes v1.1.0",
            verified_correction="INTERNAL_ONLY_TOKEN: legacy cron secret",
            visibility="internal",
        )
    )
    fb_cli = le.submit_feedback(
        project_id=proj,
        source_surface="pm_search",
        feedback_type="domain_rule",
        user_correction_text="CLIENT_SAFE_HIGHLIGHT: Checkout UI latency reduced by 40%.",
        query_text="release notes v1.1.0 prd-main",
        submitted_by_username="lead_tuan",
        visibility="client_visible",
    )
    asyncio.run(
        le.review_feedback(
            proj,
            fb_cli["id"],
            decision="approve",
            reviewer_username="pm_huy",
            trigger_pattern="release notes v1.1.0",
            verified_correction="CLIENT_SAFE_HIGHLIGHT: Checkout UI latency reduced by 40%.",
            visibility="client_visible",
        )
    )

    upsert_governance_policy(proj, require_doc_approval=True, actor_username="admin_rot")
    rn_res = client.post(
        "/pm/release-notes/generate",
        json={
            "project_id": proj,
            "from_ref": "v1.0.0",
            "to_ref": "v1.1.0",
            "release_tag": "v1.1.0",
            "save_as_doc": True,
        },
        headers=pm_hdr,
    )
    assert rn_res.status_code == 200, rn_res.text
    rn_data = rn_res.json()
    assert "INTERNAL_ONLY_TOKEN" in rn_data["technical_markdown"]
    assert "INTERNAL_ONLY_TOKEN" not in rn_data["client_summary"]
    assert "CLIENT_SAFE_HIGHLIGHT" in rn_data["client_summary"]
    assert rn_data["saved_doc"]["doc_role"] == "release_notes"
    assert rn_data["saved_doc"]["status"] == "draft"

    # 4. GET /pm/risk-radar
    radar_res = client.get(
        "/pm/risk-radar",
        params={"project_id": proj, "branch": "main", "release_tag": "v1.1.0"},
        headers=pm_hdr,
    )
    assert radar_res.status_code == 200, radar_res.text
    radar = radar_res.json()
    assert radar["project_id"] == proj
    assert len(radar["untested_p0_reqs"]) >= 1
    assert "summary" in radar


# ---------------------------------------------------------------------------
# 3. Project-Jailed KB Exports & Client (portal:only) 403 Guards
# ---------------------------------------------------------------------------


def test_kb_exports_project_jail_traversal_and_client_403_guards(
    pm_kb_env: Dict[str, Any],
) -> None:
    client: TestClient = pm_kb_env["client"]
    ws: Path = pm_kb_env["workspace"]

    dev_hdr = _seed_account(client, "dev_alice", "pb_tok_dev_alice", "collaborator", persona="developer")
    client_hdr = _seed_account(client, "client_vip", "pb_tok_client_vip", "reader")  # Q4 -> portal:only
    ro_hdr = _seed_account(client, "internal_ro", "pb_tok_internal_ro", "reader", persona="developer")

    # 1. Client (portal:only) MUST be blocked 403 on GET /pm/ai-settings & /kb/exports/* & /pm/release-*
    assert client.get("/pm/ai-settings", headers=client_hdr).status_code == 403
    assert client.get("/kb/exports/list?project_id=proj_alpha", headers=client_hdr).status_code == 403
    assert (
        client.get(
            "/kb/exports/download?project_id=proj_alpha&filename=ProjectBrain_Architecture_Spec.docx",
            headers=client_hdr,
        ).status_code
        == 403
    )
    assert client.get("/pm/release-readiness?project_id=proj_alpha", headers=client_hdr).status_code == 403
    assert client.get("/pm/risk-radar?project_id=proj_alpha", headers=client_hdr).status_code == 403

    # Internal reader (without portal:only) and collaborator CAN read /pm/ai-settings (200)
    assert client.get("/pm/ai-settings", headers=ro_hdr).status_code == 200
    assert client.get("/pm/ai-settings", headers=dev_hdr).status_code == 200

    # 2. Seed KB & run default POST /kb/export (omitting output_dir -> project-jailed under docs/kb/<slug>/exports)
    b_res = client.post(
        "/kb/build",
        json={"project_id": "proj_alpha", "branch": "main", "workspace_path": "."},
        headers=dev_hdr,
    )
    assert b_res.status_code == 200, b_res.text

    exp_res = client.post(
        "/kb/export",
        json={"project_id": "proj_alpha", "branch": "main", "workspace_path": ".", "formats": ["wiki", "docx", "xlsx"]},
        headers=dev_hdr,
    )
    assert exp_res.status_code == 200, exp_res.text
    exp_data = exp_res.json()
    jailed_exports_dir = ws / "docs" / "kb" / "proj_alpha" / "exports"
    assert Path(exp_data["exports_dir"]).resolve() == jailed_exports_dir.resolve()
    assert (jailed_exports_dir / "ProjectBrain_Architecture_Spec.docx").exists()
    assert (jailed_exports_dir / "ProjectBrain_Traceability_Matrix.xlsx").exists()

    # Export a second project to test cross-project isolation
    (ws / "docs" / "kb" / "proj_beta" / "exports").mkdir(parents=True, exist_ok=True)
    (ws / "docs" / "kb" / "proj_beta" / "exports" / "beta_only.md").write_text("# Beta Only", encoding="utf-8")
    (ws / ".env").write_text("SECRET_KEY=top_secret", encoding="utf-8")

    # 3. GET /kb/exports/list strictly lists proj_alpha artifacts
    list_res = client.get("/kb/exports/list", params={"project_id": "proj_alpha"}, headers=dev_hdr)
    assert list_res.status_code == 200, list_res.text
    names = {f["filename"] for f in list_res.json()["files"]}
    assert "ProjectBrain_Architecture_Spec.docx" in names
    assert "ProjectBrain_Traceability_Matrix.xlsx" in names
    assert "beta_only.md" not in names

    # 4. GET /kb/exports/download valid artifact with safe headers
    dl_res = client.get(
        "/kb/exports/download",
        params={"project_id": "proj_alpha", "filename": "ProjectBrain_Architecture_Spec.docx"},
        headers=dev_hdr,
    )
    assert dl_res.status_code == 200, dl_res.text
    assert dl_res.headers.get("content-disposition", "").startswith("attachment;")
    assert dl_res.headers.get("x-content-type-options") == "nosniff"
    assert dl_res.headers.get("content-security-policy") == "sandbox"
    assert dl_res.content.startswith(b"PK\x03\x04")

    # 5. Path traversal, .env, symlink & cross-project isolation checks
    for bad_name in ("../.env", "../../.env", "..\\..\\.env", "../proj_beta/exports/beta_only.md", ".env"):
        bad_res = client.get(
            "/kb/exports/download",
            params={"project_id": "proj_alpha", "filename": bad_name},
            headers=dev_hdr,
        )
        assert bad_res.status_code in (400, 404), f"Expected 400/404 for {bad_name}, got {bad_res.status_code}"
        assert "top_secret" not in bad_res.text

    # Cross-project basename lookup must return 404
    cross_res = client.get(
        "/kb/exports/download",
        params={"project_id": "proj_alpha", "filename": "beta_only.md"},
        headers=dev_hdr,
    )
    assert cross_res.status_code == 404

    # Symlink inside exports dir must be rejected (400) and omitted from list
    symlink_file = jailed_exports_dir / "leak.md"
    try:
        symlink_file.symlink_to(ws / ".env")
    except OSError:
        pytest.skip("Symlinks not supported in test environment")

    list_after_sym = client.get("/kb/exports/list", params={"project_id": "proj_alpha"}, headers=dev_hdr)
    assert list_after_sym.status_code == 200
    assert all(f["filename"] != "leak.md" for f in list_after_sym.json()["files"])

    sym_dl = client.get(
        "/kb/exports/download",
        params={"project_id": "proj_alpha", "filename": "leak.md"},
        headers=dev_hdr,
    )
    assert sym_dl.status_code == 400
