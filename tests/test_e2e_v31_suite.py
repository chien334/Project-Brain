"""Connected Multi-Stakeholder End-to-End Lifecycle Verification (`M1..M8`, TASK-V31-24).

Executes the full Project-Brain v3.1.0 lifecycle on a shared, auth-enforced
(`PB_REQUIRE_REST_AUTH=true`) multi-DB isolated project with distinct rotated
admin, PM, BA, QC, Tech Lead, and unprofiled Client (`portal:only`) actors:
1. DMS v2 + Mandatory Approval (`M1`, `M2`): Q1 draft isolation, BA self-approval
   403, Tech Lead approve + PM publish, content pagination, DOCX cover download,
   optimistic lock 409, rich content diff, frozen baseline 409 & CR compare,
   non-destructive rollback (`0` OCR), and atomic pre-drop `POST /graphify/promote`.
2. BA Requirements, RTM & OpenAPI Impact (`M4`): EN/VI/JA requirement extraction,
   code/test links, OpenAPI breaking change & code/test blast radius on
   `GET /sources/documents/{doc_key}/impact`, link-preserving re-anchor to `v2`,
   `GET /ba/rtm`, and formula-safe `GET /ba/rtm/export.xlsx`.
3. QC/UAT, Tracker Sync & Client Sign-Off (`M5`, `M7`): zero-key EN/VI/JA
   test-case diff suggestions, UAT Cycle 1 P0 failure + RCA triage, mock
   `TrackerBridgePlugin` issue push, HMAC-SHA256 webhook closed-loop sync
   (`retest_ready`), Cycle 2 regression clone (`retest_failed_and_impacted`),
   QC signoff, and immutable Client UAT signoff (`200`, then `409` on repeat).
4. M8 AI Self-Learning & Accountability (`M8`): `pending_review` isolation,
   `dry_run` conflict detection, PM approval of `LR-001` (`client_visible`) &
   `LR-002` (`internal`), client RAG/Copilot `[LR-001]` citation isolation,
   attribution ledger, 2-user `flagged_wrong` -> `needs_revalidation` + 3-step
   HSG purge, and `revoke` -> 3-step HSG purge.
5. PM Release Gate, Portal Pack & Audit Chain (`M6`, `M7`): `P0..P3` metrics,
   QC + Client signoff verification, `trend_delta`, dual-signed `GO_WITH_WAIVERS`,
   clean `client_summary` release notes, zero-draft `portal/release-pack.zip`,
   and intact hash-chained `GET /dms/audit/verify` (`valid == True`).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List

import docx
import openpyxl
import pytest
from fastapi.testclient import TestClient

from projectbrain.ai.ollama import OllamaAdapter
from projectbrain.ai.runtime_settings import run_rag_chat
from projectbrain.core.config import env
from projectbrain.core.db import db, q
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import ba_rtm
from projectbrain.graphify_engine import doc_governance as gov
from projectbrain.graphify_engine import learning_engine as le
from projectbrain.graphify_engine import qc_uat
from projectbrain.graphify_engine.v31_contracts import (
    register_audit_hook,
    register_learned_rules_provider,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.memory.hsg import invalidate_query_cache, invalidate_source_query_cache
from projectbrain.plugins import reset_default_registry
from projectbrain.plugins.builtins.brain_consumer_plugins import RCATriageMemoryPlugin
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.routes.plugins_v3 import _get_registry_and_bind_db
from projectbrain.server.security_guards import (
    clear_webhook_nonce_cache,
    compute_hmac_webhook_signature,
)
from projectbrain.utils import doc_parser


@pytest.fixture(autouse=True)
def isolated_e2e_v31_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate master DB, tenant DBs, blob directory, and offline AI providers."""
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
        "PB_WEBHOOK_SECRET",
        "PB_CLIENT_WRITE_RATE_LIMIT",
        "GEMINI_API_KEY",
        "PB_GEMINI_KEY",
        "OPENAI_API_KEY",
        "MINIMAX_API_KEY",
        "PB_LOCAL_AI_URL",
    )
    orig_os = {k: os.environ.get(k) for k in env_keys}
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    ws = tmp_path / "e2e_workspace"
    ws.mkdir(parents=True, exist_ok=True)
    blobs_dir = tmp_path / "e2e_doc_blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    master_db = tmp_path / "e2e_v31_suite.sqlite"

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
    monkeypatch.setenv("PB_SECRET_KEY", "test-e2e-v31-fernet-master-key")
    monkeypatch.setenv("PB_CLIENT_WRITE_RATE_LIMIT", "100")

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
        yield {"workspace": ws, "blobs_dir": blobs_dir, "tmp_path": tmp_path}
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
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        if db.conn is not None and not db.is_postgres:
            try:
                db.conn.execute("SELECT 1")
            except Exception:
                db.conn = None
                db.connect()
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


def _seed_persona_user(
    client: TestClient,
    admin_hdr: Dict[str, str],
    username: str,
    token: str,
    role: str,
    allowed_projects: str,
    *,
    persona: str | None = None,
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
        headers=admin_hdr,
    )
    assert res.status_code == 200, res.text
    if persona is not None:
        r_p = client.put(
            f"/auth/personas/{username}",
            json={"primary_persona": persona, "allowed_personas": [persona]},
            headers=admin_hdr,
        )
        assert r_p.status_code == 200, r_p.text
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_e2e_v31_full_multi_stakeholder_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    client = TestClient(app)
    proj = "e2e_v31_pay"

    # ------------------------------------------------------------------
    # Setup: Rotate admin token + seed 5 personas + governance + local RAG
    # ------------------------------------------------------------------
    r_rot = client.post(
        "/auth/accounts/admin/rotate-token",
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert r_rot.status_code == 200, r_rot.text
    admin_hdr = {"Authorization": f"Bearer {r_rot.json()['token']}"}
    assert client.get("/auth/me", headers={"Authorization": "Bearer pb_tok_admin"}).status_code == 401

    pm_hdr = _seed_persona_user(client, admin_hdr, "pm_e2e", "pb_tok_pm_e2e", "collaborator", proj, persona="pm")
    ba_hdr = _seed_persona_user(client, admin_hdr, "ba_e2e", "pb_tok_ba_e2e", "collaborator", proj, persona="ba")
    qc_hdr = _seed_persona_user(client, admin_hdr, "qc_e2e", "pb_tok_qc_e2e", "collaborator", proj, persona="qc")
    tl_hdr = _seed_persona_user(client, admin_hdr, "tl_e2e", "pb_tok_tl_e2e", "collaborator", proj, persona="tech_lead")
    # Unprofiled reader -> Q4 Option A client + portal:only
    cli_hdr = _seed_persona_user(client, admin_hdr, "client_e2e", "pb_tok_client_e2e", "reader", proj)

    cli_me = client.get("/auth/me", headers=cli_hdr).json()["account"]
    assert cli_me["primary_persona"] == "client"
    assert "portal:only" in cli_me["capabilities"]

    assert (
        client.put(
            "/dms/governance-policy",
            json={"project_id": proj, "require_doc_approval": True, "prevent_self_approval": True},
            headers=pm_hdr,
        ).status_code
        == 200
    )
    assert client.put("/pm/ai-settings", json={"provider": "local_rag"}, headers=admin_hdr).status_code == 200

    # ==================================================================
    # PHASE 1: DMS v2 + Mandatory Approval (M1, M2)
    # ==================================================================
    payment_spec_v1 = (
        "# Overview EN\n"
        "REQ-001: Gateway must enforce payment idempotency token E2E_UNIQUE_DRAFT_TOKEN_V1.\n\n"
        "Scenario: Valid payment\n"
        "  Given valid idempotency token\n"
        "  When POST /v1/payments is submitted\n"
        "  Then return 200\n\n"
        "# Thanh toan VI\n"
        "Kịch bản: Hoàn tiền tự động\n"
        "  Cho đơn hàng đã thanh toán\n"
        "  Khi khách hàng hủy trong 24h\n"
        "  Thì hệ thống phải hoàn tiền\n\n"
        "# セッション JA\n"
        "シナリオ: タイムアウト制御\n"
        "  前提 30分間操作なし\n"
        "  もし APIを呼び出す\n"
        "  ならば 401を返す\n"
    )
    r_up1 = client.post(
        "/sources/upload",
        data={
            "project_id": proj,
            "scope": "project_shared",
            "doc_role": "srs",
            "doc_key": "payment_spec",
            "title": "Payment System SRS",
            "change_summary": "Initial v1 draft",
        },
        files={"file": ("payment_spec.md", io.BytesIO(payment_spec_v1.encode("utf-8")), "text/markdown")},
        headers=ba_hdr,
    )
    assert r_up1.status_code == 200, r_up1.text
    up1 = r_up1.json()
    assert up1["doc_version"] == "v1"
    assert up1["doc_status"] == "draft"
    assert up1["approval_status"] == "draft"
    assert up1["created_by_username"] == "ba_e2e"

    # Q1 Draft isolation: invisible to RAG search and Client Portal
    r_rag_draft = client.post(
        "/pm/search",
        json={"project_id": proj, "query": "E2E_UNIQUE_DRAFT_TOKEN_V1"},
        headers=pm_hdr,
    )
    assert r_rag_draft.status_code == 200
    assert "E2E_UNIQUE_DRAFT_TOKEN_V1" not in json.dumps(r_rag_draft.json().get("source_memories") or [])

    r_port_draft = client.get("/portal/summary", params={"project_id": proj}, headers=cli_hdr)
    assert r_port_draft.status_code == 200
    assert "payment_spec" not in {d["doc_key"] for d in r_port_draft.json()["approved_documents"]}
    assert (
        client.get(
            "/sources/documents/payment_spec/versions/v1/content",
            params={"project_id": proj, "source_id": "__shared__"},
            headers=cli_hdr,
        ).status_code
        == 403
    )

    # Submit for review, then verify BA self-approval MUST be blocked 403
    assert (
        client.post(
            "/sources/documents/payment_spec/versions/v1/transition",
            json={"project_id": proj, "scope": "project_shared", "action": "submit_review"},
            headers=ba_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/sources/documents/payment_spec/versions/v1/transition",
            json={"project_id": proj, "scope": "project_shared", "action": "approve"},
            headers=ba_hdr,
        ).status_code
        == 403
    )

    # Tech Lead approves & PM publishes v1 -> active + approved
    assert (
        client.post(
            "/sources/documents/payment_spec/versions/v1/transition",
            json={"project_id": proj, "scope": "project_shared", "action": "approve", "comment": "TL approved v1"},
            headers=tl_hdr,
        ).status_code
        == 200
    )
    r_pub1 = client.post(
        "/sources/documents/payment_spec/versions/v1/transition",
        json={"project_id": proj, "scope": "project_shared", "action": "publish", "comment": "PM published v1"},
        headers=pm_hdr,
    )
    assert r_pub1.status_code == 200, r_pub1.text
    assert r_pub1.json()["activation_result"]["status"] == "active"
    assert r_pub1.json()["memories_created"] > 0

    # Client can now see approved payment_spec@v1 on portal
    r_port_pub = client.get("/portal/summary", params={"project_id": proj}, headers=cli_hdr)
    assert "payment_spec" in {d["doc_key"] for d in r_port_pub.json()["approved_documents"]}

    # Content pagination & DOCX cover-page download headers
    r_pg1 = client.get(
        "/sources/documents/payment_spec/versions/v1/content",
        params={"project_id": proj, "source_id": "__shared__", "unit_offset": 0, "unit_limit": 2},
        headers=cli_hdr,
    )
    assert r_pg1.status_code == 200, r_pg1.text
    assert len(r_pg1.json()["units"]) == 2
    assert r_pg1.json()["has_more"] is True

    r_pg2 = client.get(
        "/sources/documents/payment_spec/versions/v1/content",
        params={"project_id": proj, "source_id": "__shared__", "unit_offset": 2, "unit_limit": 2},
        headers=cli_hdr,
    )
    assert r_pg2.status_code == 200
    assert r_pg2.json()["has_more"] is False

    r_docx = client.get(
        "/sources/documents/payment_spec/versions/v1/download",
        params={"project_id": proj, "source_id": "__shared__", "format": "docx"},
        headers=cli_hdr,
    )
    assert r_docx.status_code == 200, r_docx.text
    assert r_docx.headers.get("content-disposition", "").startswith("attachment;")
    assert r_docx.headers.get("x-content-type-options") == "nosniff"
    assert r_docx.headers.get("content-security-policy") == "sandbox"
    parsed_docx = docx.Document(io.BytesIO(r_docx.content))
    docx_txt = "\n".join(p.text for p in parsed_docx.paragraphs)
    assert "Revision History" in docx_txt
    assert len(parsed_docx.tables) >= 2

    # BA uploads v2: test optimistic lock 409 on stale expected_parent_version first
    payment_spec_v2 = payment_spec_v1.replace(
        "REQ-001: Gateway must enforce payment idempotency token E2E_UNIQUE_DRAFT_TOKEN_V1.",
        "REQ-001: Gateway must enforce payment idempotency token & 24h refund SLA v2.",
    )
    assert (
        client.post(
            "/sources/upload",
            data={
                "project_id": proj,
                "scope": "project_shared",
                "doc_role": "srs",
                "doc_key": "payment_spec",
                "expected_parent_version": "v99",
            },
            files={"file": ("payment_spec.md", io.BytesIO(payment_spec_v2.encode("utf-8")), "text/markdown")},
            headers=ba_hdr,
        ).status_code
        == 409
    )

    r_up2 = client.post(
        "/sources/upload",
        data={
            "project_id": proj,
            "scope": "project_shared",
            "doc_role": "srs",
            "doc_key": "payment_spec",
            "expected_parent_version": "v1",
            "change_summary": "Updated SLA in v2",
        },
        files={"file": ("payment_spec.md", io.BytesIO(payment_spec_v2.encode("utf-8")), "text/markdown")},
        headers=ba_hdr,
    )
    assert r_up2.status_code == 200, r_up2.text
    assert r_up2.json()["doc_version"] == "v2"
    assert r_up2.json()["doc_status"] == "draft"

    assert (
        client.post(
            "/sources/documents/payment_spec/versions/v2/transition",
            json={"project_id": proj, "scope": "project_shared", "action": "submit_review"},
            headers=ba_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/sources/documents/payment_spec/versions/v2/transition",
            json={"project_id": proj, "scope": "project_shared", "action": "approve"},
            headers=tl_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/sources/documents/payment_spec/versions/v2/transition",
            json={"project_id": proj, "scope": "project_shared", "action": "publish"},
            headers=pm_hdr,
        ).status_code
        == 200
    )

    # Rich diff with include_content=true
    r_diff = client.get(
        "/sources/documents/payment_spec/diff",
        params={
            "project_id": proj,
            "source_id": "__shared__",
            "from_version": "v1",
            "to_version": "v2",
            "include_content": "true",
            "include_line_diff": "true",
        },
        headers=ba_hdr,
    )
    assert r_diff.status_code == 200, r_diff.text
    diff_data = r_diff.json()
    assert diff_data["modified"]
    assert "from_markdown" in diff_data["modified"][0]
    assert "to_markdown" in diff_data["modified"][0]

    # Baselines B1 & B2, freeze 409 checks, CR compare
    r_b1 = client.post(
        "/dms/baselines",
        json={
            "project_id": proj,
            "release_tag": "B1",
            "title": "Baseline B1",
            "items": [{"doc_key": "payment_spec", "version": "v1", "source_id": "__shared__"}],
        },
        headers=pm_hdr,
    )
    assert r_b1.status_code == 200, r_b1.text
    b1_id = r_b1.json()["baseline"]["id"]
    assert (
        client.post(f"/dms/baselines/{b1_id}/freeze", json={"project_id": proj}, headers=pm_hdr).status_code
        == 200
    )
    assert (
        client.post(
            f"/dms/baselines/{b1_id}/items",
            json={"project_id": proj, "doc_key": "other_doc", "version": "v1"},
            headers=pm_hdr,
        ).status_code
        == 409
    )
    assert (
        client.delete(
            "/sources/documents/payment_spec",
            params={"project_id": proj, "source_id": "__shared__", "version": "v1", "mode": "archive"},
            headers=pm_hdr,
        ).status_code
        == 409
    )

    r_b2 = client.post(
        "/dms/baselines",
        json={
            "project_id": proj,
            "release_tag": "B2",
            "title": "Baseline B2",
            "items": [{"doc_key": "payment_spec", "version": "v2", "source_id": "__shared__"}],
        },
        headers=pm_hdr,
    )
    assert r_b2.status_code == 200
    b2_id = r_b2.json()["baseline"]["id"]
    assert client.post(f"/dms/baselines/{b2_id}/freeze", json={"project_id": proj}, headers=pm_hdr).status_code == 200

    r_cr = client.get(
        "/dms/baselines/compare",
        params={"project_id": proj, "base_tag": "B1", "target_tag": "B2"},
        headers=pm_hdr,
    )
    assert r_cr.status_code == 200, r_cr.text
    assert r_cr.json()["changed_docs"][0]["doc_key"] == "payment_spec"
    assert r_cr.json()["changed_docs"][0]["from_version"] == "v1"
    assert r_cr.json()["changed_docs"][0]["to_version"] == "v2"

    # Non-destructive rollback -> v3 with ZERO OCR calls
    ocr_calls = 0

    async def _fail_if_ocr(*args, **kwargs):
        nonlocal ocr_calls
        ocr_calls += 1
        raise AssertionError("OCR must NOT execute during non-destructive rollback")

    monkeypatch.setattr(doc_parser, "parse_document", _fail_if_ocr)
    monkeypatch.setattr(doc_parser, "call_ocr_if_available", _fail_if_ocr)

    r_rb = client.post(
        "/sources/documents/payment_spec/rollback",
        json={
            "project_id": proj,
            "scope": "project_shared",
            "target_version": "v1",
            "reason": "Verify zero-OCR rollback",
            "activate": False,
        },
        headers=tl_hdr,
    )
    assert r_rb.status_code == 200, r_rb.text
    rb_data = r_rb.json()
    assert rb_data["new_version"] == "v3"
    assert rb_data["rollback_from_version"] == "v1"
    assert rb_data["ocr_calls"] == 0
    assert ocr_calls == 0

    # Archive unpinned rollback v3 draft so v2 stays latest clean active doc
    assert (
        client.delete(
            "/sources/documents/payment_spec",
            params={"project_id": proj, "source_id": "__shared__", "version": "v3", "mode": "archive"},
            headers=pm_hdr,
        ).status_code
        == 200
    )

    # Pre-drop branch document promotion: seed feature branch + published guide -> promote to main
    assert (
        client.post(
            "/graphify/sync",
            json={
                "project_id": proj,
                "branch": "main",
                "nodes": [
                    {
                        "id": "code_process_payment",
                        "project_id": proj,
                        "label": "process_payment",
                        "file_type": "code",
                        "source_file": "src/payments.py",
                    },
                    {
                        "id": "test_process_payment",
                        "project_id": proj,
                        "label": "test_payment_refund",
                        "file_type": "test",
                        "source_file": "tests/test_payments.py",
                    },
                ],
                "edges": [
                    {
                        "project_id": proj,
                        "source": "test_process_payment",
                        "target": "code_process_payment",
                        "relation": "tests",
                    }
                ],
            },
            headers=tl_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/graphify/sync",
            json={
                "project_id": proj,
                "branch": "feat/e2e-promo",
                "base_branch": "main",
                "partial": True,
                "synced_files_list": ["src/checkout.py"],
                "nodes": [
                    {
                        "id": "code_feat_checkout",
                        "project_id": proj,
                        "label": "CheckoutHandler",
                        "file_type": "code",
                        "source_file": "src/checkout.py",
                    }
                ],
                "edges": [],
            },
            headers=tl_hdr,
        ).status_code
        == 200
    )
    r_feat_doc = client.post(
        "/sources/upload",
        data={
            "project_id": proj,
            "branch": "feat/e2e-promo",
            "base_branch": "main",
            "scope": "project_shared",
            "doc_role": "guide",
            "doc_key": "checkout_guide",
            "title": "Checkout Feature Guide",
        },
        files={"file": ("checkout_guide.md", io.BytesIO(b"# Checkout Guide\nPromoted guide.\n"), "text/markdown")},
        headers=ba_hdr,
    )
    assert r_feat_doc.status_code == 200, r_feat_doc.text
    assert (
        client.post(
            "/sources/documents/checkout_guide/versions/v1/transition",
            json={"project_id": proj, "branch": "feat/e2e-promo", "scope": "project_shared", "action": "submit_review"},
            headers=ba_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/sources/documents/checkout_guide/versions/v1/transition",
            json={"project_id": proj, "branch": "feat/e2e-promo", "scope": "project_shared", "action": "approve"},
            headers=tl_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/sources/documents/checkout_guide/versions/v1/transition",
            json={"project_id": proj, "branch": "feat/e2e-promo", "scope": "project_shared", "action": "publish"},
            headers=pm_hdr,
        ).status_code
        == 200
    )

    r_promo = client.post(
        "/graphify/promote",
        json={"project_id": proj, "branch": "feat/e2e-promo", "include_documents": True, "dry_run": False},
        headers=tl_hdr,
    )
    assert r_promo.status_code == 200, r_promo.text
    assert r_promo.json()["status"] == "promoted"
    assert any(d["doc_key"] == "checkout_guide" for d in r_promo.json()["documents"]["promoted_docs"])

    # Under Q1 require_doc_approval=True, promoted shared doc lands in draft on main for signoff -> publish
    draft_after_promo = client.get(
        "/sources/documents",
        params={"project_id": proj, "branch": "main", "status": "draft"},
        headers=pm_hdr,
    ).json()["documents"]
    assert "checkout_guide" in {d["doc_key"] for d in draft_after_promo}
    assert (
        client.post(
            "/sources/documents/checkout_guide/versions/v1/transition",
            json={"project_id": proj, "branch": "main", "scope": "project_shared", "action": "submit_review"},
            headers=ba_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/sources/documents/checkout_guide/versions/v1/transition",
            json={"project_id": proj, "branch": "main", "scope": "project_shared", "action": "approve"},
            headers=tl_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/sources/documents/checkout_guide/versions/v1/transition",
            json={"project_id": proj, "branch": "main", "scope": "project_shared", "action": "publish"},
            headers=pm_hdr,
        ).status_code
        == 200
    )
    main_docs_after_promo = client.get("/sources/documents", params={"project_id": proj, "branch": "main"}, headers=pm_hdr).json()["documents"]
    assert "checkout_guide" in {d["doc_key"] for d in main_docs_after_promo}

    # ==================================================================
    # PHASE 2: BA Requirements, RTM & OpenAPI Impact (M4)
    # ==================================================================
    # Extract EN/VI/JA requirements directly from payment_spec@v1
    r_ext = client.post(
        "/ba/requirements/extract-from-doc",
        json={
            "project_id": proj,
            "doc_key": "payment_spec",
            "version": "v1",
            "branch": "main",
            "source_id": "__shared__",
        },
        headers=ba_hdr,
    )
    assert r_ext.status_code == 200, r_ext.text
    ext_data = r_ext.json()
    assert ext_data["extracted_count"] >= 3
    gherkin_texts = [r["gherkin_ac"] for r in ext_data["requirements"] if r.get("gherkin_ac")]
    assert any("Given" in g for g in gherkin_texts)
    assert any("Cho" in g and "Thì" in g for g in gherkin_texts)
    assert any("前提" in g and "ならば" in g for g in gherkin_texts)

    # Locate REQ-001 (anchored to v1) and link code symbol & test intent
    req_001 = next(r for r in ext_data["requirements"] if r["req_code"] == "REQ-001")
    req_001_id = req_001["id"]
    for t_type, t_ref in (
        ("code_symbol", "src/payments.py::process_payment"),
        ("test_intent", "tests/test_payments.py::test_payment_refund"),
    ):
        assert (
            client.post(
                f"/ba/requirements/{req_001_id}/links",
                json={"project_id": proj, "target_type": t_type, "target_ref": t_ref},
                headers=ba_hdr,
            ).status_code
            == 200
        )

    # Upload OpenAPI contract v1 -> v2 with breaking change for impact detection
    openapi_v1 = (
        "openapi: 3.0.3\n"
        "info:\n  title: Payment API\n  version: '1.0'\n"
        "paths:\n"
        "  /v1/payments:\n"
        "    post:\n      responses:\n        '200':\n          description: ok\n"
        "    delete:\n      responses:\n        '204':\n          description: deleted\n"
    )
    openapi_v2 = (
        "openapi: 3.0.3\n"
        "info:\n  title: Payment API\n  version: '2.0'\n"
        "paths:\n"
        "  /v1/payments:\n"
        "    post:\n"
        "      parameters:\n"
        "        - name: idempotency_key\n          in: header\n          required: true\n          schema:\n            type: string\n"
        "      responses:\n        '200':\n          description: ok\n"
    )
    for ver, spec_txt in (("v1", openapi_v1), ("v2", openapi_v2)):
        assert (
            client.post(
                "/sources/upload",
                data={"project_id": proj, "scope": "project_shared", "doc_role": "api_contract", "doc_key": "payment_api"},
                files={"file": ("payment_api.yaml", io.BytesIO(spec_txt.encode("utf-8")), "text/yaml")},
                headers=ba_hdr,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/sources/documents/payment_api/versions/{ver}/transition",
                json={"project_id": proj, "scope": "project_shared", "action": "submit_review"},
                headers=ba_hdr,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/sources/documents/payment_api/versions/{ver}/transition",
                json={"project_id": proj, "scope": "project_shared", "action": "approve"},
                headers=tl_hdr,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/sources/documents/payment_api/versions/{ver}/transition",
                json={"project_id": proj, "scope": "project_shared", "action": "publish"},
                headers=pm_hdr,
            ).status_code
            == 200
        )

    r_api_imp = client.get(
        "/sources/documents/payment_api/impact",
        params={"project_id": proj, "from_version": "v1", "to_version": "v2", "source_id": "__shared__"},
        headers=ba_hdr,
    )
    assert r_api_imp.status_code == 200, r_api_imp.text
    api_imp = r_api_imp.json()
    assert api_imp["openapi_diff"]["is_openapi"] is True
    breaking_types = {b["type"] for b in api_imp["openapi_diff"]["breaking_changes"]}
    assert "removed_method" in breaking_types
    assert "added_required_parameter" in breaking_types
    assert api_imp["risk_level"] == "critical"

    # Also verify payment_spec impact detects drifted REQ-001 -> re-anchor to v2 preserving links!
    r_spec_imp = client.get(
        "/sources/documents/payment_spec/impact",
        params={"project_id": proj, "from_version": "v1", "to_version": "v2", "source_id": "__shared__"},
        headers=ba_hdr,
    )
    assert r_spec_imp.status_code == 200, r_spec_imp.text
    spec_imp = r_spec_imp.json()
    assert any(r["req_code"] == "REQ-001" for r in spec_imp["impacted_requirements"])
    assert "tests/test_payments.py::test_payment_refund" in {
        t["target_ref"] for t in spec_imp["impacted_test_targets"]
    }

    v2_content = client.get(
        "/sources/documents/payment_spec/versions/v2/content",
        params={"project_id": proj, "source_id": "__shared__"},
        headers=ba_hdr,
    ).json()
    v2_u0_sha = v2_content["units"][0]["unit_sha256"]
    r_reanchor = client.post(
        f"/ba/requirements/{req_001_id}/reanchor",
        json={
            "project_id": proj,
            "new_doc_version": "v2",
            "new_unit_index": 0,
            "new_unit_sha256": v2_u0_sha,
            "change_reason": "Aligned REQ-001 with payment_spec v2",
        },
        headers=ba_hdr,
    )
    assert r_reanchor.status_code == 200, r_reanchor.text
    assert r_reanchor.json()["doc_version"] == "v2"
    assert r_reanchor.json()["preserved_links_count"] == 2

    # Verify RTM + formula-safe XLSX export
    r_formula_req = client.post(
        "/ba/requirements",
        json={
            "project_id": proj,
            "req_code": "REQ-XLSX-SAFE",
            "title": "=CMD|'/C calc'!A0",
            "doc_key": "payment_spec",
            "doc_version": "v2",
            "unit_index": 0,
            "unit_sha256": v2_u0_sha,
            "priority": "P1",
            "status": "verified",
        },
        headers=ba_hdr,
    )
    assert r_formula_req.status_code == 200
    assert (
        client.patch(
            f"/ba/requirements/{req_001_id}",
            json={"project_id": proj, "status": "verified", "priority": "P0"},
            headers=ba_hdr,
        ).status_code
        == 200
    )

    r_rtm = client.get("/ba/rtm", params={"project_id": proj}, headers=ba_hdr)
    assert r_rtm.status_code == 200, r_rtm.text
    assert r_rtm.json()["summary"]["total"] >= 4

    r_rtm_xlsx = client.get("/ba/rtm/export.xlsx", params={"project_id": proj}, headers=ba_hdr)
    assert r_rtm_xlsx.status_code == 200, r_rtm_xlsx.text
    wb_rtm = openpyxl.load_workbook(io.BytesIO(r_rtm_xlsx.content), data_only=False)
    rtm_cells = [
        c.value
        for sh in wb_rtm.worksheets
        for row in sh.iter_rows()
        for c in row
        if isinstance(c.value, str)
    ]
    assert "=CMD|'/C calc'!A0" not in rtm_cells
    assert "'=CMD|'/C calc'!A0" in rtm_cells

    # ==================================================================
    # PHASE 3: QC/UAT, Tracker Sync & Client Sign-Off (M5, M7)
    # ==================================================================
    r_sug = client.post(
        "/qa/suggest-testcases-from-diff",
        json={
            "project_id": proj,
            "doc_key": "payment_spec",
            "from_version": "v1",
            "to_version": "v2",
            "source_id": "__shared__",
        },
        headers=qc_hdr,
    )
    assert r_sug.status_code == 200, r_sug.text
    assert r_sug.json()["provider_used"] == "heuristic_local"
    assert r_sug.json()["total"] >= 1

    # Create UAT Cycle 1 (`v3.1.0-rc1`) with P1 pass + P0 fail + RCA critical incident
    r_c1 = client.post(
        "/qa/uat/cycles",
        json={"project_id": proj, "name": "UAT Cycle 1 RC1", "release_tag": "v3.1.0-rc1", "cycle_type": "uat"},
        headers=qc_hdr,
    )
    assert r_c1.status_code == 200, r_c1.text
    c1_id = r_c1.json()["id"]

    assert (
        client.post(
            f"/qa/uat/cycles/{c1_id}/executions",
            json={"project_id": proj, "title": "Payment Health", "priority": "P1", "status": "pass"},
            headers=qc_hdr,
        ).status_code
        == 200
    )
    r_p0 = client.post(
        f"/qa/uat/cycles/{c1_id}/executions",
        json={
            "project_id": proj,
            "title": "Idempotent Refund P0",
            "priority": "P0",
            "severity": "critical",
            "requirement_id": req_001_id,
            "status": "fail",
            "actual_result": "HTTP 500 during refund retry",
        },
        headers=qc_hdr,
    )
    assert r_p0.status_code == 200, r_p0.text
    ex_p0_id = r_p0.json()["id"]

    # Create critical RCA incident tied to ex_p0_id
    rca_plugin = RCATriageMemoryPlugin(config={"db": db})
    rca_seeded = await rca_plugin.execute(
        {
            "project_id": proj,
            "run_id": "e2e-run-1",
            "stacktrace_or_log": "HTTP 500 Internal Server Error at /v1/payments/refund",
            "severity": "critical",
            "uat_execution_id": ex_p0_id,
        }
    )
    inc_id = rca_seeded["incident_id"]

    # Configure mock Jira tracker + HMAC webhook -> push ticket + webhook sets `retest_ready`
    webhook_secret = "e2e-v31-webhook-secret-456"
    assert (
        client.put(
            "/plugins/tracker.jira/config",
            json={
                "project_id": proj,
                "config": {
                    "base_url": "https://jira.example.com",
                    "project_key": "PAY",
                    "api_token": "tok_jira_e2e_secret",
                    "webhook_secret": webhook_secret,
                },
            },
            headers=admin_hdr,
        ).status_code
        == 200
    )
    reg = _get_registry_and_bind_db(proj)
    jira = reg.get("tracker.jira")
    assert jira is not None

    async def _mock_jira_create(project_id: str, payload: Dict[str, Any], config: Dict[str, Any] = None):
        return {"external_ref": "PAY-310", "url": "https://jira.example.com/browse/PAY-310"}

    monkeypatch.setattr(jira, "acreate_issue", _mock_jira_create)

    r_push = client.post(
        f"/qa/rca/incidents/{inc_id}/push-ticket",
        json={"project_id": proj, "tracker_id": "jira", "uat_execution_id": ex_p0_id},
        headers=qc_hdr,
    )
    assert r_push.status_code == 200, r_push.text
    assert r_push.json()["external_ref"] == "PAY-310"

    hook_payload = json.dumps(
        {
            "issue": {"key": "PAY-310", "fields": {"status": {"name": "Done"}}},
            "commit_sha": "deadbeef310",
        }
    ).encode("utf-8")
    ts_str = str(int(time.time()))
    nonce_str = "e2e-webhook-nonce-1"
    sig_str = compute_hmac_webhook_signature(hook_payload, ts_str, nonce_str, webhook_secret)
    r_wh = client.post(
        f"/v3/webhooks/tracker/jira?project_id={proj}",
        content=hook_payload,
        headers={
            "Authorization": qc_hdr["Authorization"],
            "Content-Type": "application/json",
            "X-PB-Signature": sig_str,
            "X-PB-Timestamp": ts_str,
            "X-PB-Nonce": nonce_str,
        },
    )
    assert r_wh.status_code == 200, r_wh.text
    c1_execs = client.get(f"/qa/uat/cycles/{c1_id}/executions", params={"project_id": proj}, headers=qc_hdr).json()["executions"]
    p0_after_wh = next(e for e in c1_execs if e["id"] == ex_p0_id)
    assert p0_after_wh["status"] == "retest_ready"

    # Clone Cycle 1 -> Cycle 2 (`v3.1.0`, `retest_failed_and_impacted`), verify carried passes, pass retest, signoff
    r_c2 = client.post(
        f"/qa/uat/cycles/{c1_id}/clone",
        json={
            "project_id": proj,
            "name": "UAT Cycle 2 Release v3.1.0",
            "mode": "retest_failed_and_impacted",
            "new_release_tag": "v3.1.0",
        },
        headers=qc_hdr,
    )
    assert r_c2.status_code == 200, r_c2.text
    c2_data = r_c2.json()
    c2_id = c2_data["id"]
    assert c2_data["carried_pass_count"] == 1
    assert c2_data["reset_for_retest_count"] == 1

    c2_p0 = next(e for e in c2_data["executions"] if e["priority"] == "P0")
    assert (
        client.patch(
            f"/qa/uat/executions/{c2_p0['id']}",
            json={"project_id": proj, "status": "pass", "fix_commit_sha": "deadbeef310", "actual_result": "Retest passed"},
            headers=qc_hdr,
        ).status_code
        == 200
    )
    # Add P2 & P3 coverage in Cycle 2 so P0..P3 telemetry is fully populated in readiness gate
    for prio in ("P2", "P3"):
        assert (
            client.post(
                f"/qa/uat/cycles/{c2_id}/executions",
                json={"project_id": proj, "title": f"{prio} Regression Check", "priority": prio, "status": "pass"},
                headers=qc_hdr,
            ).status_code
            == 200
        )

    assert (
        client.post(
            f"/qa/uat/cycles/{c2_id}/signoff",
            json={"project_id": proj, "decision": "signed_off", "notes": "All P0..P3 passing"},
            headers=qc_hdr,
        ).status_code
        == 200
    )

    # Client signs off Cycle 2 -> 200, then repeat -> 409 immutable
    r_csign1 = client.post(
        f"/portal/uat/cycles/{c2_id}/client-signoff",
        json={"project_id": proj, "decision": "approved", "notes": "Client accepted v3.1.0"},
        headers=cli_hdr,
    )
    assert r_csign1.status_code == 200, r_csign1.text
    assert r_csign1.json()["client_signoff_status"] == "approved"
    assert (
        client.post(
            f"/portal/uat/cycles/{c2_id}/client-signoff",
            json={"project_id": proj, "decision": "rejected", "notes": "Cannot alter immutable signoff"},
            headers=cli_hdr,
        ).status_code
        == 409
    )

    # ==================================================================
    # PHASE 4: M8 AI Self-Learning & Accountability (M8)
    # ==================================================================
    # Client submits client_visible feedback; BA submits internal correction (`pending_review` isolated)
    r_fb_cli = client.post(
        "/learning/feedback",
        json={
            "project_id": proj,
            "source_surface": "portal",
            "feedback_type": "wrong_fact",
            "query_text": "payment refund SLA window release notes payment_spec",
            "user_correction_text": "CLIENT_SLA_WINDOW: Digital refunds complete within 24h.",
        },
        headers=cli_hdr,
    )
    assert r_fb_cli.status_code == 200, r_fb_cli.text
    fb_cli_id = r_fb_cli.json()["id"]
    assert r_fb_cli.json()["status"] == "pending_review"

    r_fb_ba = client.post(
        "/learning/feedback",
        json={
            "project_id": proj,
            "source_surface": "copilot",
            "feedback_type": "domain_rule",
            "query_text": "internal settlement gateway key payment_spec",
            "user_correction_text": "INTERNAL_SETTLEMENT_KEY: Use vault alias pay_v2_key.",
            "visibility": "internal",
            "responsible_owner": "tl_e2e",
        },
        headers=ba_hdr,
    )
    assert r_fb_ba.status_code == 200, r_fb_ba.text
    fb_ba_id = r_fb_ba.json()["id"]

    # Pending rules MUST NOT surface before approval
    assert client.get("/learning/rules", params={"project_id": proj}, headers=pm_hdr).json()["count"] == 0
    rag_before = await run_rag_chat(
        "payment refund SLA window internal settlement gateway",
        memories=[],
        graph_nodes=[],
        project_id=proj,
        persona="developer",
    )
    assert rag_before["applied_learned_rules"] == []

    # PM approves LR-001 (client_visible) and LR-002 (internal) + tests dry_run conflict detection
    r_dry0 = client.post(
        f"/learning/feedback/{fb_cli_id}/review",
        json={"project_id": proj, "decision": "approve", "dry_run": True},
        headers=pm_hdr,
    )
    assert r_dry0.status_code == 200 and r_dry0.json()["dry_run"] is True

    r_app1 = client.post(
        f"/learning/feedback/{fb_cli_id}/review",
        json={"project_id": proj, "decision": "approve", "responsible_owner": "tl_e2e"},
        headers=pm_hdr,
    )
    assert r_app1.status_code == 200, r_app1.text
    lr1 = r_app1.json()["rule"]
    assert lr1["rule_code"] == "LR-001"
    assert lr1["visibility"] == "client_visible"

    r_app2 = client.post(
        f"/learning/feedback/{fb_ba_id}/review",
        json={"project_id": proj, "decision": "approve", "responsible_owner": "tl_e2e"},
        headers=pm_hdr,
    )
    assert r_app2.status_code == 200, r_app2.text
    lr2 = r_app2.json()["rule"]
    assert lr2["rule_code"] == "LR-002"
    assert lr2["visibility"] == "internal"

    # Dry-run conflict detection against LR-001
    r_fb_conf = client.post(
        "/learning/feedback",
        json={
            "project_id": proj,
            "source_surface": "copilot",
            "feedback_type": "wrong_fact",
            "query_text": "payment refund SLA window release notes payment_spec",
            "user_correction_text": "Digital refunds complete within 72h.",
            "visibility": "client_visible",
        },
        headers=ba_hdr,
    )
    assert r_fb_conf.status_code == 200
    r_dry_conf = client.post(
        f"/learning/feedback/{r_fb_conf.json()['id']}/review",
        json={"project_id": proj, "decision": "approve", "dry_run": True},
        headers=pm_hdr,
    )
    assert r_dry_conf.status_code == 200
    assert any(c["rule_code"] == "LR-001" for c in r_dry_conf.json()["conflicts"])

    # Verify RAG/Copilot cites [LR-001] for client and NEVER leaks LR-002
    rag_cli = await run_rag_chat(
        "payment refund SLA window internal settlement gateway",
        memories=[],
        graph_nodes=[],
        project_id=proj,
        persona="client",
        visibility_filter="client_visible",
    )
    assert "[LR-001]" in rag_cli["answer"]
    assert "LR-002" not in rag_cli["answer"]
    assert "INTERNAL_SETTLEMENT_KEY" not in rag_cli["answer"]

    r_gen_cli = client.post(
        "/pm/generate-doc",
        json={
            "project_id": proj,
            "prompt": "payment refund SLA window internal settlement gateway",
            "template_key": "status_report",
            "persona": "client",
            "visibility_filter": "client_visible",
        },
        headers=pm_hdr,
    )
    assert r_gen_cli.status_code == 200, r_gen_cli.text
    assert [r["rule_code"] for r in r_gen_cli.json()["applied_learned_rules"]] == ["LR-001"]
    assert "INTERNAL_SETTLEMENT_KEY" not in r_gen_cli.json()["document"]

    # Check Release Notes while LR-001 + LR-002 active -> client_summary omits LR-002
    r_rn_active = client.post(
        "/pm/release-notes/generate",
        json={"project_id": proj, "from_ref": "B1", "to_ref": "B2", "release_tag": "v3.1.0", "save_as_doc": False},
        headers=pm_hdr,
    )
    assert r_rn_active.status_code == 200, r_rn_active.text
    assert "CLIENT_SLA_WINDOW" in r_rn_active.json()["client_summary"]
    assert "INTERNAL_SETTLEMENT_KEY" not in r_rn_active.json()["client_summary"]
    assert "INTERNAL_SETTLEMENT_KEY" in r_rn_active.json()["technical_markdown"]

    # Verify GET /learning/attribution exact contributor/approver/owner tracing
    r_attr = client.get("/learning/attribution", params={"project_id": proj}, headers=pm_hdr)
    assert r_attr.status_code == 200
    by_code = {row["rule_code"]: row for row in r_attr.json()["attribution"]}
    assert by_code["LR-001"]["contributed_by_username"] == "client_e2e"
    assert by_code["LR-001"]["approved_by_username"] == "pm_e2e"
    assert by_code["LR-001"]["responsible_owner"] == "tl_e2e"
    assert by_code["LR-002"]["contributed_by_username"] == "ba_e2e"
    assert by_code["LR-002"]["approved_by_username"] == "pm_e2e"

    # 2 distinct users flagging LR-001 -> needs_revalidation + 3-step HSG purge
    assert (
        client.post(
            f"/learning/rules/{lr1['id']}/rate",
            json={"project_id": proj, "outcome": "flagged_wrong"},
            headers=ba_hdr,
        ).json()["auto_revalidated"]
        is False
    )
    # Duplicate vote from same user does not escalate
    r_dup_vote = client.post(
        f"/learning/rules/{lr1['id']}/rate",
        json={"project_id": proj, "outcome": "flagged_wrong"},
        headers=ba_hdr,
    )
    assert r_dup_vote.json()["distinct_flagging_users"] == 1
    assert r_dup_vote.json()["auto_revalidated"] is False

    # Second distinct user triggers needs_revalidation + 3-step HSG purge
    r_reval = client.post(
        f"/learning/rules/{lr1['id']}/rate",
        json={"project_id": proj, "outcome": "flagged_wrong"},
        headers=qc_hdr,
    )
    assert r_reval.status_code == 200, r_reval.text
    assert r_reval.json()["status"] == "needs_revalidation"
    assert r_reval.json()["hsg_purged"] is True
    with tenant_context(proj, "main", source_id=None):
        assert q.get_mem(lr1["hsg_memory_id"]) is None

    # Revoke LR-002 -> revoked + 3-step HSG purge
    r_rev = client.post(
        f"/learning/rules/{lr2['id']}/revoke",
        json={"project_id": proj, "reason": "Replaced by vault rotation policy"},
        headers=pm_hdr,
    )
    assert r_rev.status_code == 200, r_rev.text
    assert r_rev.json()["status"] == "revoked"
    assert r_rev.json()["hsg_purged"] is True
    with tenant_context(proj, "main", source_id=None):
        assert q.get_mem(lr2["hsg_memory_id"]) is None

    # ==================================================================
    # PHASE 5: PM Release Gate, Portal Pack & Audit Chain (M6, M7)
    # ==================================================================
    # Add an isolated non-governed draft doc so we prove release-pack.zip excludes drafts
    assert (
        client.post(
            "/sources/upload",
            data={"project_id": proj, "scope": "source", "doc_role": "general", "initial_status": "draft", "doc_key": "internal_scratch_draft"},
            files={"file": ("internal_scratch_draft.md", io.BytesIO(b"# Scratch\nDO_NOT_SHIP_DRAFT_SECRET\n"), "text/markdown")},
            headers=ba_hdr,
        ).status_code
        == 200
    )

    # Readiness check before waiver -> P0..P3, QC+Client signoff, trend_delta, verdict=NO_GO (open critical RCA)
    r_rr1 = client.get(
        "/pm/release-readiness",
        params={"project_id": proj, "release_tag": "v3.1.0", "previous_release_tag": "v3.1.0-rc1"},
        headers=pm_hdr,
    )
    assert r_rr1.status_code == 200, r_rr1.text
    rr1 = r_rr1.json()
    for p_key in ("P0", "P1", "P2", "P3"):
        assert p_key in rr1["by_priority"]
        assert rr1["by_priority"][p_key]["total"] >= 1
    assert rr1["qc_signoff"]["signed_off"] is True
    assert rr1["client_signoff"]["approved"] is True
    assert rr1["trend_delta"]["previous_release_tag"] == "v3.1.0-rc1"
    assert rr1["verdict"] == "NO_GO"
    assert rr1["critical_open_rca"] == 1

    # Dual-approved waiver transitions release-readiness -> GO_WITH_WAIVERS
    r_waive = client.post(
        "/pm/release-readiness/waive",
        json={
            "project_id": proj,
            "release_tag": "v3.1.0",
            "blocker_type": "critical_rca",
            "blocker_ref": inc_id,
            "severity": "critical",
            "reason": "Mitigated with hotfix flag in production",
            "second_approver_username": "tl_e2e",
        },
        headers=pm_hdr,
    )
    assert r_waive.status_code == 200, r_waive.text

    r_rr2 = client.get(
        "/pm/release-readiness",
        params={"project_id": proj, "release_tag": "v3.1.0", "previous_release_tag": "v3.1.0-rc1"},
        headers=pm_hdr,
    )
    assert r_rr2.status_code == 200, r_rr2.text
    assert r_rr2.json()["verdict"] == "GO_WITH_WAIVERS"

    # Generate final release notes -> client_summary clean of internal data & revoked rules
    r_rn_final = client.post(
        "/pm/release-notes/generate",
        json={"project_id": proj, "from_ref": "B1", "to_ref": "B2", "release_tag": "v3.1.0", "save_as_doc": False},
        headers=pm_hdr,
    )
    assert r_rn_final.status_code == 200, r_rn_final.text
    assert "INTERNAL_SETTLEMENT_KEY" not in r_rn_final.json()["client_summary"]
    assert "DO_NOT_SHIP_DRAFT_SECRET" not in r_rn_final.json()["client_summary"]

    # Client downloads release-pack.zip -> approved docs ONLY, zero drafts, clean security headers
    r_zip = client.get(
        "/portal/release-pack.zip",
        params={"project_id": proj, "release_tag": "v3.1.0"},
        headers=cli_hdr,
    )
    assert r_zip.status_code == 200, r_zip.text
    assert r_zip.headers.get("content-disposition", "").startswith("attachment;")
    assert r_zip.headers.get("x-content-type-options") == "nosniff"
    assert r_zip.headers.get("content-security-policy") == "sandbox"

    zf = zipfile.ZipFile(io.BytesIO(r_zip.content))
    zip_names = set(zf.namelist())
    assert "README_EXECUTIVE_SUMMARY.md" in zip_names
    assert "RELEASE_NOTES.md" in zip_names
    assert "UAT_SIGNOFF_SUMMARY.json" in zip_names
    approved_entries = {n for n in zip_names if n.startswith("approved_docs/")}
    assert "approved_docs/payment_spec_v2.md" in approved_entries
    assert "approved_docs/payment_api_v2.md" in approved_entries
    assert "approved_docs/checkout_guide_v1.md" in approved_entries
    assert not any("internal_scratch_draft" in n for n in zip_names)
    for name in zip_names:
        txt = zf.read(name).decode("utf-8", errors="replace")
        assert "DO_NOT_SHIP_DRAFT_SECRET" not in txt
        assert "INTERNAL_SETTLEMENT_KEY" not in txt

    # Hash-chained audit log integrity across the full project lifecycle
    r_audit = client.get("/dms/audit/verify", params={"project_id": proj}, headers=pm_hdr)
    assert r_audit.status_code == 200, r_audit.text
    audit_res = r_audit.json()
    assert audit_res["valid"] is True
    assert audit_res["chain_valid"] is True
    assert audit_res["broken_at_id"] is None
    assert audit_res["total_entries"] >= 10
