"""FastAPI TestClient suite for TASK-V31-15: M5 QC/UAT & RCA REST Routes (`/qa/*`)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import doc_governance as gov
from projectbrain.graphify_engine import qc_uat
from projectbrain.graphify_engine.v31_contracts import (
    register_audit_hook,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.plugins.builtins.brain_consumer_plugins import RCATriageMemoryPlugin
from projectbrain.plugins.builtins.tracker_bridges import JiraTrackerPlugin
from projectbrain.plugins.registry import reset_default_registry
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.routes.plugins_v3 import _get_registry_and_bind_db


@pytest.fixture(autouse=True)
def isolated_qa_routes_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_multi_db = getattr(env, "multi_db_enabled", False)

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_MULTI_DB_ENABLED",
        "PB_REQUIRE_REST_AUTH",
        "PB_READ_ONLY",
        "OM_READ_ONLY",
        "PB_ALLOW_REGISTRATION",
        "PB_DEFAULT_SIGNUP_ROLE",
    )
    orig_env = {k: os.environ.get(k) for k in env_keys}

    master_path = tmp_path / "qa_routes_master.sqlite"
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.is_postgres = False
    tenant_manager.reset()

    monkeypatch.setenv("PB_DB_PATH", str(master_path))
    monkeypatch.setenv("OM_DB_PATH", str(master_path))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("OM_READ_ONLY", "false")

    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_path}")
    monkeypatch.setattr(env, "db_path", str(master_path))
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", False)

    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    register_uat_status_provider(qc_uat.uat_status_provider)
    reset_default_registry()

    try:
        yield master_path
    finally:
        reset_default_registry()
        reset_v31_contracts()
        tenant_manager.reset()
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.require_rest_auth = orig_require_rest
        env.multi_db_enabled = orig_multi_db
        for k, v in orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


def _seed_user(
    client: TestClient,
    username: str,
    token: str,
    role: str,
    *,
    persona: str = "",
    allowed_projects: str = "*",
) -> Dict[str, str]:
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
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert res.status_code == 200, res.text
    if persona:
        p_res = client.put(
            f"/auth/personas/{username}",
            json={"primary_persona": persona, "allowed_personas": [persona]},
            headers={"Authorization": "Bearer pb_tok_admin"},
        )
        assert p_res.status_code == 200, p_res.text
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# 1. Router Mounting, Mandatory project_id, RBAC & Client 403
# ---------------------------------------------------------------------------


def test_qa_routes_mounted_rbac_client_403_and_required_project_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    client = TestClient(app)

    qc_hdr = _seed_user(client, "qc_eng", "pb_tok_qc", "collaborator", persona="qc", allowed_projects="proj_a")
    dev_hdr = _seed_user(client, "dev_eng", "pb_tok_dev", "collaborator", persona="developer", allowed_projects="proj_a")
    ro_hdr = _seed_user(client, "ro_dev", "pb_tok_ro", "reader", persona="developer", allowed_projects="proj_a")
    client_hdr = _seed_user(client, "acme_client", "pb_tok_client", "reader", allowed_projects="proj_a")

    # Unauthenticated blocked when PB_REQUIRE_REST_AUTH=true
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)
    assert client.get("/qa/uat/cycles?project_id=proj_a").status_code == 401
    assert client.get("/qa/rca/incidents?project_id=proj_a").status_code == 401
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setattr(env, "require_rest_auth", False)

    # Mandatory project_id check
    assert client.get("/qa/uat/cycles", headers=qc_hdr).status_code == 422
    assert client.get("/qa/uat/cycles?project_id=   ", headers=qc_hdr).status_code == 403
    assert client.get("/qa/uat/cycles?project_id=   ", headers={"Authorization": "Bearer pb_tok_admin"}).status_code == 400
    assert client.post("/qa/uat/cycles", json={"name": "Missing Proj"}, headers=qc_hdr).status_code == 422
    assert client.patch("/qa/uat/executions/uate_x", json={"status": "pass"}, headers=qc_hdr).status_code == 422
    assert client.patch("/qa/rca/incidents/inc_x", json={"status": "open"}, headers=qc_hdr).status_code == 422

    # Client (`portal:only`) MUST get 403 on all /qa/* GET/POST/PATCH endpoints
    assert client.get("/qa/uat/cycles?project_id=proj_a", headers=client_hdr).status_code == 403
    assert client.get("/qa/uat/cycles/c1?project_id=proj_a", headers=client_hdr).status_code == 403
    assert client.get("/qa/uat/cycles/c1/executions?project_id=proj_a", headers=client_hdr).status_code == 403
    assert client.get("/qa/rca/incidents?project_id=proj_a", headers=client_hdr).status_code == 403
    assert client.post("/qa/uat/cycles", json={"project_id": "proj_a", "name": "Nope"}, headers=client_hdr).status_code == 403
    assert client.post("/qa/uat/cycles/c1/signoff", json={"project_id": "proj_a"}, headers=client_hdr).status_code == 403
    assert client.post(
        "/qa/suggest-testcases-from-diff",
        json={"project_id": "proj_a", "raw_diff": "## Login\nMust return HTTP 200"},
        headers=client_hdr,
    ).status_code == 403
    assert client.patch("/qa/rca/incidents/inc_1", json={"project_id": "proj_a", "status": "resolved"}, headers=client_hdr).status_code == 403

    # Cross-tenant project_id denied 403
    assert client.get("/qa/uat/cycles?project_id=proj_other", headers=qc_hdr).status_code == 403

    # Internal reader (non-portal:only) can read /qa/* GETs, denied on writes
    assert client.get("/qa/uat/cycles?project_id=proj_a", headers=ro_hdr).status_code == 200
    assert client.get("/qa/rca/incidents?project_id=proj_a", headers=ro_hdr).status_code == 200
    assert client.post("/qa/uat/cycles", json={"project_id": "proj_a", "name": "RO Fail"}, headers=ro_hdr).status_code == 403

    # Developer lacks `uat:write`, `uat:signoff`, `qa:rca` -> 403 on those, allowed `qa:run` on suggest-testcases
    assert client.post("/qa/uat/cycles", json={"project_id": "proj_a", "name": "Dev Fail"}, headers=dev_hdr).status_code == 403
    assert client.post("/qa/uat/cycles/c1/signoff", json={"project_id": "proj_a"}, headers=dev_hdr).status_code == 403
    assert client.patch("/qa/rca/incidents/inc_1", json={"project_id": "proj_a", "status": "triaged"}, headers=dev_hdr).status_code == 403
    sug_dev = client.post(
        "/qa/suggest-testcases-from-diff",
        json={"project_id": "proj_a", "raw_diff": "## Auth\nGiven valid token\nWhen GET /me\nThen HTTP 200"},
        headers=dev_hdr,
    )
    assert sug_dev.status_code == 200, sug_dev.text


# ---------------------------------------------------------------------------
# 2. UAT Cycle CRUD, Executions CRUD, Regression Clone & Signoff Gate
# ---------------------------------------------------------------------------


def test_uat_cycle_crud_clone_executions_and_signoff_gate() -> None:
    app = create_app()
    client = TestClient(app)
    qc_hdr = _seed_user(client, "qc_lead", "pb_tok_qc_lead", "collaborator", persona="qc", allowed_projects="proj_uat")

    # Create cycle
    c_res = client.post(
        "/qa/uat/cycles",
        json={
            "project_id": "proj_uat",
            "name": "v3.1.0 UAT Wave 1",
            "release_tag": "v3.1.0",
            "branch": "main",
            "cycle_type": "uat",
        },
        headers=qc_hdr,
    )
    assert c_res.status_code == 200, c_res.text
    c_data = c_res.json()
    cycle_id = c_data["id"]
    assert c_data["cycle_code"] == "UAT-001"
    assert c_data["name"] == "v3.1.0 UAT Wave 1"

    # List & Get cycle
    list_res = client.get("/qa/uat/cycles?project_id=proj_uat&release_tag=v3.1.0", headers=qc_hdr)
    assert list_res.status_code == 200
    assert list_res.json()["total"] == 1
    assert list_res.json()["cycles"][0]["id"] == cycle_id

    get_res = client.get(f"/qa/uat/cycles/{cycle_id}?project_id=proj_uat&include_executions=true", headers=qc_hdr)
    assert get_res.status_code == 200
    assert get_res.json()["id"] == cycle_id
    assert get_res.json()["executions"] == []

    # Add executions (1 clean pass, 1 impacted pass, 1 P0 fail)
    ex1 = client.post(
        f"/qa/uat/cycles/{cycle_id}/executions",
        json={
            "project_id": "proj_uat",
            "title": "Clean passing test",
            "priority": "P1",
            "requirement_id": "REQ-CLEAN",
            "status": "pass",
            "actual_result": "Passed cleanly",
        },
        headers=qc_hdr,
    )
    assert ex1.status_code == 200, ex1.text

    ex2 = client.post(
        f"/qa/uat/cycles/{cycle_id}/executions",
        json={
            "project_id": "proj_uat",
            "title": "Impacted passing test",
            "priority": "P1",
            "requirement_id": "REQ-IMPACTED",
            "status": "pass",
        },
        headers=qc_hdr,
    )
    assert ex2.status_code == 200, ex2.text

    ex3 = client.post(
        f"/qa/uat/cycles/{cycle_id}/executions",
        json={
            "project_id": "proj_uat",
            "title": "Checkout P0 blocker",
            "priority": "P0",
            "severity": "critical",
            "requirement_id": "REQ-PAY-01",
            "status": "pending",
        },
        headers=qc_hdr,
    )
    assert ex3.status_code == 200, ex3.text
    ex3_id = ex3.json()["id"]

    # List executions with priority filter
    ex_list = client.get(
        f"/qa/uat/cycles/{cycle_id}/executions?project_id=proj_uat&priority=P0",
        headers=qc_hdr,
    )
    assert ex_list.status_code == 200
    assert ex_list.json()["total"] == 1
    assert ex_list.json()["executions"][0]["id"] == ex3_id

    # PATCH execution to fail with evidence URI & commit
    patch_fail = client.patch(
        f"/qa/uat/executions/{ex3_id}",
        json={
            "project_id": "proj_uat",
            "status": "fail",
            "actual_result": "HTTP 500 on /checkout",
            "evidence_uri": "artifacts/checkout_500.png",
        },
        headers=qc_hdr,
    )
    assert patch_fail.status_code == 200, patch_fail.text
    assert patch_fail.json()["status"] == "fail"
    assert patch_fail.json()["evidence_uri"] == "artifacts/checkout_500.png"

    # Cross-tenant PATCH on execution returns 404 (not found in proj_other)
    qc_other = _seed_user(client, "qc_other", "pb_tok_qc_other", "collaborator", persona="qc", allowed_projects="proj_other")
    assert (
        client.patch(
            f"/qa/uat/executions/{ex3_id}",
            json={"project_id": "proj_other", "status": "pass"},
            headers=qc_other,
        ).status_code
        == 404
    )

    # QC signoff blocked by default seed token `pb_tok_admin` (403)
    seed_signoff = client.post(
        f"/qa/uat/cycles/{cycle_id}/signoff",
        json={"project_id": "proj_uat", "decision": "signed_off", "force_override": True},
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert seed_signoff.status_code == 403
    assert "Default seed token" in seed_signoff.json()["detail"]

    # QC signoff blocked by open P0 failure (409) when force_override=False
    p0_blocked = client.post(
        f"/qa/uat/cycles/{cycle_id}/signoff",
        json={"project_id": "proj_uat", "decision": "signed_off", "force_override": False},
        headers=qc_hdr,
    )
    assert p0_blocked.status_code == 409
    assert "P0 failure" in p0_blocked.json()["detail"]

    # Clone cycle for regression loop (`retest_failed_and_impacted`)
    clone_res = client.post(
        f"/qa/uat/cycles/{cycle_id}/clone",
        json={
            "project_id": "proj_uat",
            "name": "v3.1.0 UAT Wave 2 (Retest)",
            "mode": "retest_failed_and_impacted",
            "new_release_tag": "v3.1.0-rc2",
            "impacted_requirement_ids": ["REQ-IMPACTED"],
        },
        headers=qc_hdr,
    )
    assert clone_res.status_code == 200, clone_res.text
    cloned = clone_res.json()
    assert cloned["parent_cycle_id"] == cycle_id
    assert cloned["release_tag"] == "v3.1.0-rc2"
    assert cloned["carried_pass_count"] == 1
    assert cloned["reset_for_retest_count"] == 2
    by_title = {e["title"]: e for e in cloned["executions"]}
    assert by_title["Clean passing test"]["status"] == "pass"
    assert by_title["Clean passing test"]["retest_count"] == 0
    assert by_title["Impacted passing test"]["status"] == "pending"
    assert by_title["Impacted passing test"]["retest_count"] == 1
    assert by_title["Checkout P0 blocker"]["status"] == "pending"
    assert by_title["Checkout P0 blocker"]["retest_count"] == 1

    # Pass the P0 retest execution, then sign off cleanly
    cloned_p0_id = by_title["Checkout P0 blocker"]["id"]
    assert (
        client.patch(
            f"/qa/uat/executions/{cloned_p0_id}",
            json={
                "project_id": "proj_uat",
                "status": "pass",
                "fix_commit_sha": "abc1234",
                "actual_result": "Fixed and verified",
            },
            headers=qc_hdr,
        ).status_code
        == 200
    )

    signoff_ok = client.post(
        f"/qa/uat/cycles/{cloned['id']}/signoff",
        json={"project_id": "proj_uat", "decision": "signed_off", "notes": "All P0s green"},
        headers=qc_hdr,
    )
    assert signoff_ok.status_code == 200, signoff_ok.text
    assert signoff_ok.json()["status"] == "signed_off"
    assert signoff_ok.json()["signoff_by"] == "qc_lead"


# ---------------------------------------------------------------------------
# 3. Suggest Testcases From Diff (EN / VI / JA Deterministic Fallback)
# ---------------------------------------------------------------------------


def test_suggest_testcases_from_diff_multilingual_en_vi_ja() -> None:
    app = create_app()
    client = TestClient(app)
    qc_hdr = _seed_user(client, "qc_diff", "pb_tok_qc_diff", "collaborator", persona="qc", allowed_projects="proj_diff")

    multilingual_diff = "\n".join(
        [
            "## Checkout Rate Limit (EN)",
            "REQ-PAY-01: API must reject requests exceeding max 5 retries with HTTP 429.",
            "Given authenticated user with valid cart",
            "When user submits POST /checkout",
            "Then system returns HTTP 200 and order confirmation",
            "",
            "## Xác thực OTP (VI)",
            "- Hệ thống bắt buộc khóa tài khoản sau tối đa 3 lần nhập sai (HTTP 403).",
            "Giả sử người dùng đã đăng nhập với REQ-AUTH-02",
            "Khi người dùng nhập mã OTP hợp lệ",
            "Thì hệ thống xác thực thành công và trả về HTTP 200",
            "",
            "## デバイス接続 (JA)",
            "- BLEペアリングは必須であり、タイムアウト上限を超えた場合は ERR_BLE_TIMEOUT (HTTP 408) を返す。",
            "前提: デバイスが電源オン状態である (REQ-IOT-03)",
            "もし: ペアリングコマンドを送信する",
            "ならば: 接続成功イベントを返す",
        ]
    )

    res = client.post(
        "/qa/suggest-testcases-from-diff",
        json={
            "project_id": "proj_diff",
            "doc_key": "payment_srs",
            "from_version": "v1",
            "to_version": "v2",
            "branch": "main",
            "source_id": "__shared__",
            "raw_diff": multilingual_diff,
        },
        headers=qc_hdr,
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["provider_used"] == "heuristic_local"
    assert data["fallback_reason"] == "no_llm_api_key"
    cases = data["testcases"]
    assert data["total"] == len(cases)
    assert len(cases) >= 6

    for lang in ("lang:en", "lang:vi", "lang:ja"):
        lang_cases = [c for c in cases if lang in c["tags"]]
        assert any("happy_path" in c["tags"] for c in lang_cases), f"Missing happy_path for {lang}"
        assert any("negative" in c["tags"] or "boundary" in c["tags"] for c in lang_cases), (
            f"Missing boundary/negative for {lang}"
        )

    assert any("REQ-PAY-01" in c["linked_requirements"] for c in cases)
    assert any("REQ-AUTH-02" in c["linked_requirements"] for c in cases)
    assert any("REQ-IOT-03" in c["linked_requirements"] for c in cases)


# ---------------------------------------------------------------------------
# 4. Unified RCA Incidents List, Status Update & Tracker Push + 500 Sanitization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rca_incidents_list_patch_push_ticket_and_sanitized_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    client = TestClient(app)
    qc_hdr = _seed_user(client, "qc_rca", "pb_tok_qc_rca", "collaborator", persona="qc", allowed_projects="proj_rca")

    cycle = qc_uat.create_uat_cycle("proj_rca", "RCA Cycle", release_tag="v3.1.0")
    ex = qc_uat.add_uat_execution("proj_rca", cycle["id"], "Verify crash fix", priority="P0", status="fail")

    rca_plugin = RCATriageMemoryPlugin(config={"db": db})
    seeded = await rca_plugin.execute(
        {
            "project_id": "proj_rca",
            "run_id": "run-99",
            "stacktrace_or_log": "HTTP 500 Internal Server Error at /api/checkout",
            "severity": "high",
            "uat_execution_id": ex["id"],
        }
    )
    inc_id = seeded["incident_id"]

    # List filtered incidents
    list_res = client.get(
        "/qa/rca/incidents?project_id=proj_rca&status=open&severity=high",
        headers=qc_hdr,
    )
    assert list_res.status_code == 200, list_res.text
    assert list_res.json()["total"] == 1
    assert list_res.json()["incidents"][0]["incident_id"] == inc_id
    assert list_res.json()["incidents"][0]["uat_execution_id"] == ex["id"]

    # Patch incident status -> resolved & severity -> critical
    patch_res = client.patch(
        f"/qa/rca/incidents/{inc_id}",
        json={
            "project_id": "proj_rca",
            "status": "resolved",
            "severity": "critical",
            "external_ticket_ref": "JIRA-777",
            "uat_execution_id": ex["id"],
        },
        headers=qc_hdr,
    )
    assert patch_res.status_code == 200, patch_res.text
    patched = patch_res.json()
    assert patched["status"] == "resolved"
    assert patched["severity"] == "critical"
    assert patched["resolved_at"] is not None
    assert "JIRA-777" in patched["ticket_refs"]

    # Cross-tenant PATCH returns 404
    qc_other = _seed_user(client, "qc_other2", "pb_tok_qc_other2", "collaborator", persona="qc", allowed_projects="proj_other")
    assert (
        client.patch(
            f"/qa/rca/incidents/{inc_id}",
            json={"project_id": "proj_other", "status": "closed"},
            headers=qc_other,
        ).status_code
        == 404
    )

    # Push ticket via TrackerBridgePlugin
    reg = _get_registry_and_bind_db("proj_rca")
    jira = reg.get("tracker.jira")
    assert jira is not None
    reg.configure("tracker.jira", {"base_url": "https://jira.example.com"}, project_id="proj_rca")

    async def _fake_acreate_issue(project_id: str, payload: Dict[str, Any], config: Dict[str, Any] = None):
        return {"external_ref": "JIRA-888", "url": "https://jira.example.com/browse/JIRA-888"}

    monkeypatch.setattr(jira, "acreate_issue", _fake_acreate_issue)

    push_res = client.post(
        f"/qa/rca/incidents/{inc_id}/push-ticket",
        json={"project_id": "proj_rca", "tracker_id": "jira", "uat_execution_id": ex["id"]},
        headers=qc_hdr,
    )
    assert push_res.status_code == 200, push_res.text
    push_data = push_res.json()
    assert push_data["external_ref"] == "JIRA-888"
    assert "JIRA-888" in push_data["incident"]["ticket_refs"]

    # Sanitized HTTP 500 with correlation_id (no secret/stacktrace leaked)
    def _boom(**_kwargs):
        raise RuntimeError("SECRET_DB_DSN=postgres://admin:supersecret@db/prod")

    monkeypatch.setattr(qc_uat, "list_uat_cycles", _boom)
    res_500 = client.get("/qa/uat/cycles?project_id=proj_rca", headers=qc_hdr)
    assert res_500.status_code == 500
    body_500 = res_500.json()
    assert body_500["detail"] == "Internal server error."
    assert len(body_500["correlation_id"]) == 12
    assert "SECRET_DB_DSN" not in res_500.text
    assert "supersecret" not in res_500.text
