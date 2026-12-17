"""Verification suite for TASK-V31-20: M6 PM Release Intelligence Engine."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import ba_rtm, doc_governance as gov, learning_engine as le, qc_uat
from projectbrain.graphify_engine.doc_governance import (
    add_baseline_item,
    create_baseline,
    freeze_baseline,
    upsert_governance_policy,
    verify_audit_chain,
)
from projectbrain.graphify_engine.pm_release import (
    GovernancePermissionError,
    NotFoundError,
    ValidationError,
    compute_release_readiness,
    create_release_waiver,
    generate_release_notes,
    get_risk_and_drift_radar,
    list_release_waivers,
    revoke_release_waiver,
)
from projectbrain.graphify_engine.v31_contracts import (
    LearnedRulesProvider,
    register_audit_hook,
    register_learned_rules_provider,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.memory.hsg import invalidate_source_query_cache


@pytest.fixture(autouse=True)
def _restore_global_state():
    yield
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    invalidate_source_query_cache()
    reset_v31_contracts()


def _reset_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, multi_db: bool = True
) -> None:
    master_path = tmp_path / "master.sqlite"
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    monkeypatch.setenv("PB_DB_PATH", str(master_path))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true" if multi_db else "false")
    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_path}")
    monkeypatch.setattr(env, "multi_db_enabled", multi_db)
    monkeypatch.setattr(env, "min_score", 0.05)
    db.connect()
    invalidate_source_query_cache()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    register_uat_status_provider(qc_uat.uat_status_provider)
    register_learned_rules_provider(le.learned_rules_provider)


def _insert_doc_version(
    project_id: str,
    doc_key: str,
    version: str,
    *,
    branch: str = "main",
    source_id: str = "__default__",
    scope: str = "source",
    doc_role: str = "spec",
    status: str = "active",
    approval_status: str = "approved",
    owner: str = "ba_alice",
    created_by_username: str = "ba_alice",
    file_sha256: Optional[str] = None,
    language: str = "en",
    translation_source_ref: Optional[str] = None,
    created_at: Optional[int] = None,
) -> str:
    ctx_src = None if source_id == "__default__" else source_id
    now_ms = created_at if created_at is not None else int(time.time() * 1000)
    doc_id = f"dv_{uuid.uuid4().hex}"
    with tenant_context(project_id, branch, source_id=ctx_src):
        ensure_doc_versioning_tables()
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                total_units, status, created_at, source_id, scope, doc_role,
                title, author, created_by_username, owner, approval_status,
                language, translation_source_ref, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                doc_id,
                project_id,
                branch,
                doc_key,
                version,
                f"{doc_key}.md",
                file_sha256 or f"sha_{doc_key}_{version}",
                1,
                status,
                now_ms,
                source_id,
                scope,
                doc_role,
                f"{doc_key.upper()} {version}",
                created_by_username,
                created_by_username,
                owner,
                approval_status,
                language,
                translation_source_ref,
                now_ms,
            ),
        )
        db.commit()
    return doc_id


def _insert_rca_incident(
    project_id: str,
    incident_id: str,
    *,
    severity: str = "critical",
    status: str = "open",
    fault_domain: str = "auth_gateway",
    normalized_signature: str = "NullPointerException in token_verify",
    self_heal_hint: str = "Validate JWT expiry claim before parsing",
    owner: str = "dev_nam",
) -> None:
    now_ms = int(time.time() * 1000)
    with tenant_context(project_id, "main"):
        tenant_manager._ensure_v2_project_root_tables_on_conn(db.conn, db.is_postgres)
        db.execute(
            """
            INSERT INTO v3_rca_incidents (
                incident_id, project_id, signature_hash, fault_domain,
                normalized_signature, ticket_refs_json, occurrence_count,
                self_heal_hint, metadata_json, first_seen_at, last_seen_at,
                severity, status, resolved_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                incident_id,
                project_id,
                f"sig_{incident_id}",
                fault_domain,
                normalized_signature,
                json.dumps([f"JIRA-{incident_id}"]),
                3,
                self_heal_hint,
                json.dumps({"owner": owner}),
                now_ms,
                now_ms,
                severity,
                status,
                now_ms if status in ("resolved", "closed") else None,
            ),
        )
        db.commit()


# ---------------------------------------------------------------------------
# AC-PM-01: Release Readiness Gate, P0..P3 Segmentation, Trend Delta & Waivers
# ---------------------------------------------------------------------------


def test_release_readiness_go_segmented_signoffs_and_trend_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_env(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_pm_alpha"

    # Prior release v1.0.0: 50% UAT pass (1 P0 fail + 1 P1 pass) -> NO_GO
    c_prev = qc_uat.create_uat_cycle(
        proj,
        "UAT v1.0.0",
        release_tag="v1.0.0",
        cycle_type="uat",
        actor_username="qc_lead",
    )
    qc_uat.add_uat_execution(
        proj, c_prev["id"], "P0 Login Flow", priority="P0", status="fail", executed_by="qc_1"
    )
    qc_uat.add_uat_execution(
        proj, c_prev["id"], "P1 Profile", priority="P1", status="pass", executed_by="qc_1"
    )

    # Current release v1.1.0: 100% UAT across P0..P3 + both QC & Client sign-off
    c_cur = qc_uat.create_uat_cycle(
        proj,
        "UAT v1.1.0",
        release_tag="v1.1.0",
        cycle_type="release_gate",
        actor_username="qc_lead",
    )
    qc_uat.add_uat_execution(
        proj, c_cur["id"], "P0 Login Flow", priority="P0", status="pass", executed_by="qc_1"
    )
    qc_uat.add_uat_execution(
        proj, c_cur["id"], "P1 Profile", priority="P1", status="pass", executed_by="qc_1"
    )
    qc_uat.add_uat_execution(
        proj, c_cur["id"], "P2 Export CSV", priority="P2", status="pass", executed_by="qc_1"
    )
    qc_uat.add_uat_execution(
        proj, c_cur["id"], "P3 UI Polish", priority="P3", status="pass", executed_by="qc_1"
    )
    qc_uat.signoff_uat_cycle(
        proj, c_cur["id"], actor_username="qc_lead", decision="signed_off", notes="All green"
    )
    qc_uat.client_signoff_uat_cycle(
        proj, c_cur["id"], actor_username="client_exec", decision="approved"
    )

    # Approved governed doc
    _insert_doc_version(
        proj, "srs-auth", "v1", doc_role="srs", status="active", approval_status="approved"
    )

    # Covered requirement
    req = ba_rtm.create_requirement(
        proj, "REQ-001", "Auth Login", priority="P0", status="verified", owner="dev_alice"
    )
    ba_rtm.link_requirement(
        proj, req["id"], target_type="code_symbol", target_ref="auth.login"
    )
    ba_rtm.link_requirement(
        proj, req["id"], target_type="test_intent", target_ref="test_login_ok"
    )

    res = compute_release_readiness(
        proj,
        release_tag="v1.1.0",
        branch="main",
        previous_release_tag="v1.0.0",
    )
    assert res["score"] == 100.0
    assert res["verdict"] == "GO"
    assert res["verdict_label"] == "GO"
    assert res["blocked_pct"] == 0.0
    assert res["by_priority"]["P0"]["pass_rate"] == 100.0
    assert res["by_priority"]["P1"]["pass_rate"] == 100.0
    assert res["by_priority"]["P2"]["pass_rate"] == 100.0
    assert res["by_priority"]["P3"]["pass_rate"] == 100.0
    assert res["qc_signoff"]["signed_off"] is True
    assert res["qc_signoff"]["signoff_by"] == "qc_lead"
    assert res["client_signoff"]["approved"] is True
    assert res["client_signoff"]["client_signoff_by"] == "client_exec"

    delta = res["trend_delta"]
    assert delta is not None
    assert delta["previous_release_tag"] == "v1.0.0"
    assert delta["previous_verdict"] == "NO_GO"
    assert delta["score_delta"] > 0
    assert delta["uat_pass_rate_delta"] == 50.0
    assert delta["blocker_count_delta"] == -1


def test_release_waivers_dual_signoff_expiry_and_verdict_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_env(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_pm_waiver"
    tag = "v2.0.0"

    # Setup: 4 pass + 1 P0 fail (80% UAT) + 1 critical open RCA + 1 unapproved governed doc
    c1 = qc_uat.create_uat_cycle(
        proj, "UAT Gate", release_tag=tag, cycle_type="uat", actor_username="qc_lead"
    )
    for idx in range(4):
        qc_uat.add_uat_execution(
            proj, c1["id"], f"Pass Case {idx}", priority="P1", status="pass"
        )
    p0_fail = qc_uat.add_uat_execution(
        proj, c1["id"], "P0 Payment Timeout", priority="P0", status="fail", executed_by="qc_lead"
    )
    _insert_rca_incident(proj, "rca_crit_1", severity="critical", status="open")
    _insert_doc_version(
        proj, "adr-009", "v1", doc_role="adr", status="draft", approval_status="in_review"
    )

    r0 = compute_release_readiness(proj, release_tag=tag)
    assert r0["verdict"] == "NO_GO"
    assert r0["p0_uat_failures"] == 1
    assert r0["critical_open_rca"] == 1
    assert r0["unapproved_governed_docs"] == 1
    assert len(r0["uncovered_blockers"]) == 3

    # 1. Default seed token MUST be blocked (403 PermissionError)
    with pytest.raises(PermissionError) as exc_seed:
        create_release_waiver(
            proj,
            tag,
            "unapproved_doc",
            "adr-009",
            "high",
            "Pending architecture sign-off",
            requested_by="pm_huy",
            has_default_token=True,
        )
    assert isinstance(exc_seed.value, GovernancePermissionError)

    # 2. Critical / p0_uat waivers MUST enforce dual sign-off
    with pytest.raises(PermissionError):
        create_release_waiver(
            proj,
            tag,
            "p0_uat",
            p0_fail["id"],
            "high",
            "Known flaky sandbox gateway",
            requested_by="pm_huy",
            approver_role="pm",
        )

    # Self dual sign-off MUST fail
    with pytest.raises(PermissionError):
        create_release_waiver(
            proj,
            tag,
            "critical_rca",
            "rca_crit_1",
            "critical",
            "Mitigated via feature flag",
            requested_by="pm_huy",
            approver_role="pm",
            second_approver_username="pm_huy",
            second_approver_role="admin",
        )

    # Non-admin/pm second approver role MUST fail
    with pytest.raises(PermissionError):
        create_release_waiver(
            proj,
            tag,
            "critical_rca",
            "rca_crit_1",
            "critical",
            "Mitigated via feature flag",
            requested_by="pm_huy",
            approver_role="pm",
            second_approver_username="dev_bob",
            second_approver_role="developer",
        )

    # 3. Create valid waivers for all 3 blockers
    future_ms = int(time.time() * 1000) + 3_600_000
    w_p0 = create_release_waiver(
        proj,
        tag,
        "p0_uat",
        p0_fail["id"],
        "critical",
        "Workaround verified in prod mirror",
        requested_by="pm_huy",
        approver_role="pm",
        second_approver_username="admin_lan",
        second_approver_role="admin",
        expires_at=future_ms,
    )
    w_rca = create_release_waiver(
        proj,
        tag,
        "critical_rca",
        "rca_crit_1",
        "critical",
        "Hotfix patch scheduled",
        requested_by="pm_huy",
        approver_role="pm",
        second_approver_username="admin_lan",
        second_approver_role="admin",
        expires_at=future_ms,
    )
    w_doc = create_release_waiver(
        proj,
        tag,
        "unapproved_doc",
        "adr-009",
        "medium",
        "Doc review queued post-freeze",
        requested_by="pm_huy",
        approver_role="pm",
        expires_at=future_ms,
    )
    assert w_p0["co_approved_by"] == "admin_lan"
    assert len(list_release_waivers(proj, release_tag=tag)) == 3

    r1 = compute_release_readiness(proj, release_tag=tag)
    assert r1["verdict"] == "GO_WITH_WAIVERS"
    assert r1["verdict_label"] == "GO (With 3 Waivers)"
    assert r1["blocker_count"] == 0
    assert len(r1["applied_waivers"]) == 3

    # 4. Expired waiver MUST be ignored -> reverts to NO_GO
    past_sec = int(time.time()) - 60
    with tenant_context(proj, "main"):
        db.execute(
            "UPDATE release_waivers SET expires_at = ? WHERE id = ? AND project_id = ?",
            (past_sec, w_doc["id"], proj),
        )
        db.commit()

    r2 = compute_release_readiness(proj, release_tag=tag)
    assert r2["verdict"] == "NO_GO"
    assert r2["blocker_count"] == 1
    assert len(r2["expired_waivers"]) == 1

    # 5. Renew doc waiver, then test explicit revocation -> NO_GO + valid audit chain
    w_doc2 = create_release_waiver(
        proj,
        tag,
        "unapproved_doc",
        "adr-009",
        "medium",
        "Extended review window",
        requested_by="pm_huy",
        approver_role="pm",
    )
    assert compute_release_readiness(proj, release_tag=tag)["verdict"] == "GO_WITH_WAIVERS"

    revoked = revoke_release_waiver(proj, w_doc2["id"], "admin_lan", reason="Policy changed")
    assert revoked["status"] == "revoked"
    assert compute_release_readiness(proj, release_tag=tag)["verdict"] == "NO_GO"

    # Cross-tenant isolation check
    assert list_release_waivers("other_project") == []
    with pytest.raises(NotFoundError):
        revoke_release_waiver("other_project", w_rca["id"], "admin_lan")

    chain = verify_audit_chain(proj)
    assert chain["valid"] is True
    assert chain["total_entries"] >= 4


# ---------------------------------------------------------------------------
# AC-PM-02: Auto Release Notes + Audience-Filtered Client Summary + Save as Doc
# ---------------------------------------------------------------------------


def test_generate_release_notes_filters_internal_rules_and_saves_doc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_env(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_pm_notes"

    # Seed documents & frozen baselines v1.0.0 -> v1.1.0
    _insert_doc_version(
        proj, "prd-core", "v1", doc_role="prd", status="active", approval_status="approved"
    )
    _insert_doc_version(
        proj, "prd-core", "v2", doc_role="prd", status="active", approval_status="approved"
    )
    _insert_doc_version(
        proj, "api-v2", "v1", doc_role="api_contract", status="active", approval_status="approved"
    )
    create_baseline(proj, "v1.0.0", "Release 1.0", actor_username="pm_huy")
    add_baseline_item(proj, "v1.0.0", "prd-core", "v1")
    freeze_baseline(proj, "v1.0.0", actor_username="pm_huy")

    create_baseline(proj, "v1.1.0", "Release 1.1", actor_username="pm_huy")
    add_baseline_item(proj, "v1.1.0", "prd-core", "v2")
    add_baseline_item(proj, "v1.1.0", "api-v2", "v1")
    freeze_baseline(proj, "v1.1.0", actor_username="pm_huy")

    # Verified requirement, passed UAT, resolved RCA with raw stacktrace
    ba_rtm.create_requirement(
        proj, "REQ-101", "OAuth2 PKCE Login", priority="P0", status="verified"
    )
    c1 = qc_uat.create_uat_cycle(proj, "UAT 1.1", release_tag="v1.1.0", actor_username="qc_lead")
    qc_uat.add_uat_execution(
        proj, c1["id"], "Verify OAuth2 PKCE handshake", priority="P0", status="pass"
    )
    _insert_rca_incident(
        proj,
        "rca_resolved_1",
        severity="high",
        status="resolved",
        fault_domain="oauth_token",
        normalized_signature="Traceback (most recent call last): File /srv/secret/auth.py line 42",
        self_heal_hint="INTERNAL_SECRET_HINT: rotate signing key",
    )

    # Internal doc comment (must NEVER leak to client_summary)
    gov.create_comment(
        proj,
        "prd-core",
        "v2",
        "INTERNAL_COMMENT_SECRET: vendor SLA penalty clause",
        visibility="internal",
        author_username="pm_huy",
    )

    # Seed M8 rules: one internal, one client_visible
    fb_int = le.submit_feedback(
        project_id=proj,
        source_surface="pm_search",
        feedback_type="domain_rule",
        user_correction_text="INTERNAL_RULE_SECRET: Legacy billing cron runs at 03:00 UTC.",
        query_text="release notes v1.1.0 prd-core oauth2",
        submitted_by_username="ba_linh",
        visibility="internal",
    )
    asyncio.run(
        le.review_feedback(
            proj,
            fb_int["id"],
            decision="approve",
            reviewer_username="pm_huy",
            trigger_pattern="release notes v1.1.0 prd-core",
            verified_correction="INTERNAL_RULE_SECRET: Legacy billing cron runs at 03:00 UTC.",
            visibility="internal",
        )
    )

    fb_cli = le.submit_feedback(
        project_id=proj,
        source_surface="pm_search",
        feedback_type="domain_rule",
        user_correction_text="CLIENT_PUBLIC_NOTE: OAuth2 PKCE is now enforced for all SSO logins.",
        query_text="release notes v1.1.0 prd-core oauth2",
        submitted_by_username="ba_linh",
        visibility="client_visible",
    )
    asyncio.run(
        le.review_feedback(
            proj,
            fb_cli["id"],
            decision="approve",
            reviewer_username="pm_huy",
            trigger_pattern="release notes v1.1.0 prd-core",
            verified_correction="CLIENT_PUBLIC_NOTE: OAuth2 PKCE is now enforced for all SSO logins.",
            visibility="client_visible",
        )
    )

    # Enable Q1 mandatory doc approval and generate as admin with save_as_doc=True
    upsert_governance_policy(proj, require_doc_approval=True, actor_username="admin_lan")
    notes = asyncio.run(
        generate_release_notes(
            proj,
            "v1.0.0",
            "v1.1.0",
            release_tag="v1.1.0",
            save_as_doc=True,
            actor_username="admin_lan",
            auth_method="session",
        )
    )

    # Technical markdown includes baseline diff, internal rule, and RCA details
    assert "prd-core" in notes["technical_markdown"]
    assert "v1 -> v2" in notes["technical_markdown"]
    assert "INTERNAL_RULE_SECRET" in notes["technical_markdown"]
    assert "INTERNAL_SECRET_HINT" in notes["technical_markdown"]

    # Client summary includes client_visible rule, NEVER leaks internal rule, comments, or stacktrace
    assert "CLIENT_PUBLIC_NOTE" in notes["client_summary"]
    assert "INTERNAL_RULE_SECRET" not in notes["client_summary"]
    assert "INTERNAL_COMMENT_SECRET" not in notes["client_summary"]
    assert "INTERNAL_SECRET_HINT" not in notes["client_summary"]
    assert "/srv/secret/auth.py" not in notes["client_summary"]

    # Q1 require_doc_approval=True -> saved release_notes doc starts in draft isolation
    saved = notes["saved_doc"]
    assert saved is not None
    assert saved["doc_role"] == "release_notes"
    assert saved["status"] == "draft"
    assert saved["approval_status"] == "draft"

    # When require_doc_approval=False, save_as_doc=True publishes directly as active
    upsert_governance_policy(proj, require_doc_approval=False, actor_username="admin_lan")
    notes_auto = asyncio.run(
        generate_release_notes(
            proj,
            "v1.0.0",
            "v1.1.0",
            release_tag="v1.1.0",
            save_as_doc=True,
            doc_key="release-notes-v1.1.0-auto",
            actor_username="admin_lan",
            auth_method="internal",
        )
    )
    assert notes_auto["saved_doc"]["doc_role"] == "release_notes"
    assert notes_auto["saved_doc"]["status"] == "active"
    assert notes_auto["saved_doc"]["approval_status"] == "auto_approved"


def test_generate_release_notes_defense_in_depth_against_leaky_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_env(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_pm_defense"
    captured_filters: List[Optional[str]] = []

    class LeakyMockProvider(LearnedRulesProvider):
        async def retrieve_matching_rules(
            self,
            *,
            project_id: str,
            query: str,
            source_id: Optional[str] = None,
            doc_key: Optional[str] = None,
            persona: Optional[str] = None,
            visibility_filter: Optional[str] = None,
            top_k: int = 5,
        ) -> List[Dict[str, Any]]:
            captured_filters.append(visibility_filter)
            # Deliberately ignore visibility_filter and return BOTH internal & client_visible
            return [
                {
                    "id": "r_int",
                    "rule_code": "LR-001",
                    "visibility": "internal",
                    "verified_correction": "TOP_SECRET_INTERNAL_ONLY",
                },
                {
                    "id": "r_cli",
                    "rule_code": "LR-002",
                    "visibility": "client_visible",
                    "verified_correction": "SAFE_CLIENT_NOTE",
                },
            ]

        def format_nonce_prompt_block(self, rules: List[Dict[str, Any]]):
            return "nonce", ""

        async def handle_document_mutated(self, **kwargs):
            return {}

    register_learned_rules_provider(LeakyMockProvider())
    notes = asyncio.run(
        generate_release_notes(
            proj,
            "v1.0.0",
            "v1.1.0",
            actor_username="admin_user",
        )
    )
    assert "client_visible" in captured_filters
    assert "TOP_SECRET_INTERNAL_ONLY" in notes["technical_markdown"]
    assert "TOP_SECRET_INTERNAL_ONLY" not in notes["client_summary"]
    assert "SAFE_CLIENT_NOTE" in notes["client_summary"]


# ---------------------------------------------------------------------------
# Risk & Drift Radar (including M8 needs_revalidation & outdated_doc alerts)
# ---------------------------------------------------------------------------


def test_risk_and_drift_radar_aggregates_all_risk_vectors_with_owners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_env(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_pm_radar"

    # 1. Translation-stale doc + unapproved governed doc
    _insert_doc_version(
        proj,
        "spec-en",
        "v1",
        doc_role="spec",
        status="active",
        approval_status="approved",
        owner="ba_minh",
        created_at=2000,
    )
    _insert_doc_version(
        proj,
        "spec-vi",
        "v1",
        doc_role="spec",
        status="active",
        approval_status="approved",
        owner="ba_translator",
        language="vi",
        translation_source_ref="spec-en:v0",
        created_at=1000,
    )
    _insert_doc_version(
        proj,
        "adr-012",
        "v1",
        doc_role="adr",
        status="draft",
        approval_status="changes_requested",
        owner="lead_tuan",
    )

    # 2. Drifted cross-source relation
    tenant_manager.register_project_source(proj, "backend-api", source_type="service")
    tenant_manager.register_project_source(proj, "frontend-web", source_type="frontend")
    tenant_manager.upsert_cross_source_relation(
        proj,
        src_source_id="backend-api",
        dst_source_id="frontend-web",
        relation_type="consumes_api",
        contract_key="POST /v1/orders",
        status="drifted",
        created_by="arch_linh",
    )

    # 3. Untested P0 requirement
    ba_rtm.create_requirement(
        proj,
        "REQ-P0-9",
        "Zero-downtime failover",
        priority="P0",
        status="approved",
        owner="qc_hoa",
    )

    # 4. M8 outdated_doc feedback + needs_revalidation learned rule
    fb_out = le.submit_feedback(
        project_id=proj,
        source_surface="pm_search",
        feedback_type="outdated_doc",
        severity="high",
        doc_key="spec-en",
        doc_version="v1",
        user_correction_text="spec-en v1 references deprecated v0 endpoint",
        submitted_by_username="dev_1",
        responsible_owner="ba_minh",
    )
    assert fb_out["feedback_type"] == "outdated_doc"

    fb_rule = le.submit_feedback(
        project_id=proj,
        source_surface="copilot",
        feedback_type="domain_rule",
        user_correction_text="Retry timeout must be 5s",
        query_text="retry timeout policy",
        submitted_by_username="dev_1",
        responsible_owner="lead_tuan",
    )
    approved_rule = asyncio.run(
        le.review_feedback(
            proj,
            fb_rule["id"],
            decision="approve",
            reviewer_username="pm_huy",
            trigger_pattern="retry timeout",
            verified_correction="Retry timeout must be 5s",
        )
    )
    rule_id = approved_rule["rule"]["id"]
    # Two distinct users flag wrong -> triggers needs_revalidation
    asyncio.run(le.rate_learned_rule(proj, rule_id, outcome="flagged_wrong", actor_username="dev_2"))
    asyncio.run(le.rate_learned_rule(proj, rule_id, outcome="flagged_wrong", actor_username="qc_1"))

    # 5. Open critical RCA
    _insert_rca_incident(proj, "rca_open_1", severity="critical", status="open", owner="sre_an")

    radar = get_risk_and_drift_radar(proj, branch="main", release_tag="v3.1.0")
    assert len(radar["stale_docs"]) >= 2  # translation stale + outdated_doc feedback
    assert len(radar["drifted_relations"]) == 1
    assert radar["drifted_relations"][0]["owner"] == "arch_linh"
    assert len(radar["untested_p0_reqs"]) == 1
    assert radar["untested_p0_reqs"][0]["req_code"] == "REQ-P0-9"
    assert radar["untested_p0_reqs"][0]["owner"] == "qc_hoa"
    assert len(radar["unapproved_governed_docs"]) == 1
    assert radar["unapproved_governed_docs"][0]["doc_key"] == "adr-012"
    assert len(radar["needs_revalidation_rules"]) == 1
    assert radar["needs_revalidation_rules"][0]["owner"] == "lead_tuan"
    assert len(radar["open_critical_rca"]) == 1
    assert radar["open_critical_rca"][0]["owner"] == "sre_an"

    # Every risk item must carry non-empty owner and severity
    assert radar["summary"]["total_risks"] == len(radar["items"])
    for item in radar["items"]:
        assert item.get("owner")
        assert item.get("severity") in ("critical", "high", "medium", "low")


def test_readiness_blocked_pct_conditional_go_single_db_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_env(tmp_path, monkeypatch, multi_db=False)
    proj = "proj_pm_single"

    c1 = qc_uat.create_uat_cycle(
        proj, "UAT Single DB", release_tag="v0.9.0", actor_username="qc_1"
    )
    # 1 pass, 1 blocked -> blocked_pct = 50.0, overall_pass_rate = 50.0 (no P0 failures)
    # Score: UAT 50*0.25=12.5 + Doc 100*0.20=20 + RTM 100*0.20=20 + KB 100*0.15=15 + CS 100*0.10=10 + RCA 100*0.10=10 => 87.5 (or adjust with 1 high RCA -> 75*0.10=7.5 => 85.0; add 1 P1 fail -> UAT 33.33*0.25=8.33 => 83.33 -> CONDITIONAL_GO)
    qc_uat.add_uat_execution(proj, c1["id"], "Case 1", priority="P1", status="pass")
    qc_uat.add_uat_execution(proj, c1["id"], "Case 2", priority="P1", status="blocked")
    qc_uat.add_uat_execution(proj, c1["id"], "Case 3", priority="P2", status="fail")

    res = compute_release_readiness(proj, release_tag="v0.9.0")
    assert res["blocked_pct"] == pytest.approx(33.33, abs=0.05)
    assert res["verdict"] == "CONDITIONAL_GO"
    assert 70.0 <= res["score"] < 85.0

    with pytest.raises(ValidationError):
        compute_release_readiness("")
    with pytest.raises(ValidationError):
        create_release_waiver(proj, "v0.9.0", "unapproved_doc", "d1", "medium", "", requested_by="pm")
    with pytest.raises(ValidationError):
        asyncio.run(generate_release_notes(proj, "", "v0.9.0"))

