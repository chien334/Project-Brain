"""Tests for PM Copilot Unified Search, Pinned Doc Versions, and QC Testcase Generator + XLSX Export."""

from __future__ import annotations

import asyncio
import io
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List

import openpyxl
import pytest
from fastapi.testclient import TestClient

from projectbrain.ai.ollama import OllamaAdapter
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import (
    doc_governance as gov,
    doc_scope_engine,
    doc_versioning,
    learning_engine as le,
    qc_uat,
)
from projectbrain.graphify_engine.models import GraphDelta, GraphNode
from projectbrain.graphify_engine.store import get_graph_store
from projectbrain.graphify_engine.v31_contracts import (
    register_audit_hook,
    register_learned_rules_provider,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.memory.hsg import invalidate_query_cache, invalidate_source_query_cache
from projectbrain.plugins import reset_default_registry
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.security_guards import clear_webhook_nonce_cache


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate master/tenant SQLite DBs, blobs, auth, and offline AI providers."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_multi_db = getattr(env, "multi_db_enabled", True)
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    env_attrs = (
        "allow_registration",
        "default_signup_role",
        "gemini_key",
        "openai_key",
        "minimax_key",
        "local_ai_base_url",
        "local_ai_api_key",
        "ai_provider",
    )
    saved_attrs = {a: getattr(env, a, None) for a in env_attrs}

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_GRAPH_DB_PATH",
        "OM_GRAPH_DB_PATH",
        "PB_DOC_BLOBS_DIR",
        "PB_STORE_RAW_DOC_BLOBS",
        "PB_MULTI_DB_ENABLED",
        "OM_MULTI_DB_ENABLED",
        "PB_REQUIRE_REST_AUTH",
        "PB_REQUIRE_DOC_APPROVAL",
        "PB_ALLOW_REGISTRATION",
        "PB_READ_ONLY",
        "OM_READ_ONLY",
        "PB_SECRET_KEY",
        "GEMINI_API_KEY",
        "PB_GEMINI_KEY",
        "OPENAI_API_KEY",
        "MINIMAX_API_KEY",
        "PB_LOCAL_AI_URL",
    )
    orig_os = {k: os.environ.get(k) for k in env_keys}
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    ws = tmp_path / "copilot_qc_ws"
    ws.mkdir(parents=True, exist_ok=True)
    blobs_dir = tmp_path / "doc_blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    master_db = tmp_path / "copilot_qc_test.sqlite"

    monkeypatch.chdir(ws)
    monkeypatch.setenv("PB_DB_PATH", str(master_db))
    monkeypatch.setenv("OM_DB_PATH", str(master_db))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(master_db))
    monkeypatch.setenv("OM_GRAPH_DB_PATH", str(master_db))
    monkeypatch.setenv("PB_DOC_BLOBS_DIR", str(blobs_dir))
    monkeypatch.setenv("PB_STORE_RAW_DOC_BLOBS", "true")
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setenv("PB_ALLOW_REGISTRATION", "false")
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("OM_READ_ONLY", "false")
    monkeypatch.setenv("PB_SECRET_KEY", "test-copilot-qc-secret-key")

    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_db}")
    monkeypatch.setattr(env, "db_path", str(master_db))
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "root_branch", "main")
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", True)
    monkeypatch.setattr(env, "gemini_key", "")
    monkeypatch.setattr(env, "openai_key", "")
    monkeypatch.setattr(env, "minimax_key", "")
    monkeypatch.setattr(env, "local_ai_base_url", "")
    monkeypatch.setattr(env, "ai_provider", "local_rag", raising=False)

    async def _offline_ollama(self, timeout: float = 2.0):
        return {
            "reachable": False,
            "base_url": self.base_url,
            "models": [],
            "vision_models": [],
            "error": "Connection refused",
        }

    monkeypatch.setattr(OllamaAdapter, "check_health_and_models", _offline_ollama)

    tenant_manager.reset()
    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    tenant_manager.bind_master_db(db)
    tenant_manager.ensure_master_catalog()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    clear_webhook_nonce_cache()
    reset_default_registry()
    invalidate_query_cache()
    invalidate_source_query_cache()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    register_uat_status_provider(qc_uat.uat_status_provider)
    register_learned_rules_provider(le.learned_rules_provider)

    try:
        yield {"workspace": ws, "blobs_dir": blobs_dir}
    finally:
        clear_webhook_nonce_cache()
        reset_default_registry()
        reset_v31_contracts()
        tenant_manager.reset()
        invalidate_query_cache()
        invalidate_source_query_cache()
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.root_branch = orig_root_branch
        env.multi_db_enabled = orig_multi_db
        env.require_rest_auth = orig_require_rest
        for attr, val in saved_attrs.items():
            setattr(env, attr, val)
        for key, prev_val in orig_os.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val


def _seed_project_and_actors(
    client: TestClient,
    project_id: str = "demo_proj",
) -> Dict[str, Any]:
    """Create rotated admin + QC/PM collaborator accounts, multi-version docs, graph symbols, and M9 ACL deny rule."""
    r_rot = client.post(
        "/auth/accounts/admin/rotate-token",
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert r_rot.status_code == 200, r_rot.text
    admin_headers = {"Authorization": f"Bearer {r_rot.json()['token']}"}
    admin_username = "admin"

    qc_token = "pb_tok_qc_alice_copilot"
    r_acc = client.post(
        "/auth/accounts",
        json={
            "username": "qc_alice",
            "token": qc_token,
            "role": "collaborator",
            "allowed_projects": project_id,
            "allowed_tools": "*",
            "password": "StrongPassword123!",
        },
        headers=admin_headers,
    )
    assert r_acc.status_code == 200, r_acc.text

    r_per = client.put(
        "/auth/personas/qc_alice",
        json={"primary_persona": "qc", "allowed_personas": ["qc", "pm"]},
        headers=admin_headers,
    )
    assert r_per.status_code == 200, r_per.text
    qc_headers = {"Authorization": f"Bearer {qc_token}"}

    r_ai = client.put("/pm/ai-settings", json={"provider": "local_rag"}, headers=admin_headers)
    assert r_ai.status_code == 200, r_ai.text
    now_ms = int(time.time() * 1000)

    # Ingest payment_gateway_spec v1.0.0 then v1.1.0 (so v1.0.0 is superseded and v1.1.0 is active)
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="payment_gateway_spec.md",
            markdown_content=(
                "# Payment Gateway Specification\n\n"
                "## Refund Limit Rules\n"
                "- REQ-PAY-001: Maximum refund amount is LEGACY_CAP_5000_USD per transaction.\n"
                "- Given an authenticated merchant\n"
                "- When submitting a refund exceeding 5000 USD\n"
                "- Then the gateway must reject with HTTP 400 ERR_REFUND_LIMIT.\n"
            ),
            project_id=project_id,
            branch="main",
            author=admin_username,
            doc_key="payment_gateway_spec",
            doc_version="v1.0.0",
            scope="project_shared",
            doc_role="spec",
            initial_status="active",
            title="Payment Gateway Spec",
            folder_path="/specs/payment",
            created_by_username=admin_username,
        )
    )
    time.sleep(0.01)
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="payment_gateway_spec.md",
            markdown_content=(
                "# Payment Gateway Specification\n\n"
                "## Refund Limit Rules\n"
                "- REQ-PAY-001: Maximum refund amount is UPDATED_CAP_15000_USD per transaction.\n"
                "- Given an authenticated merchant\n"
                "- When submitting a refund exceeding 15000 USD\n"
                "- Then the gateway must reject with HTTP 422 ERR_REFUND_OVER_LIMIT.\n\n"
                "## Webhook Signature\n"
                "- Must verify HMAC-SHA256 webhook signature within 300 seconds.\n"
            ),
            project_id=project_id,
            branch="main",
            author=admin_username,
            doc_key="payment_gateway_spec",
            doc_version="v1.1.0",
            scope="project_shared",
            doc_role="spec",
            initial_status="active",
            title="Payment Gateway Spec",
            folder_path="/specs/payment",
            created_by_username=admin_username,
        )
    )

    # Ingest a confidential doc that will be DENIED to qc_alice via M9 ACL
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="secret_payroll_spec.md",
            markdown_content=(
                "# Confidential Executive Payroll\n\n"
                "## Compensation Formula\n"
                "- SECRET_EXEC_BONUS_TOKEN_999 must never be leaked to unauthorized users.\n"
                "- Must require CFO dual approval with HTTP 403 for unauthorized access.\n"
            ),
            project_id=project_id,
            branch="main",
            author=admin_username,
            doc_key="secret_payroll_spec",
            doc_version="v1.0.0",
            scope="project_shared",
            doc_role="spec",
            initial_status="active",
            title="Secret Payroll Spec",
            folder_path="/hr/confidential",
            created_by_username=admin_username,
        )
    )

    # Grant M9 explicit DENY on secret_payroll_spec for qc_alice
    doc_scope_engine.grant_document_access(
        project_id,
        subject_type="username",
        subject_value="qc_alice",
        target_type="doc_key",
        target_value="secret_payroll_spec",
        effect="deny",
        access_level="read",
        granted_by_username=admin_username,
        notes="HR confidential deny",
    )

    # Seed real Graphify code & shared_doc nodes via GraphStore
    store = get_graph_store(project_id=project_id)
    try:
        delta = GraphDelta(
            project_id=project_id,
            branch="main",
            nodes=[
                GraphNode(
                    id="code::process_payment_refund",
                    project_id=project_id,
                    label="process_payment_refund",
                    file_type="code",
                    source_file="src/services/payment_refund.py",
                    metadata={"kind": "function", "signature": "def process_payment_refund(amount, currency)"},
                ),
                GraphNode(
                    id="shared_doc::secret_payroll_spec::sec_1",
                    project_id=project_id,
                    label="secret_payroll_bonus_node",
                    file_type="document",
                    source_file="secret_payroll_spec.md",
                    metadata={"kind": "shared_doc", "doc_key": "secret_payroll_spec"},
                ),
            ],
            edges=[],
            synced_files=[
                {"file_path": "src/services/payment_refund.py"},
                {"file_path": "secret_payroll_spec.md"},
            ],
        )
        store.sync_branch_delta(project_id, "main", delta)
    finally:
        store.close()

    return {
        "project_id": project_id,
        "admin_headers": admin_headers,
        "qc_headers": qc_headers,
    }


def test_copilot_unified_search_versions_symbols_and_m9_acl():
    client = TestClient(create_app())
    ctx = _seed_project_and_actors(client, "proj_unified")

    # 1. Query with include_source_code=True as qc_alice -> gets payment_gateway_spec + versions + code symbol; secret doc denied
    resp = client.post(
        "/pm/copilot/unified-search",
        json={
            "project_id": ctx["project_id"],
            "query": "payment refund",
            "branch": "main",
            "include_source_code": True,
        },
        headers=ctx["qc_headers"],
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["project_id"] == ctx["project_id"]
    assert data["total_authorized_docs"] == 1
    doc_keys = [d["doc_key"] for d in data["documents"]]
    assert "payment_gateway_spec" in doc_keys
    assert "secret_payroll_spec" not in doc_keys

    pay_doc = next(d for d in data["documents"] if d["doc_key"] == "payment_gateway_spec")
    assert pay_doc["available_versions"][:2] == ["v1.1.0", "v1.0.0"]

    sym_labels = [s.get("label") for s in data["source_symbols"]]
    assert "process_payment_refund" in sym_labels
    assert "secret_payroll_bonus_node" not in sym_labels
    assert "secret_payroll_spec" in data["active_scope"]["denied_doc_keys"]

    # 2. Query directly targeting denied doc as qc_alice -> 0 documents & 0 leaked doc symbols
    resp_secret = client.post(
        "/pm/copilot/unified-search",
        json={
            "project_id": ctx["project_id"],
            "query": "payroll bonus secret",
            "branch": "main",
            "include_source_code": True,
        },
        headers=ctx["qc_headers"],
    )
    assert resp_secret.status_code == 200
    secret_data = resp_secret.json()
    assert all(d["doc_key"] != "secret_payroll_spec" for d in secret_data["documents"])
    assert all(s.get("label") != "secret_payroll_bonus_node" for s in secret_data["source_symbols"])

    # 3. Empty query lists authorized docs up to top_k and returns empty source_symbols
    resp_empty = client.post(
        "/pm/copilot/unified-search",
        json={
            "project_id": ctx["project_id"],
            "query": "",
            "branch": "main",
            "include_source_code": True,
        },
        headers=ctx["qc_headers"],
    )
    assert resp_empty.status_code == 200
    empty_data = resp_empty.json()
    assert [d["doc_key"] for d in empty_data["documents"]] == ["payment_gateway_spec"]
    assert empty_data["source_symbols"] == []

    # 4. include_source_code=False omits source_symbols even for non-empty query
    resp_no_code = client.post(
        "/pm/copilot/unified-search",
        json={
            "project_id": ctx["project_id"],
            "query": "payment refund",
            "branch": "main",
            "include_source_code": False,
        },
        headers=ctx["qc_headers"],
    )
    assert resp_no_code.status_code == 200
    assert resp_no_code.json()["source_symbols"] == []


def test_pm_search_and_generate_doc_pinned_versions_and_m9_acl():
    client = TestClient(create_app())
    ctx = _seed_project_and_actors(client, "proj_pinned")

    # 1. /pm/search pinning older v1.0.0 loads LEGACY_CAP_5000_USD & includes pinned_documents
    resp_search = client.post(
        "/pm/search",
        json={
            "project_id": ctx["project_id"],
            "query": "What is the maximum refund limit?",
            "branch": "main",
            "doc_versions": {"payment_gateway_spec": "v1.0.0"},
            "include_source_code": True,
        },
        headers=ctx["qc_headers"],
    )
    assert resp_search.status_code == 200, resp_search.text
    sdata = resp_search.json()
    assert len(sdata["pinned_documents"]) == 1
    assert sdata["pinned_documents"][0]["doc_key"] == "payment_gateway_spec"
    assert sdata["pinned_documents"][0]["version"] == "v1.0.0"
    assert any(
        "LEGACY_CAP_5000_USD" in str(m.get("content") or "")
        and (m.get("metadata") or {}).get("pinned") is True
        for m in sdata["source_memories"]
    )
    assert "LEGACY_CAP_5000_USD" in sdata["results"]

    # 2. /pm/search with include_source_code=False returns empty graph_matches
    resp_no_graph = client.post(
        "/pm/search",
        json={
            "project_id": ctx["project_id"],
            "query": "process_payment_refund limit",
            "branch": "main",
            "doc_versions": {"payment_gateway_spec": "v1.0.0"},
            "include_source_code": False,
        },
        headers=ctx["qc_headers"],
    )
    assert resp_no_graph.status_code == 200
    assert resp_no_graph.json()["graph_matches"] == []

    # 3. /pm/search with unauthorized pinned doc_versions MUST be blocked by M9 ACL
    resp_denied = client.post(
        "/pm/search",
        json={
            "project_id": ctx["project_id"],
            "query": "executive payroll bonus",
            "branch": "main",
            "doc_versions": {"secret_payroll_spec": "v1.0.0"},
        },
        headers=ctx["qc_headers"],
    )
    assert resp_denied.status_code == 200, resp_denied.text
    ddata = resp_denied.json()
    assert ddata["pinned_documents"] == []
    assert "SECRET_EXEC_BONUS_TOKEN_999" not in ddata["results"]
    assert all(
        "SECRET_EXEC_BONUS_TOKEN_999" not in str(m.get("content") or "")
        for m in ddata["source_memories"]
    )

    # 4. /pm/generate-doc with pinned v1.0.0 grounds on v1.0.0 and blocks unauthorized pinned doc
    resp_gen = client.post(
        "/pm/generate-doc",
        json={
            "project_id": ctx["project_id"],
            "prompt": "Summarize refund policy and limits",
            "template_key": "prd",
            "branch": "main",
            "doc_versions": {
                "payment_gateway_spec": "v1.0.0",
                "secret_payroll_spec": "v1.0.0",
            },
            "include_source_code": True,
        },
        headers=ctx["qc_headers"],
    )
    assert resp_gen.status_code == 200, resp_gen.text
    gdata = resp_gen.json()
    assert [p["doc_key"] for p in gdata["pinned_documents"]] == ["payment_gateway_spec"]
    assert gdata["pinned_documents"][0]["version"] == "v1.0.0"
    assert "LEGACY_CAP_5000_USD" in gdata["document"]
    assert "SECRET_EXEC_BONUS_TOKEN_999" not in gdata["document"]


def test_qa_generate_testcases_unified_diff_acl_and_auto_add_to_cycle():
    client = TestClient(create_app())
    ctx = _seed_project_and_actors(client, "proj_qcgen")

    # Create a real UAT cycle to test auto_add_to_cycle=True
    cycle_resp = client.post(
        "/qa/uat/cycles",
        json={
            "project_id": ctx["project_id"],
            "name": "UAT Cycle Payment Refund v1.1",
            "release_tag": "v1.1.0",
            "branch": "main",
            "cycle_type": "uat",
        },
        headers=ctx["qc_headers"],
    )
    assert cycle_resp.status_code == 200, cycle_resp.text
    cycle_id = cycle_resp.json()["id"]

    # 1. Unified Doc Version + Source Code + Prompt mode + auto_add_to_cycle=True
    gen_resp = client.post(
        "/qa/generate-testcases",
        json={
            "project_id": ctx["project_id"],
            "doc_keys": ["payment_gateway_spec", "secret_payroll_spec"],
            "doc_versions": {"payment_gateway_spec": "v1.1.0"},
            "branch": "main",
            "prompt": "Test process_payment_refund limits and HMAC webhook validation",
            "include_source_code": True,
            "use_llm": False,
            "max_cases": 10,
            "target_cycle_id": cycle_id,
            "auto_add_to_cycle": True,
        },
        headers=ctx["qc_headers"],
    )
    assert gen_resp.status_code == 200, gen_resp.text
    gdata = gen_resp.json()
    assert gdata["mode"] == "unified"
    assert gdata["total"] >= 2
    assert len(gdata["testcases"]) == gdata["total"]
    assert [d["doc_key"] for d in gdata["used_documents"]] == ["payment_gateway_spec"]
    assert gdata["used_documents"][0]["version"] == "v1.1.0"

    # Verify secret_payroll_spec was NOT read or leaked
    serialized = json.dumps(gdata)
    assert "SECRET_EXEC_BONUS_TOKEN_999" not in serialized
    assert "secret_payroll_bonus_node" not in serialized

    # Verify normalized schema fields on every generated testcase
    required_fields = {
        "title",
        "priority",
        "severity",
        "category",
        "preconditions",
        "steps",
        "expected_result",
        "doc_key",
        "doc_version",
        "source_symbols",
    }
    for tc in gdata["testcases"]:
        assert required_fields.issubset(tc.keys())
        assert tc["doc_key"] == "payment_gateway_spec"
        assert tc["doc_version"] == "v1.1.0"
        assert isinstance(tc["preconditions"], list)
        assert isinstance(tc["steps"], list) and len(tc["steps"]) >= 1
        assert any("process_payment_refund" in s for s in tc["source_symbols"])

    # Verify auto_add_to_cycle persisted real UAT executions
    assert gdata["added_count"] == len(gdata["testcases"])
    assert len(gdata["added_executions"]) == gdata["added_count"]
    execs_resp = client.get(
        f"/qa/uat/cycles/{cycle_id}/executions",
        params={"project_id": ctx["project_id"]},
        headers=ctx["qc_headers"],
    )
    assert execs_resp.status_code == 200
    assert execs_resp.json()["total"] == gdata["added_count"]

    # 2. Diff mode (authorized doc_key v1.0.0 -> v1.1.0)
    diff_resp = client.post(
        "/qa/generate-testcases",
        json={
            "project_id": ctx["project_id"],
            "doc_key": "payment_gateway_spec",
            "from_version": "v1.0.0",
            "to_version": "v1.1.0",
            "branch": "main",
            "use_llm": False,
            "max_cases": 10,
        },
        headers=ctx["qc_headers"],
    )
    assert diff_resp.status_code == 200, diff_resp.text
    ddata = diff_resp.json()
    assert ddata["mode"] == "diff"
    assert ddata["total"] >= 2
    for tc in ddata["testcases"]:
        assert required_fields.issubset(tc.keys())
        assert tc["doc_key"] == "payment_gateway_spec"
        assert tc["doc_version"] == "v1.1.0"

    # 3. Diff mode on DENIED doc_key MUST return 403
    denied_diff_resp = client.post(
        "/qa/generate-testcases",
        json={
            "project_id": ctx["project_id"],
            "doc_key": "secret_payroll_spec",
            "from_version": "v1.0.0",
            "to_version": "v1.0.0",
            "branch": "main",
            "use_llm": False,
        },
        headers=ctx["qc_headers"],
    )
    assert denied_diff_resp.status_code == 403


def test_qa_export_testcases_xlsx_formula_neutralization_and_headers():
    client = TestClient(create_app())
    ctx = _seed_project_and_actors(client, "proj_xlsx")

    payload_cases: List[Dict[str, Any]] = [
        {
            "title": "=CMD|' /C calc'!A0",
            "priority": "P0",
            "severity": "critical",
            "category": "boundary_negative",
            "preconditions": ["+SUM(1,2) user logged in"],
            "steps": ["-2+3 send payload", "Verify rejection"],
            "expected_result": "@HYPERLINK(\"http://evil\",\"click\")",
            "doc_key": "payment_gateway_spec",
            "doc_version": "v1.1.0",
        },
        {
            "title": "Normal happy path refund",
            "priority": "P1",
            "severity": "high",
            "category": "happy_path",
            "preconditions": ["Merchant authenticated"],
            "steps": ["POST /refunds with amount=100"],
            "expected_result": "HTTP 200 OK",
            "doc_key": "payment_gateway_spec",
            "doc_version": "v1.1.0",
        },
    ]

    resp = client.post(
        "/qa/export-testcases-xlsx",
        json={
            "project_id": ctx["project_id"],
            "title": "Payment Refund Testcases",
            "testcases": payload_cases,
        },
        headers=ctx["qc_headers"],
    )
    assert resp.status_code == 200, resp.text
    assert (
        resp.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert 'attachment; filename="' in resp.headers["content-disposition"]
    assert resp.headers["content-disposition"].endswith('.xlsx"')
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-security-policy"] == "sandbox"

    wb = openpyxl.load_workbook(io.BytesIO(resp.content))
    assert "Testcases" in wb.sheetnames
    ws = wb["Testcases"]

    headers = [ws.cell(row=1, column=c).value for c in range(1, 10)]
    assert headers == [
        "#",
        "Title",
        "Priority",
        "Severity",
        "Category",
        "Preconditions",
        "Steps",
        "Expected Result",
        "Doc Ref",
    ]

    # Row 2: CWE-1236 formula injection neutralized with leading apostrophe
    assert ws.cell(row=2, column=1).value == 1
    assert ws.cell(row=2, column=2).value == "'=CMD|' /C calc'!A0"
    assert ws.cell(row=2, column=3).value == "P0"
    assert ws.cell(row=2, column=4).value == "critical"
    assert ws.cell(row=2, column=5).value == "boundary_negative"
    assert ws.cell(row=2, column=6).value == "'+SUM(1,2) user logged in"
    assert ws.cell(row=2, column=7).value == "'-2+3 send payload\nVerify rejection"
    assert ws.cell(row=2, column=8).value == "'@HYPERLINK(\"http://evil\",\"click\")"
    assert ws.cell(row=2, column=9).value == "payment_gateway_spec@v1.1.0"

    # Row 3: Normal case untouched
    assert ws.cell(row=3, column=1).value == 2
    assert ws.cell(row=3, column=2).value == "Normal happy path refund"
    assert ws.cell(row=3, column=8).value == "HTTP 200 OK"
