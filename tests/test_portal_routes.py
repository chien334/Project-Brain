"""Verification suite for TASK-V31-21: M7 Client Portal API & Q1 Conditional Bootstrap Auto-Seed."""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import (
    doc_governance as gov,
    doc_versioning as dv,
    learning_engine as le,
    qc_uat,
)
from projectbrain.graphify_engine.hub_bootstrap import bootstrap_project_hub
from projectbrain.graphify_engine.v31_contracts import (
    AuditHook,
    register_audit_hook,
    register_learned_rules_provider,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.memory.hsg import invalidate_query_cache, invalidate_source_query_cache
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes


class _CaptureAuditHook(AuditHook):
    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    def record_audit(self, **kwargs: Any) -> str:
        self.records.append(dict(kwargs))
        return f"aud_cap_{len(self.records)}"


@pytest.fixture(autouse=True)
def isolated_portal_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_multi_db = getattr(env, "multi_db_enabled", True)
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_GRAPH_DB_PATH",
        "OM_GRAPH_DB_PATH",
        "OM_EMBED_PROVIDER",
        "PB_MULTI_DB_ENABLED",
        "OM_MULTI_DB_ENABLED",
        "PB_REQUIRE_REST_AUTH",
        "PB_REQUIRE_DOC_APPROVAL",
        "PB_READ_ONLY",
        "OM_READ_ONLY",
        "PB_CLIENT_WRITE_RATE_LIMIT",
        "PB_CLIENT_WRITE_WINDOW_SECONDS",
    )
    orig_os_env = {k: os.environ.get(k) for k in env_keys}

    monkeypatch.chdir(tmp_path)
    master_db_path = tmp_path / "master_portal.db"
    monkeypatch.setenv("PB_DB_PATH", str(master_db_path))
    monkeypatch.setenv("OM_DB_PATH", str(master_db_path))
    monkeypatch.delenv("PB_GRAPH_DB_PATH", raising=False)
    monkeypatch.delenv("OM_GRAPH_DB_PATH", raising=False)
    monkeypatch.setenv("OM_EMBED_PROVIDER", "synthetic")
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.delenv("PB_REQUIRE_DOC_APPROVAL", raising=False)
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("OM_READ_ONLY", "false")
    monkeypatch.delenv("PB_CLIENT_WRITE_RATE_LIMIT", raising=False)

    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_db_path}")
    monkeypatch.setattr(env, "db_path", str(master_db_path))
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "root_branch", "main")
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", False)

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
    invalidate_query_cache()
    invalidate_source_query_cache()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    register_uat_status_provider(qc_uat.uat_status_provider)
    register_learned_rules_provider(le.learned_rules_provider)

    try:
        yield tmp_path
    finally:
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
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.root_branch = orig_root_branch
        env.multi_db_enabled = orig_multi_db
        env.require_rest_auth = orig_require_rest
        for key, prev_val in orig_os_env.items():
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
    allowed_projects: str = "*",
    primary_persona: str | None = None,
) -> None:
    payload: Dict[str, Any] = {
        "username": username,
        "token": token,
        "role": role,
        "allowed_projects": allowed_projects,
        "allowed_tools": "*",
    }
    if primary_persona:
        payload["primary_persona"] = primary_persona
    res = client.post(
        "/auth/accounts",
        json=payload,
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert res.status_code == 200, res.text


async def _seed_portal_fixture(project_id: str) -> Dict[str, Any]:
    """Create project, docs in every lifecycle state, UAT/regression cycles, comments & learned rules."""
    tenant_manager.ensure_project_database(project_id, name=project_id, root_branch="main")
    tenant_manager.ensure_branch_schema(
        project_id, "main", base_branch="main", has_graph=True, has_doc=True
    )

    # 1. Approved + active doc (MUST be visible)
    d_approved = await dv.ingest_document_versioned(
        filename="SRS_Core.md",
        markdown_content="# Core SRS\n\nApproved specification content for client portal.\n",
        project_id=project_id,
        branch="main",
        doc_key="srs_core",
        doc_role="srs",
        scope="project_shared",
        initial_status="draft",
        created_by_username="ba_alice",
    )
    gov.transition_document_version(
        project_id,
        "srs_core",
        d_approved["doc_version"],
        "submit_review",
        source_id="__shared__",
        actor_username="ba_alice",
    )
    gov.transition_document_version(
        project_id,
        "srs_core",
        d_approved["doc_version"],
        "approve",
        source_id="__shared__",
        actor_username="tl_bob",
    )
    gov.transition_document_version(
        project_id,
        "srs_core",
        d_approved["doc_version"],
        "publish",
        source_id="__shared__",
        actor_username="tl_bob",
    )

    # 2. Auto-approved + active release_notes doc (MUST be visible)
    d_auto = await dv.ingest_document_versioned(
        filename="Release_Notes_v1.md",
        markdown_content="# Release v1.0 Notes\n\nClient-ready summary of v1.0 features.\n",
        project_id=project_id,
        branch="main",
        doc_key="rel_notes_v1",
        doc_role="release_notes",
        scope="source",
        initial_status="active",
        created_by_username="pm_carol",
    )

    # 3. Draft doc (MUST NOT leak)
    await dv.ingest_document_versioned(
        filename="Secret_Draft.md",
        markdown_content="# SECRET DRAFT\n\nInternal unfinished draft /Users/secret/path.\n",
        project_id=project_id,
        branch="main",
        doc_key="secret_draft",
        doc_role="spec",
        scope="source",
        initial_status="draft",
        created_by_username="ba_alice",
    )

    # 4. In-review doc (MUST NOT leak)
    d_rev = await dv.ingest_document_versioned(
        filename="Pending_Review.md",
        markdown_content="# PENDING REVIEW\n\nUnapproved review doc.\n",
        project_id=project_id,
        branch="main",
        doc_key="pending_review_doc",
        doc_role="spec",
        scope="source",
        initial_status="draft",
        created_by_username="ba_alice",
    )
    gov.transition_document_version(
        project_id,
        "pending_review_doc",
        d_rev["doc_version"],
        "submit_review",
        actor_username="ba_alice",
    )

    # 5. Rejected doc (MUST NOT leak)
    d_rej = await dv.ingest_document_versioned(
        filename="Rejected_Spec.md",
        markdown_content="# REJECTED SPEC\n\nRejected internal spec.\n",
        project_id=project_id,
        branch="main",
        doc_key="rejected_spec",
        doc_role="spec",
        scope="source",
        initial_status="draft",
        created_by_username="ba_alice",
    )
    gov.transition_document_version(
        project_id,
        "rejected_spec",
        d_rej["doc_version"],
        "submit_review",
        actor_username="ba_alice",
    )
    gov.transition_document_version(
        project_id,
        "rejected_spec",
        d_rej["doc_version"],
        "reject",
        actor_username="tl_bob",
        comment="Rejected secret internals",
    )

    # 6. Approved-but-unpublished doc (status='approved', MUST NOT leak)
    d_unpub = await dv.ingest_document_versioned(
        filename="Approved_Unpublished.md",
        markdown_content="# UNPUBLISHED\n\nApproved but not yet published.\n",
        project_id=project_id,
        branch="main",
        doc_key="approved_unpub",
        doc_role="spec",
        scope="source",
        initial_status="draft",
        created_by_username="ba_alice",
    )
    gov.transition_document_version(
        project_id,
        "approved_unpub",
        d_unpub["doc_version"],
        "submit_review",
        actor_username="ba_alice",
    )
    gov.transition_document_version(
        project_id,
        "approved_unpub",
        d_unpub["doc_version"],
        "approve",
        actor_username="tl_bob",
    )

    # 7. Archived doc (MUST NOT leak)
    d_arch = await dv.ingest_document_versioned(
        filename="Archived_Spec.md",
        markdown_content="# ARCHIVED SPEC\n\nOld archived content.\n",
        project_id=project_id,
        branch="main",
        doc_key="archived_spec",
        doc_role="spec",
        scope="source",
        initial_status="active",
        created_by_username="ba_alice",
    )
    gov.transition_document_version(
        project_id,
        "archived_spec",
        d_arch["doc_version"],
        "archive",
        actor_username="pm_carol",
    )

    # 8. Internal comment (MUST NOT leak in release health / summary)
    gov.create_comment(
        project_id,
        "srs_core",
        d_approved["doc_version"],
        "INTERNAL_ONLY_COMMENT_DO_NOT_LEAK Traceback (most recent call last): /Users/dev/secret.py",
        source_id="__shared__",
        visibility="internal",
        author_username="tl_bob",
        is_client=False,
    )

    # 9. Learned rules: 1 client_visible + 1 internal
    fb_client = le.submit_feedback(
        project_id,
        source_surface="portal",
        feedback_type="domain_rule",
        user_correction_text="Portal SLA guarantee is 99.9% uptime.",
        submitted_by_username="pm_carol",
        visibility="client_visible",
    )
    await le.review_feedback(
        project_id,
        fb_client["id"],
        decision="approve",
        reviewer_username="tl_bob",
        trigger_pattern="release notes SLA v1.0",
        verified_correction="CLIENT_VISIBLE_RULE: 99.9% uptime SLA verified.",
        visibility="client_visible",
    )
    fb_internal = le.submit_feedback(
        project_id,
        source_surface="pm_search",
        feedback_type="domain_rule",
        user_correction_text="Internal DB pool secret limit.",
        submitted_by_username="pm_carol",
        visibility="internal",
    )
    await le.review_feedback(
        project_id,
        fb_internal["id"],
        decision="approve",
        reviewer_username="tl_bob",
        trigger_pattern="release notes SLA v1.0",
        verified_correction="INTERNAL_SECRET_RULE: DB pool max_conn=42.",
        visibility="internal",
    )

    # 10. UAT, Release Gate, Regression, and Smoke cycles
    uat_ready = qc_uat.create_uat_cycle(
        project_id,
        "Customer UAT v1.0",
        release_tag="v1.0.0",
        cycle_type="uat",
        status="in_progress",
        actor_username="qc_eve",
    )
    qc_uat.add_uat_execution(
        project_id,
        uat_ready["id"],
        "Verify SSO Login",
        priority="P0",
        status="pass",
        executed_by="qc_eve",
    )
    qc_uat.signoff_uat_cycle(
        project_id,
        uat_ready["id"],
        actor_username="qc_eve",
        decision="signoff_ready",
        notes="Traceback (most recent call last): internal qc note /Users/qc/log.txt",
    )

    uat_planned = qc_uat.create_uat_cycle(
        project_id,
        "Planned UAT Cycle",
        release_tag="v1.0.0",
        cycle_type="uat",
        status="planned",
        actor_username="qc_eve",
    )
    rel_gate_ready = qc_uat.create_uat_cycle(
        project_id,
        "Release Gate v1.0",
        release_tag="v1.0.0",
        cycle_type="release_gate",
        status="signoff_ready",
        actor_username="qc_eve",
    )
    reg_cycle = qc_uat.create_uat_cycle(
        project_id,
        "Internal Regression",
        release_tag="v1.0.0",
        cycle_type="regression",
        status="signoff_ready",
        actor_username="qc_eve",
    )
    smoke_cycle = qc_uat.create_uat_cycle(
        project_id,
        "Internal Smoke",
        release_tag="v1.0.0",
        cycle_type="smoke",
        status="signoff_ready",
        actor_username="qc_eve",
    )

    return {
        "uat_ready_id": uat_ready["id"],
        "uat_planned_id": uat_planned["id"],
        "rel_gate_id": rel_gate_ready["id"],
        "regression_id": reg_cycle["id"],
        "smoke_id": smoke_cycle["id"],
        "approved_version": d_approved["doc_version"],
    }


@pytest.mark.asyncio
async def test_portal_summary_approved_only_no_internal_leak():
    app = create_app()
    client = TestClient(app)

    _seed_account(
        client, "client_acme", "pb_tok_client_acme", "reader", allowed_projects="acme/portal"
    )
    _seed_account(
        client, "pm_user", "pb_tok_pm_user", "collaborator", primary_persona="pm"
    )
    info = await _seed_portal_fixture("acme/portal")

    # Client (portal:only) access -> 200
    r_cli = client.get(
        "/portal/summary",
        params={"project_id": "acme/portal", "release_tag": "v1.0.0"},
        headers={"Authorization": "Bearer pb_tok_client_acme"},
    )
    assert r_cli.status_code == 200, r_cli.text
    body = r_cli.json()

    # 1. Strictly active + approved/auto_approved documents ONLY
    doc_keys = {d["doc_key"] for d in body["approved_documents"]}
    assert doc_keys == {"srs_core", "rel_notes_v1"}
    for d in body["approved_documents"]:
        assert d["status"] == "active"
        assert d["approval_status"] in ("approved", "auto_approved")

    # 2. Release health: high-level verdict/score/UAT summary, zero internal leaks
    rh = body["release_health"]
    assert rh["verdict"] in ("GO", "GO_WITH_WAIVERS", "CONDITIONAL_GO", "NO_GO")
    assert isinstance(rh["score"], (int, float))
    assert rh["uat_summary"]["total_executions"] >= 1

    # 3. UAT cycles: ONLY cycle_type IN ('uat', 'release_gate')
    returned_cycle_ids = {c["id"] for c in body["uat_cycles"]}
    assert info["uat_ready_id"] in returned_cycle_ids
    assert info["rel_gate_id"] in returned_cycle_ids
    assert info["regression_id"] not in returned_cycle_ids
    assert info["smoke_id"] not in returned_cycle_ids
    for c in body["uat_cycles"]:
        assert c["cycle_type"] in ("uat", "release_gate")

    # 4. Client visible rules count == 1 (excludes internal rule)
    assert body["client_visible_rules_count"] == 1

    # 5. Zero leakage of draft/rejected/archived/internal secrets/stacktraces/paths
    serialized = json.dumps(body)
    for forbidden in (
        "secret_draft",
        "SECRET DRAFT",
        "pending_review_doc",
        "rejected_spec",
        "approved_unpub",
        "archived_spec",
        "INTERNAL_ONLY_COMMENT_DO_NOT_LEAK",
        "INTERNAL_SECRET_RULE",
        "Traceback (most recent call last)",
        "/Users/secret/path",
        "/Users/qc/log.txt",
    ):
        assert forbidden not in serialized, f"Leaked forbidden string: {forbidden}"

    # Internal PM role also allowed -> 200
    r_pm = client.get(
        "/portal/summary",
        params={"project_id": "acme/portal", "release_tag": "v1.0.0"},
        headers={"Authorization": "Bearer pb_tok_pm_user"},
    )
    assert r_pm.status_code == 200, r_pm.text

    # Cross-project IDOR -> 403
    r_idor = client.get(
        "/portal/summary",
        params={"project_id": "other/project"},
        headers={"Authorization": "Bearer pb_tok_client_acme"},
    )
    assert r_idor.status_code == 403


@pytest.mark.asyncio
async def test_portal_client_signoff_preconditions_immutability_and_idor():
    app = create_app()
    client = TestClient(app)

    _seed_account(
        client, "client_acme", "pb_tok_client_acme", "reader", allowed_projects="acme/signoff"
    )
    _seed_account(
        client, "pm_user", "pb_tok_pm_user", "collaborator", primary_persona="pm"
    )
    _seed_account(
        client, "dev_user", "pb_tok_dev_user", "collaborator", primary_persona="developer"
    )
    _seed_account(
        client, "admin_rot", "pb_tok_admin_rot", "admin"
    )

    info = await _seed_portal_fixture("acme/signoff")
    await _seed_portal_fixture("other/proj")

    cli_hdrs = {"Authorization": "Bearer pb_tok_client_acme"}

    # 1. Precondition: regression/smoke cycle -> 409
    for bad_cyc_id in (info["regression_id"], info["smoke_id"], info["uat_planned_id"]):
        r_bad = client.post(
            f"/portal/uat/cycles/{bad_cyc_id}/client-signoff",
            json={"project_id": "acme/signoff", "decision": "approved", "notes": "ok"},
            headers=cli_hdrs,
        )
        assert r_bad.status_code == 409, r_bad.text

    # 2. Notes > 2000 chars -> 400
    r_long = client.post(
        f"/portal/uat/cycles/{info['uat_ready_id']}/client-signoff",
        json={"project_id": "acme/signoff", "decision": "approved", "notes": "x" * 2001},
        headers=cli_hdrs,
    )
    assert r_long.status_code == 400

    # 3. Default seed token -> 403
    r_seed = client.post(
        f"/portal/uat/cycles/{info['uat_ready_id']}/client-signoff",
        json={"project_id": "acme/signoff", "decision": "approved", "notes": "seed"},
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert r_seed.status_code == 403

    # 4. Non-client/non-pm/non-admin (developer) -> 403
    r_dev = client.post(
        f"/portal/uat/cycles/{info['uat_ready_id']}/client-signoff",
        json={"project_id": "acme/signoff", "decision": "approved", "notes": "dev"},
        headers={"Authorization": "Bearer pb_tok_dev_user"},
    )
    assert r_dev.status_code == 403

    # 5. Cross-project IDOR: wrong allowed_projects -> 403; mismatched cycle in other project -> 404
    r_idor_proj = client.post(
        f"/portal/uat/cycles/{info['uat_ready_id']}/client-signoff",
        json={"project_id": "other/proj", "decision": "approved", "notes": "idor"},
        headers=cli_hdrs,
    )
    assert r_idor_proj.status_code == 403

    other_cycle = qc_uat.create_uat_cycle(
        "other/proj", "Other UAT", cycle_type="uat", status="signoff_ready"
    )
    r_idor_cyc = client.post(
        f"/portal/uat/cycles/{other_cycle['id']}/client-signoff",
        json={"project_id": "acme/signoff", "decision": "approved", "notes": "idor"},
        headers=cli_hdrs,
    )
    assert r_idor_cyc.status_code == 404

    # 6. Client sign-off succeeds -> 200
    r_ok = client.post(
        f"/portal/uat/cycles/{info['uat_ready_id']}/client-signoff",
        json={
            "project_id": "acme/signoff",
            "decision": "approved",
            "notes": "Accepted for production release.",
        },
        headers=cli_hdrs,
    )
    assert r_ok.status_code == 200, r_ok.text
    ok_body = r_ok.json()
    assert ok_body["client_signoff_status"] == "approved"
    assert ok_body["client_signoff_by"] == "client_acme"
    assert ok_body["client_signoff_notes"] == "Accepted for production release."

    # 7. Immutable re-sign -> 409 Conflict
    r_resign = client.post(
        f"/portal/uat/cycles/{info['uat_ready_id']}/client-signoff",
        json={
            "project_id": "acme/signoff",
            "decision": "rejected",
            "notes": "Changed my mind",
        },
        headers=cli_hdrs,
    )
    assert r_resign.status_code == 409

    # 8. PM and rotated admin can also record client-signoff on release_gate cycle -> 200
    r_pm_ok = client.post(
        f"/portal/uat/cycles/{info['rel_gate_id']}/client-signoff",
        json={
            "project_id": "acme/signoff",
            "decision": "conditional",
            "notes": "Conditional approval recorded by PM on client call.",
        },
        headers={"Authorization": "Bearer pb_tok_pm_user"},
    )
    assert r_pm_ok.status_code == 200, r_pm_ok.text
    assert r_pm_ok.json()["client_signoff_status"] == "conditional"


@pytest.mark.asyncio
async def test_portal_release_pack_zip_approved_only_headers_and_audit():
    app = create_app()
    client = TestClient(app)
    cap_audit = _CaptureAuditHook()
    register_audit_hook(cap_audit)

    _seed_account(
        client, "client_zip", "pb_tok_client_zip", "reader", allowed_projects="acme/zipproj"
    )
    await _seed_portal_fixture("acme/zipproj")

    res = client.get(
        "/portal/release-pack.zip",
        params={"project_id": "acme/zipproj", "release_tag": "v1.0.0"},
        headers={"Authorization": "Bearer pb_tok_client_zip"},
    )
    assert res.status_code == 200, res.text
    assert "application/zip" in (res.headers.get("content-type") or "").lower()
    assert (
        res.headers.get("content-disposition")
        == 'attachment; filename="release_pack_acme_zipproj.zip"'
    )
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert res.headers.get("content-security-policy") == "sandbox"

    zf = zipfile.ZipFile(io.BytesIO(res.content))
    names = set(zf.namelist())
    assert "README_EXECUTIVE_SUMMARY.md" in names
    assert "RELEASE_NOTES.md" in names
    assert "UAT_SIGNOFF_SUMMARY.json" in names

    approved_entries = {n for n in names if n.startswith("approved_docs/")}
    assert approved_entries == {
        "approved_docs/srs_core_v1.md",
        "approved_docs/rel_notes_v1_v1.md",
    }

    readme_txt = zf.read("README_EXECUTIVE_SUMMARY.md").decode("utf-8")
    rel_notes_txt = zf.read("RELEASE_NOTES.md").decode("utf-8")
    uat_json = json.loads(zf.read("UAT_SIGNOFF_SUMMARY.json").decode("utf-8"))

    assert "Release Verdict" in readme_txt
    assert "CLIENT_VISIBLE_RULE" in rel_notes_txt
    assert "INTERNAL_SECRET_RULE" not in rel_notes_txt
    assert "INTERNAL_ONLY_COMMENT_DO_NOT_LEAK" not in readme_txt
    assert "SECRET DRAFT" not in readme_txt
    assert "uat_summary" in uat_json
    assert all(c["cycle_type"] in ("uat", "release_gate") for c in uat_json["uat_cycles"])
    assert "Traceback (most recent call last)" not in json.dumps(uat_json)

    # Audit hook recorded download
    assert any(
        rec.get("action") == "download_release_pack"
        and rec.get("entity_type") == "export"
        and rec.get("project_id") == "acme/zipproj"
        for rec in cap_audit.records
    )

    # Cross-project IDOR -> 403
    r_idor = client.get(
        "/portal/release-pack.zip",
        params={"project_id": "other/proj"},
        headers={"Authorization": "Bearer pb_tok_client_zip"},
    )
    assert r_idor.status_code == 403


@pytest.mark.asyncio
async def test_q1_conditional_bootstrap_autoseed_and_legacy_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = create_app()
    client = TestClient(app)

    ws = tmp_path / "ws_q1"
    (ws / "backend").mkdir(parents=True)
    (ws / "backend" / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
    (ws / "ARCHITECTURE.md").write_text("# Arch\nShared spec.\n", encoding="utf-8")

    # 1. Unauthenticated + env flags false -> NO policy row seeded, shared doc immediately active!
    r_unauth = client.post(
        "/master/projects",
        json={"project_id": "acme/unauth-proj", "name": "Unauth"},
    )
    assert r_unauth.status_code == 200, r_unauth.text
    assert gov.get_governance_policy("acme/unauth-proj")["exists"] is False

    boot_unauth = await bootstrap_project_hub(
        project_id="acme/unauth-boot",
        workspace_root=str(ws),
        auto_discover=True,
        sync_graphs=False,
        auto_link=False,
    )
    assert boot_unauth["status"] == "ok"
    assert gov.get_governance_policy("acme/unauth-boot")["exists"] is False
    unauth_docs = dv.list_documents(
        "acme/unauth-boot", branch="main", status="active", source_id="__shared__"
    )
    assert len(unauth_docs) >= 1
    assert unauth_docs[0]["approval_status"] == "auto_approved"

    # 2. Authenticated POST /master/projects -> auto-seeds require_doc_approval=1
    _seed_account(client, "pm_seed", "pb_tok_pm_seed", "collaborator", primary_persona="pm")
    r_auth = client.post(
        "/master/projects",
        json={"project_id": "acme/auth-proj", "name": "Auth"},
        headers={"Authorization": "Bearer pb_tok_pm_seed"},
    )
    assert r_auth.status_code == 200, r_auth.text
    pol_auth = gov.get_governance_policy("acme/auth-proj")
    assert pol_auth["exists"] is True
    assert pol_auth["require_doc_approval"] is True

    # 3. PB_REQUIRE_DOC_APPROVAL=true on bootstrap_project_hub -> auto-seeds + shared doc starts as draft!
    monkeypatch.setenv("PB_REQUIRE_DOC_APPROVAL", "true")
    boot_gov = await bootstrap_project_hub(
        project_id="acme/gov-boot",
        workspace_root=str(ws),
        auto_discover=True,
        sync_graphs=False,
        auto_link=False,
    )
    assert boot_gov["status"] == "ok"
    pol_boot = gov.get_governance_policy("acme/gov-boot")
    assert pol_boot["exists"] is True
    assert pol_boot["require_doc_approval"] is True
    draft_docs = dv.list_documents(
        "acme/gov-boot", branch="main", status="draft", source_id="__shared__"
    )
    assert len(draft_docs) >= 1
    assert draft_docs[0]["approval_status"] == "draft"
