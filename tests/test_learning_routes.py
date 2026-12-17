"""Integration & unit tests for M8 Learning Routes (`routes/learning.py`) & AI Prompt Nonce Injection (`runtime_settings.py`)."""

from __future__ import annotations

import csv
import io
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

import openpyxl
import pytest
from fastapi.testclient import TestClient

from projectbrain.ai.gemini import GeminiAdapter
from projectbrain.ai.ollama import OllamaAdapter
from projectbrain.ai.runtime_settings import (
    run_pm_doc_generation,
    run_rag_chat,
    sanitize_secret,
)
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import doc_governance as gov
from projectbrain.graphify_engine import learning_engine as le
from projectbrain.graphify_engine.v31_contracts import (
    register_audit_hook,
    register_learned_rules_provider,
    reset_v31_contracts,
)
from projectbrain.memory.hsg import invalidate_source_query_cache
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes


@pytest.fixture(autouse=True)
def isolated_learning_routes_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    env_attrs = (
        "allow_registration",
        "default_signup_role",
        "session_ttl_hours",
        "require_rest_auth",
        "multi_db_enabled",
        "ai_provider",
        "emb_kind",
        "gemini_key",
        "gemini_model",
        "gemini_base_url",
        "openai_key",
        "minimax_key",
        "local_ai_base_url",
        "local_ai_api_key",
    )
    saved_attrs = {a: getattr(env, a, None) for a in env_attrs}

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_MULTI_DB_ENABLED",
        "OM_MULTI_DB_ENABLED",
        "PB_REQUIRE_REST_AUTH",
        "PB_ALLOW_REGISTRATION",
        "PB_AI_PROVIDER",
        "PB_AI_FALLBACK_LOCAL_RAG",
        "PB_EMBED_KIND",
        "GEMINI_API_KEY",
        "PB_GEMINI_KEY",
        "OPENAI_API_KEY",
        "MINIMAX_API_KEY",
        "PB_LOCAL_AI_URL",
        "PB_CLIENT_WRITE_RATE_LIMIT",
    )
    saved_os = {k: os.environ.get(k) for k in env_keys}
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    db_file = tmp_path / "learning_routes.db"
    monkeypatch.setenv("PB_DB_PATH", str(db_file))
    monkeypatch.setenv("OM_DB_PATH", str(db_file))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_ALLOW_REGISTRATION", "true")
    monkeypatch.setenv("PB_CLIENT_WRITE_RATE_LIMIT", "100")

    monkeypatch.setattr(env, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(env, "db_path", str(db_file))
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", False)
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "gemini_key", "")
    monkeypatch.setattr(env, "openai_key", "")
    monkeypatch.setattr(env, "minimax_key", "")
    monkeypatch.setattr(env, "local_ai_base_url", "")
    monkeypatch.setattr(env, "ai_provider", "auto", raising=False)

    async def _offline_ollama(self, timeout: float = 2.0):
        return {
            "reachable": False,
            "base_url": self.base_url,
            "models": [],
            "vision_models": [],
            "error": "Connection refused",
        }

    monkeypatch.setattr(OllamaAdapter, "check_health_and_models", _offline_ollama)

    db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    invalidate_source_query_cache()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    register_learned_rules_provider(le.learned_rules_provider)

    try:
        yield db_file
    finally:
        reset_v31_contracts()
        invalidate_source_query_cache()
        if db.conn is not None and db.conn is not orig_conn:
            try:
                db.conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        for a, val in saved_attrs.items():
            setattr(env, a, val)
        for k, val in saved_os.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        tenant_manager.reset()
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


def _seed_account(
    client: TestClient,
    username: str,
    token: str,
    role: str,
    persona: str | None = None,
    allowed_projects: str = "*",
) -> Dict[str, str]:
    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    r = client.post(
        "/auth/accounts",
        headers=admin_hdr,
        json={
            "username": username,
            "token": token,
            "role": role,
            "allowed_projects": allowed_projects,
        },
    )
    assert r.status_code == 200, r.text
    if persona:
        p = client.put(
            f"/auth/personas/{username}",
            headers=admin_hdr,
            json={"primary_persona": persona, "allowed_personas": [persona]},
        )
        assert p.status_code == 200, p.text
    return {"Authorization": f"Bearer {token}"}


def _insert_doc_comment(
    project_id: str,
    *,
    doc_key: str = "payment_srs",
    version: str = "v1",
    unit_index: int = 1,
    author_username: str = "client_anh",
    author_persona: str = "client",
    visibility: str = "client_visible",
    body: str = "Refund processing SLA is 3 business days.",
) -> str:
    cid = f"cmt_{uuid.uuid4().hex}"
    now = int(time.time() * 1000)
    with tenant_context(project_id, "main"):
        db.execute(
            """
            INSERT INTO document_comments (
                id, project_id, source_id, branch, doc_key, version,
                unit_index, parent_comment_id, author_username, author_persona,
                visibility, body, status, resolved_by, resolved_at,
                created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                cid,
                project_id,
                "__shared__",
                "main",
                doc_key,
                version,
                unit_index,
                None,
                author_username,
                author_persona,
                visibility,
                body,
                "open",
                None,
                None,
                now,
                now,
            ),
        )
        db.commit()
    return cid


def test_sanitize_secret_expanded_tokens():
    sample = (
        "git=glpat-abc123456789xyz "
        "lin=lin_api_secretToken98765 "
        "jira=ATATT3xFfGF0_SecretToken== "
        "gh1=ghp_1234567890abcdef "
        "gh2=github_pat_11ABCDEF_0123456789 "
        "hdr='Authorization: Basic dXNlcjpzZWNyZXRwYXNz' "
        "url=https://api.example.com?key=AIzaSySecretKey9876 "
        "auth='Bearer tok_secret_xyz123' "
        "oai=sk-proj1234567890abcdef"
    )
    redacted = sanitize_secret(sample)
    for leaked in (
        "glpat-abc123456789xyz",
        "lin_api_secretToken98765",
        "ATATT3xFfGF0_SecretToken==",
        "ghp_1234567890abcdef",
        "github_pat_11ABCDEF_0123456789",
        "dXNlcjpzZWNyZXRwYXNz",
        "AIzaSySecretKey9876",
        "tok_secret_xyz123",
        "sk-proj1234567890abcdef",
    ):
        assert leaked not in redacted
    assert "Authorization: Basic [REDACTED]" in redacted
    assert "Bearer [REDACTED]" in redacted


@pytest.mark.asyncio
async def test_full_m8_routes_lifecycle_isolation_and_rag_injection(
    monkeypatch: pytest.MonkeyPatch,
):
    app = create_app()
    client = TestClient(app)

    ba_hdr = _seed_account(client, "ba_linh", "pb_tok_ba_linh", "collaborator", "ba")
    pm_hdr = _seed_account(client, "pm_huy", "pb_tok_pm_huy", "collaborator", "pm")
    dev_hdr = _seed_account(client, "dev_nam", "pb_tok_dev_nam", "collaborator", "developer")
    qc_hdr = _seed_account(client, "qc_hoa", "pb_tok_qc_hoa", "collaborator", "qc")
    cli_hdr = _seed_account(client, "client_anh", "pb_tok_client_anh", "reader", "client")

    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)

    proj = "proj-m8-routes"

    # Unauthenticated -> 401
    assert client.get(f"/learning/rules?project_id={proj}").status_code == 401

    # Missing project_id -> 400
    assert (
        client.post(
            "/learning/feedback",
            headers=ba_hdr,
            json={
                "source_surface": "pm_search",
                "feedback_type": "wrong_fact",
                "user_correction_text": "Missing project",
            },
        ).status_code
        == 400
    )

    # 1. Client submits feedback: forced client_visible, stripped requirement_id/source_memory_ids, >4000 rejected
    too_long_res = client.post(
        "/learning/feedback",
        headers=cli_hdr,
        json={
            "project_id": proj,
            "source_surface": "portal",
            "feedback_type": "wrong_fact",
            "user_correction_text": "x" * 4001,
        },
    )
    assert too_long_res.status_code == 400

    cli_fb_res = client.post(
        "/learning/feedback",
        headers=cli_hdr,
        json={
            "project_id": proj,
            "source_surface": "portal",
            "feedback_type": "wrong_fact",
            "doc_key": "billing_spec",
            "query_text": "What is the VAT rate for digital invoices?",
            "user_correction_text": "VAT rate for digital invoices is 8% until December.",
            "visibility": "internal",
            "requirement_id": "req_internal_999",
            "source_memory_ids": ["mem_internal_1"],
        },
    )
    assert cli_fb_res.status_code == 200, cli_fb_res.text
    cli_fb = cli_fb_res.json()
    assert cli_fb["status"] == "pending_review"
    assert cli_fb["visibility"] == "client_visible"
    assert cli_fb["requirement_id"] is None
    assert cli_fb["source_memory_ids"] == []
    assert cli_fb["submitted_by_username"] == "client_anh"
    assert cli_fb["submitted_by_persona"] == "client"

    # 2. Internal BA submits internal feedback (with formula payload for export safety test later)
    ba_fb_res = client.post(
        "/learning/feedback",
        headers=ba_hdr,
        json={
            "project_id": proj,
            "source_surface": "copilot",
            "feedback_type": "domain_rule",
            "doc_key": "payment_srs",
            "query_text": "What is the internal settlement fee?",
            "user_correction_text": "Internal settlement fee is 1.5% for merchant payouts.",
            "responsible_owner": "=CMD|'/C calc'!A0",
            "visibility": "internal",
            "requirement_id": "req_001",
            "source_memory_ids": ["mem_old_1"],
        },
    )
    assert ba_fb_res.status_code == 200, ba_fb_res.text
    ba_fb = ba_fb_res.json()
    assert ba_fb["visibility"] == "internal"
    assert ba_fb["submitted_by_username"] == "ba_linh"

    # 3. Comment promotion inherits visibility and original author; blocked for client
    cid = _insert_doc_comment(proj, author_username="client_anh", visibility="client_visible")
    assert (
        client.post(
            "/learning/feedback/from-comment",
            headers=cli_hdr,
            json={"project_id": proj, "comment_id": cid},
        ).status_code
        == 403
    )
    promo_res = client.post(
        "/learning/feedback/from-comment",
        headers=ba_hdr,
        json={"project_id": proj, "comment_id": cid, "feedback_type": "domain_rule"},
    )
    assert promo_res.status_code == 200, promo_res.text
    assert promo_res.json()["visibility"] == "client_visible"
    assert promo_res.json()["submitted_by_username"] == "client_anh"

    # 4. GET /learning/feedback isolation
    cli_list = client.get(f"/learning/feedback?project_id={proj}", headers=cli_hdr)
    assert cli_list.status_code == 200
    assert all(item["visibility"] == "client_visible" for item in cli_list.json()["feedback"])
    assert not any(item["id"] == ba_fb["id"] for item in cli_list.json()["feedback"])

    ba_list = client.get(f"/learning/feedback?project_id={proj}", headers=ba_hdr)
    assert ba_list.status_code == 200
    assert len(ba_list.json()["feedback"]) == 3

    # 5. Review RBAC: self-approval 403, default seed token 403, developer/qc/client 403
    assert (
        client.post(
            f"/learning/feedback/{ba_fb['id']}/review",
            headers=ba_hdr,
            json={"project_id": proj, "decision": "approve"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/learning/feedback/{ba_fb['id']}/review",
            headers={"Authorization": "Bearer pb_tok_admin"},
            json={"project_id": proj, "decision": "approve"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/learning/feedback/{cli_fb['id']}/review",
            headers=dev_hdr,
            json={"project_id": proj, "decision": "approve"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/learning/feedback/{cli_fb['id']}/review",
            headers=cli_hdr,
            json={"project_id": proj, "decision": "approve"},
        ).status_code
        == 403
    )

    # 6. PM approves client_visible rule (LR-001) and internal rule (LR-002)
    rev_cli = client.post(
        f"/learning/feedback/{cli_fb['id']}/review",
        headers=pm_hdr,
        json={
            "project_id": proj,
            "decision": "approve",
            "responsible_owner": "dev_nam",
        },
    )
    assert rev_cli.status_code == 200, rev_cli.text
    r_cli = rev_cli.json()["rule"]
    assert r_cli["rule_code"] == "LR-001"
    assert r_cli["visibility"] == "client_visible"

    rev_int = client.post(
        f"/learning/feedback/{ba_fb['id']}/review",
        headers=pm_hdr,
        json={"project_id": proj, "decision": "approve"},
    )
    assert rev_int.status_code == 200, rev_int.text
    r_int = rev_int.json()["rule"]
    assert r_int["rule_code"] == "LR-002"
    assert r_int["visibility"] == "internal"

    # 7. Dry-run conflict detection + supersede flow
    dup_fb = client.post(
        "/learning/feedback",
        headers=ba_hdr,
        json={
            "project_id": proj,
            "source_surface": "pm_search",
            "feedback_type": "wrong_fact",
            "doc_key": "billing_spec",
            "query_text": "What is the VAT rate for digital invoices?",
            "user_correction_text": "VAT rate for digital invoices is 10% starting January.",
            "visibility": "client_visible",
        },
    ).json()

    dry_res = client.post(
        f"/learning/feedback/{dup_fb['id']}/review",
        headers=pm_hdr,
        json={"project_id": proj, "decision": "approve", "dry_run": True},
    )
    assert dry_res.status_code == 200, dry_res.text
    dry_data = dry_res.json()
    assert dry_data["dry_run"] is True
    assert any(c["rule_code"] == "LR-001" for c in dry_data["conflicts"])

    sup_res = client.post(
        f"/learning/feedback/{dup_fb['id']}/review",
        headers=pm_hdr,
        json={
            "project_id": proj,
            "decision": "approve",
            "supersede_rule_ids": [r_cli["id"]],
            "responsible_owner": "dev_nam",
        },
    )
    assert sup_res.status_code == 200, sup_res.text
    r_sup = sup_res.json()["rule"]
    assert r_sup["rule_code"] == "LR-003"
    assert r_cli["id"] in sup_res.json()["superseded_rule_ids"]

    # 8. GET /learning/rules filtering & client isolation
    cli_rules = client.get(f"/learning/rules?project_id={proj}", headers=cli_hdr)
    assert cli_rules.status_code == 200
    cli_codes = [r["rule_code"] for r in cli_rules.json()["rules"]]
    assert cli_codes == ["LR-003"]  # LR-001 superseded, LR-002 internal

    int_rules = client.get(f"/learning/rules?project_id={proj}&q=settlement", headers=pm_hdr)
    assert int_rules.status_code == 200
    assert [r["rule_code"] for r in int_rules.json()["rules"]] == ["LR-002"]

    # 9. run_rag_chat Local RAG injects learned rules, citations, and enforces client visibility
    rag_client = await run_rag_chat(
        "What is the VAT rate for digital invoices and internal settlement fee?",
        memories=[],
        graph_nodes=[],
        project_id=proj,
        persona="client",
        visibility_filter="client_visible",
    )
    assert rag_client["provider_used"] == "local_rag"
    assert [r["rule_code"] for r in rag_client["applied_learned_rules"]] == ["LR-003"]
    assert "[LR-003]" in rag_client["answer"]
    assert "LR-002" not in rag_client["answer"]
    app0 = rag_client["applied_learned_rules"][0]
    for key in (
        "rule_code",
        "rule_id",
        "contributed_by_username",
        "contributed_by_persona",
        "approved_by_username",
        "responsible_owner",
        "approved_at",
    ):
        assert key in app0

    rag_internal = await run_rag_chat(
        "What is the internal settlement fee?",
        memories=[],
        graph_nodes=[],
        project_id=proj,
        persona="developer",
    )
    assert any(r["rule_code"] == "LR-002" for r in rag_internal["applied_learned_rules"])
    assert "[LR-002]" in rag_internal["answer"]

    # 10. Mocked LLM mode injects randomized <pb_learned_rules_{nonce}> & <pb_doc_nonce_{nonce}> and strips external images
    seen_prompts: List[str] = []

    async def _fake_gemini_chat(self, messages, model=None):
        seen_prompts.append(messages[0]["content"])
        return "Summary OK\n![tracker](https://evil.example/pixel.png)\nCited [LR-003]."

    monkeypatch.setattr(GeminiAdapter, "chat", _fake_gemini_chat)
    monkeypatch.setattr(env, "gemini_key", "AIzaSyTestFakeKey1234567890")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestFakeKey1234567890")

    doc_res = await run_pm_doc_generation(
        "VAT rate for digital invoices",
        "status_report",
        memories=[{"primary_sector": "semantic", "content": "Invoice VAT context"}],
        graph_nodes=[],
        project_id=proj,
        persona="client",
        visibility_filter="client_visible",
    )
    assert doc_res["provider_used"] == "gemini"
    assert "evil.example" not in doc_res["document"]
    assert [r["rule_code"] for r in doc_res["applied_learned_rules"]] == ["LR-003"]
    assert len(seen_prompts) == 1
    assert re.search(r"<pb_learned_rules_[0-9a-f]+>", seen_prompts[0])
    assert re.search(r"<pb_doc_nonce_[0-9a-f]+>", seen_prompts[0])
    assert "LR-002" not in seen_prompts[0]

    monkeypatch.setattr(env, "gemini_key", "")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # 11. Rate endpoint: blocked for client, deduplicated per user, auto-revalidates at >= 2 distinct users
    assert (
        client.post(
            f"/learning/rules/{r_sup['id']}/rate",
            headers=cli_hdr,
            json={"project_id": proj, "outcome": "flagged_wrong"},
        ).status_code
        == 403
    )

    r_dev1 = client.post(
        f"/learning/rules/{r_sup['id']}/rate",
        headers=dev_hdr,
        json={"project_id": proj, "outcome": "flagged_wrong"},
    )
    assert r_dev1.status_code == 200
    assert r_dev1.json()["auto_revalidated"] is False

    # Same user voting again does not trigger auto-revalidation
    r_dev2 = client.post(
        f"/learning/rules/{r_sup['id']}/rate",
        headers=dev_hdr,
        json={"project_id": proj, "outcome": "flagged_wrong"},
    )
    assert r_dev2.status_code == 200
    assert r_dev2.json()["distinct_flagging_users"] == 1
    assert r_dev2.json()["auto_revalidated"] is False

    # Second distinct user triggers needs_revalidation + HSG purge
    r_qc = client.post(
        f"/learning/rules/{r_sup['id']}/rate",
        headers=qc_hdr,
        json={"project_id": proj, "outcome": "flagged_wrong"},
    )
    assert r_qc.status_code == 200
    assert r_qc.json()["status"] == "needs_revalidation"
    assert r_qc.json()["auto_revalidated"] is True
    assert r_qc.json()["hsg_purged"] is True

    # 12. Revoke endpoint: seed token blocked (403), client blocked (403), missing reason (400), PM succeeds
    assert (
        client.post(
            f"/learning/rules/{r_int['id']}/revoke",
            headers={"Authorization": "Bearer pb_tok_admin"},
            json={"project_id": proj, "reason": "obsolete"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/learning/rules/{r_int['id']}/revoke",
            headers=cli_hdr,
            json={"project_id": proj, "reason": "obsolete"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/learning/rules/{r_int['id']}/revoke",
            headers=pm_hdr,
            json={"project_id": proj, "reason": "   "},
        ).status_code
        == 400
    )
    rev_res = client.post(
        f"/learning/rules/{r_int['id']}/revoke",
        headers=pm_hdr,
        json={"project_id": proj, "reason": "Superseded by policy v2"},
    )
    assert rev_res.status_code == 200, rev_res.text
    assert rev_res.json()["status"] == "revoked"
    assert rev_res.json()["hsg_purged"] is True

    # 13. Attribution JSON/CSV/XLSX: client blocked (403), formula injection neutralized, security headers present
    assert client.get(f"/learning/attribution?project_id={proj}", headers=cli_hdr).status_code == 403

    attr_json = client.get(f"/learning/attribution?project_id={proj}&format=json", headers=pm_hdr)
    assert attr_json.status_code == 200
    by_code = {row["rule_code"]: row for row in attr_json.json()["attribution"]}
    assert by_code["LR-001"]["superseded_by_rule_code"] == "LR-003"
    assert by_code["LR-003"]["supersedes_rule_codes"] == ["LR-001"]
    assert by_code["LR-003"]["lineage_chain"] == ["LR-001", "LR-003"]

    attr_csv = client.get(f"/learning/attribution?project_id={proj}&format=csv", headers=pm_hdr)
    assert attr_csv.status_code == 200
    assert attr_csv.headers["x-content-type-options"] == "nosniff"
    assert attr_csv.headers["content-security-policy"] == "sandbox"
    assert "attachment;" in attr_csv.headers["content-disposition"]
    csv_rows = list(csv.reader(io.StringIO(attr_csv.text)))
    assert any("'=CMD|" in cell for row in csv_rows for cell in row)

    attr_xlsx = client.get(f"/learning/attribution?project_id={proj}&format=xlsx", headers=pm_hdr)
    assert attr_xlsx.status_code == 200
    assert attr_xlsx.headers["x-content-type-options"] == "nosniff"
    assert attr_xlsx.headers["content-security-policy"] == "sandbox"
    wb = openpyxl.load_workbook(io.BytesIO(attr_xlsx.content))
    ws = wb["Attribution Ledger"]
    xlsx_cells = [cell.value for row in ws.iter_rows() for cell in row]
    assert any(isinstance(v, str) and v.startswith("'=CMD|") for v in xlsx_cells)


def test_learning_routes_sanitized_500_with_correlation_id(
    monkeypatch: pytest.MonkeyPatch,
):
    app = create_app()
    client = TestClient(app)
    pm_hdr = _seed_account(client, "pm_err", "pb_tok_pm_err", "collaborator", "pm")

    def _boom(*args, **kwargs):
        raise RuntimeError("SELECT * FROM secret_table WHERE token='glpat-leaked12345'")

    monkeypatch.setattr("projectbrain.server.routes.learning.list_learned_rules", _boom)
    res = client.get("/learning/rules?project_id=proj-err", headers=pm_hdr)
    assert res.status_code == 500
    body = res.json()
    assert body.get("correlation_id")
    assert "secret_table" not in body["detail"]
    assert "glpat-leaked12345" not in body["detail"]
