"""Comprehensive test suite for M9: Document-Level ACL, Discovery Triage & Scoped Working Sets."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import doc_governance as gov
from projectbrain.graphify_engine.doc_governance import (
    ConflictError,
    GovernancePermissionError,
    NotFoundError,
    ValidationError,
    get_governance_policy,
    list_audit_logs,
    upsert_governance_policy,
    verify_audit_chain,
)
from projectbrain.graphify_engine.doc_scope_engine import (
    activate_working_set,
    create_working_set,
    deactivate_working_set,
    delete_working_set,
    discover_relevant_documents,
    get_working_set,
    grant_document_access,
    is_doc_authorized,
    list_document_access_rules,
    list_working_sets,
    resolve_authorized_doc_keys,
    resolve_effective_doc_scope,
    revoke_document_access,
    update_working_set,
)
from projectbrain.graphify_engine.v31_contracts import register_audit_hook


def _reset_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi_db: bool = True) -> None:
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
    db.connect()
    register_audit_hook(gov.audit_hook)


def _seed_doc(
    project_id: str,
    doc_key: str,
    *,
    version: str = "v1",
    branch: str = "main",
    source_id: str = "__default__",
    scope: str = "source",
    doc_role: str = "spec",
    folder_path: str = "/",
    title: Optional[str] = None,
    change_summary: str = "",
    tags: Optional[List[str]] = None,
    status: str = "active",
    approval_status: str = "approved",
    created_by_username: str = "system",
    owner: Optional[str] = None,
    units: Optional[List[Tuple[str, str]]] = None,
) -> None:
    now_ms = int(time.time() * 1000)
    ctx_src = None if source_id in ("__default__", "__shared__") else source_id
    eff_units = units if units is not None else [("Overview", f"Content for {doc_key}")]
    with tenant_context(project_id, branch, source_id=ctx_src):
        ensure_doc_versioning_tables()
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                total_units, status, created_at, source_id, scope, doc_role,
                title, author, created_by_username, change_summary, tags_json,
                folder_path, owner, approval_status, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"dv_{uuid.uuid4().hex}",
                project_id,
                branch,
                doc_key,
                version,
                f"{doc_key}.md",
                f"sha_{doc_key}_{version}",
                len(eff_units),
                status,
                now_ms,
                source_id,
                scope,
                doc_role,
                title or doc_key,
                created_by_username,
                created_by_username,
                change_summary,
                json.dumps(tags or []),
                folder_path,
                owner,
                approval_status,
                now_ms,
            ),
        )
        for idx, (u_title, u_md) in enumerate(eff_units):
            db.execute(
                """
                INSERT INTO document_units (
                    id, project_id, branch, doc_key, version, unit_index,
                    unit_type, unit_title, unit_sha256, markdown_text,
                    memory_ids_json, source_id, scope, doc_role
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    f"du_{uuid.uuid4().hex}",
                    project_id,
                    branch,
                    doc_key,
                    version,
                    idx,
                    "section",
                    u_title,
                    f"usha_{doc_key}_{idx}",
                    u_md,
                    "[]",
                    source_id,
                    scope,
                    doc_role,
                ),
            )
        db.commit()


# =====================================================================
# 1. Governance Policy `enforce_doc_acl` Persistence (Master DB)
# =====================================================================


def test_governance_policy_enforce_doc_acl_default_and_upsert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_acl_pol"

    default_pol = get_governance_policy(proj)
    assert default_pol["exists"] is False
    assert default_pol["enforce_doc_acl"] is False

    p1 = upsert_governance_policy(proj, enforce_doc_acl=True, actor_username="admin_u")
    assert p1["exists"] is True
    assert p1["enforce_doc_acl"] is True
    assert p1["require_doc_approval"] is True

    # Updating another field must preserve enforce_doc_acl=True
    p2 = upsert_governance_policy(proj, prevent_self_approval=False, actor_username="admin_u")
    assert p2["enforce_doc_acl"] is True
    assert p2["prevent_self_approval"] is False

    # Disabling enforce_doc_acl persists cleanly
    p3 = upsert_governance_policy(proj, enforce_doc_acl=False, actor_username="admin_u")
    assert p3["enforce_doc_acl"] is False
    assert get_governance_policy(proj)["enforce_doc_acl"] is False


# =====================================================================
# 2. Full 3-Layer Funnel Test (30 Docs -> 10 ACL -> Top 4 -> 3 WS -> Revoke -> 2)
# =====================================================================


@pytest.mark.parametrize("multi_db", [True, False])
def test_three_layer_funnel_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi_db: bool
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=multi_db)
    proj = "proj_funnel"

    # Seed 30 active documents:
    # - 10 docs under /payments (incl. /payments/webhooks), one of which will be explicitly DENIED
    # - 1 shared architecture doc under /architecture (will be granted by doc_key)
    # - 1 trap doc under /payments_secret (must NOT match folder_prefix="/payments"!)
    # - 18 other docs across /hr, /billing, /ops (including unauthorized docs with "refund webhook" text!)
    payment_docs = [
        (
            "pay-refund-webhook-spec",
            "/payments/webhooks",
            "Refund Webhook Delivery Specification",
            "Retries and HMAC signature verification for refund webhook events",
            ["payments", "refund", "webhook"],
            [
                ("Refund Webhook Contract", "POST /webhooks/refund delivers refund webhook payload with HMAC-SHA256."),
                ("Retry Backoff", "Exponential backoff up to 24 hours for refund webhook timeouts."),
            ],
        ),
        (
            "pay-refund-idempotency",
            "/payments/webhooks",
            "Refund Webhook Idempotency & Replay Guide",
            "Deduplicating refund webhook callbacks safely",
            ["payments", "refund", "webhook", "idempotency"],
            [
                ("Idempotency Keys", "Store refund webhook event_id to prevent duplicate credit postings."),
            ],
        ),
        (
            "pay-webhook-signing",
            "/payments/webhooks",
            "Payment Webhook Signature Validation",
            "Validating webhook signatures across payment and refund flows",
            ["payments", "webhook", "security"],
            [
                ("Webhook Signing", "Verify X-Pay-Signature on every incoming webhook callback."),
            ],
        ),
        (
            "pay-ledger-settlement",
            "/payments",
            "Daily Settlement Ledger",
            "Batch clearing and bank payout reconciliation",
            ["payments", "ledger"],
            [("Settlement Batch", "Reconcile merchant payouts daily at 02:00 UTC.")],
        ),
        (
            "pay-card-tokenization",
            "/payments",
            "Card Vault Tokenization",
            "PCI-DSS vault token lifecycle",
            ["payments", "pci"],
            [("Vault API", "Tokenize PAN before authorization.")],
        ),
        (
            "pay-chargeback-flow",
            "/payments",
            "Dispute and Chargeback Handling",
            "Representment workflows for card disputes",
            ["payments", "dispute"],
            [("Evidence Upload", "Submit invoice PDFs within 7 days.")],
        ),
        (
            "pay-fx-rates",
            "/payments",
            "Multi-Currency FX Engine",
            "Currency conversion quotes and spread locking",
            ["payments", "fx"],
            [("Quote Lock", "Lock FX rate for 15 minutes during checkout.")],
        ),
        (
            "pay-checkout-ui",
            "/payments",
            "Hosted Checkout Flow",
            "3DS2 redirect and mobile SDK integration",
            ["payments", "checkout"],
            [("3DS Challenge", "Handle ACS challenge iframe cleanly.")],
        ),
        (
            "pay-fraud-rules",
            "/payments",
            "Velocity Fraud Detection",
            "Real-time velocity thresholds and BIN blocking",
            ["payments", "fraud"],
            [("Velocity Check", "Block >5 declines per card in 10 minutes.")],
        ),
        (
            "pay-secret-keys",
            "/payments",
            "Payment Refund Webhook Master Signing Secrets",
            "Top secret refund webhook HMAC master keys",
            ["payments", "refund", "webhook", "secret"],
            [
                ("Master Refund Webhook Key", "refund webhook refund webhook secret production signing key"),
            ],
        ),
    ]
    for dk, folder, title, summary, tags, units in payment_docs:
        _seed_doc(
            proj,
            dk,
            folder_path=folder,
            title=title,
            change_summary=summary,
            tags=tags,
            units=units,
            doc_role="spec",
        )

    # 11th doc: shared architecture doc (granted individually via doc_key)
    _seed_doc(
        proj,
        "arch-refund-overview",
        source_id="__shared__",
        scope="project_shared",
        folder_path="/architecture",
        title="Global Refund Webhook Event Architecture",
        change_summary="Event bus topology for refund webhook fanout",
        tags=["architecture", "refund", "webhook"],
        doc_role="architecture",
        units=[
            ("Event Bus Topology", "Order service emits refund webhook notifications through Kafka."),
        ],
    )

    # 12th doc: prefix-boundary trap (/payments_secret must NOT match /payments)
    _seed_doc(
        proj,
        "pay-prefix-trap",
        folder_path="/payments_secret",
        title="Refund Webhook Secret Trap",
        change_summary="Must never match folder_prefix=/payments",
        tags=["refund", "webhook"],
        units=[("Trap", "refund webhook secret data under /payments_secret")],
    )

    # Remaining 18 docs (total = 30): unauthorized folders, some deliberately stuffed with "refund webhook"
    for i in range(1, 19):
        folder = "/hr" if i <= 6 else ("/billing" if i <= 12 else "/ops")
        stuffed = i <= 3
        _seed_doc(
            proj,
            f"other-doc-{i:02d}",
            folder_path=folder,
            title=f"Confidential HR Refund Webhook Policy {i}" if stuffed else f"General Ops Doc {i}",
            change_summary="refund webhook unauthorized" if stuffed else "Routine operational notes",
            tags=["hr", "refund", "webhook"] if stuffed else ["ops"],
            units=[
                (
                    "Restricted Section",
                    "refund webhook refund webhook confidential payroll" if stuffed else f"Ops item {i}",
                )
            ],
        )

    # Grant User A:
    # - ALLOW folder_prefix="/payments/" (normalizes to "/payments" -> matches 10 docs)
    # - ALLOW doc_key="arch-refund-overview" (+1 doc -> 11)
    # - DENY  doc_key="pay-secret-keys" (-1 doc -> exactly 10 authorized docs!)
    rule_folder = grant_document_access(
        proj,
        subject_type="username",
        subject_value="user_a",
        target_type="folder_prefix",
        target_value="/payments/",
        effect="allow",
        access_level="read",
        granted_by_username="admin_1",
    )
    assert rule_folder["target_value"] == "/payments"

    rule_arch = grant_document_access(
        proj,
        subject_type="username",
        subject_value="user_a",
        target_type="doc_key",
        target_value="arch-refund-overview",
        effect="allow",
        access_level="read",
        granted_by_username="admin_1",
    )

    grant_document_access(
        proj,
        subject_type="username",
        subject_value="user_a",
        target_type="doc_key",
        target_value="pay-secret-keys",
        effect="deny",
        access_level="read",
        granted_by_username="admin_1",
    )

    # Layer 2 check: User A has strictly 10 authorized docs out of 30
    auth_a = resolve_authorized_doc_keys(proj, username="user_a", role="collaborator", persona="developer")
    assert auth_a["total_project_docs"] == 30
    assert auth_a["restricted"] is True
    assert auth_a["authorized_count"] == 10
    assert "pay-secret-keys" in auth_a["denied_doc_keys"]
    assert "pay-secret-keys" not in auth_a["authorized_doc_keys"]
    assert "pay-prefix-trap" not in auth_a["authorized_doc_keys"]
    assert "arch-refund-overview" in auth_a["authorized_doc_keys"]
    assert "other-doc-01" not in auth_a["authorized_doc_keys"]

    assert is_doc_authorized(proj, "pay-refund-webhook-spec", username="user_a", role="collaborator", persona="developer") is True
    assert is_doc_authorized(proj, "pay-secret-keys", username="user_a", role="collaborator", persona="developer") is False
    assert is_doc_authorized(proj, "pay-prefix-trap", username="user_a", role="collaborator", persona="developer") is False
    assert is_doc_authorized(proj, "other-doc-01", username="user_a", role="collaborator", persona="developer") is False

    # Layer 3a: Fast Discovery Triage for "refund webhook" -> Top 4 strictly within User A's 10 authorized docs
    discovery = discover_relevant_documents(
        proj,
        "refund webhook",
        username="user_a",
        role="collaborator",
        persona="developer",
        top_k=4,
    )
    assert discovery["total_project_docs"] == 30
    assert discovery["authorized_docs_count"] == 10
    candidates = discovery["candidates"]
    assert len(candidates) == 4
    cand_keys = [c["doc_key"] for c in candidates]
    # Unauthorized & denied docs MUST NOT leak even though they contain "refund webhook"
    assert "pay-secret-keys" not in cand_keys
    assert "pay-prefix-trap" not in cand_keys
    assert "other-doc-01" not in cand_keys
    assert set(cand_keys) == {
        "pay-refund-webhook-spec",
        "pay-refund-idempotency",
        "arch-refund-overview",
        "pay-webhook-signing",
    }
    # Scores must be descending and normalized within (0.0, 1.0]
    scores = [c["relevance_score"] for c in candidates]
    assert scores == sorted(scores, reverse=True)
    assert all(0.0 < s <= 1.0 for s in scores)
    assert all(c["matched_units_count"] >= 1 for c in candidates)
    assert all(isinstance(c["matched_snippet"], str) and c["matched_snippet"] for c in candidates)

    # Layer 3b: Create focused Working Set of 3 docs
    selected_3 = ["pay-refund-webhook-spec", "pay-refund-idempotency", "arch-refund-overview"]
    ws = create_working_set(
        proj,
        "Refund Webhook Investigation",
        owner_username="user_a",
        role="collaborator",
        persona="developer",
        doc_keys=selected_3,
        activate=True,
    )
    assert ws["is_active"] is True
    assert ws["selected_docs_count"] == 3
    assert ws["effective_docs_count"] == 3
    assert ws["revoked_count"] == 0

    # Resolve effective scope via active working set -> strictly those 3
    scope_before = resolve_effective_doc_scope(
        proj,
        username="user_a",
        role="collaborator",
        persona="developer",
        use_active_working_set=True,
    )
    assert scope_before["is_scoped"] is True
    assert scope_before["restricted_by_acl"] is True
    assert scope_before["working_set_id"] == ws["id"]
    assert scope_before["working_set_name"] == "Refund Webhook Investigation"
    assert scope_before["allowed_doc_keys"] == sorted(selected_3)
    assert scope_before["selected_docs_count"] == 3
    assert scope_before["effective_docs_count"] == 3
    assert scope_before["revoked_count"] == 0
    assert scope_before["revoked_or_unauthorized_doc_keys"] == []

    # Attempting to add an unauthorized or denied doc raises 403 GovernancePermissionError
    with pytest.raises(GovernancePermissionError):
        create_working_set(
            proj,
            "Bad Set",
            owner_username="user_a",
            role="collaborator",
            persona="developer",
            doc_keys=["pay-refund-webhook-spec", "other-doc-01"],
        )
    with pytest.raises(GovernancePermissionError):
        update_working_set(
            proj,
            ws["id"],
            username="user_a",
            role="collaborator",
            persona="developer",
            doc_keys=["pay-refund-webhook-spec", "pay-secret-keys"],
        )

    # Admin revokes access to 1 of the 3 docs (`arch-refund-overview`)
    revoked_res = revoke_document_access(proj, rule_arch["id"], actor_username="admin_1")
    assert revoked_res["revoked"] is True

    # Mandatory server-side intersection automatically narrows to 2 docs with revoked_count == 1
    scope_after = resolve_effective_doc_scope(
        proj,
        username="user_a",
        role="collaborator",
        persona="developer",
        use_active_working_set=True,
    )
    assert scope_after["is_scoped"] is True
    assert scope_after["selected_docs_count"] == 3
    assert scope_after["effective_docs_count"] == 2
    assert scope_after["revoked_count"] == 1
    assert scope_after["revoked_or_unauthorized_doc_keys"] == ["arch-refund-overview"]
    assert scope_after["allowed_doc_keys"] == sorted(
        ["pay-refund-webhook-spec", "pay-refund-idempotency"]
    )

    # Working set inspection also reports live revocation counts
    ws_live = get_working_set(proj, ws["id"], username="user_a", role="collaborator", persona="developer")
    assert ws_live["effective_docs_count"] == 2
    assert ws_live["revoked_count"] == 1
    assert ws_live["revoked_or_unauthorized_doc_keys"] == ["arch-refund-overview"]

    # Enforce strict ACL: user_b with 0 grants fails closed (`allowed_doc_keys == []`)
    upsert_governance_policy(proj, enforce_doc_acl=True, actor_username="admin_1")
    scope_b = resolve_effective_doc_scope(
        proj,
        username="user_b",
        role="collaborator",
        persona="developer",
    )
    assert scope_b["restricted_by_acl"] is True
    assert scope_b["allowed_doc_keys"] == []
    assert scope_b["effective_docs_count"] == 0
    assert scope_b["authorized_docs_count"] == 0

    # Hash-chained audit log integrity across all ACL & Working Set operations
    chain = verify_audit_chain(proj)
    assert chain["valid"] is True
    assert chain["total_entries"] >= 5
    acl_logs = list_audit_logs(proj, entity_type="doc_acl")
    assert len(acl_logs) >= 4


# =====================================================================
# 3. Deny Precedence, Creator/Owner Rules, Expiration, Legacy & Client Modes
# =====================================================================


def test_acl_deny_overrides_creator_owner_and_handles_expiry_and_roles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_acl_rules"
    upsert_governance_policy(proj, enforce_doc_acl=True, actor_username="admin_1")

    _seed_doc(proj, "doc-created-by-alice", created_by_username="alice", doc_role="prd", folder_path="/product")
    _seed_doc(proj, "doc-owned-by-alice", created_by_username="bob", owner="alice", doc_role="srs", folder_path="/specs")
    _seed_doc(proj, "doc-qa-plan", created_by_username="bob", doc_role="test_plan", folder_path="/qa")
    _seed_doc(proj, "doc-backend-api", created_by_username="bob", source_id="backend-api", doc_role="api_contract", folder_path="/api")
    _seed_doc(proj, "doc-draft-unapproved", created_by_username="bob", status="active", approval_status="draft", folder_path="/product")
    _seed_doc(proj, "doc-archived", created_by_username="alice", status="archived", approval_status="approved", folder_path="/product")

    # Alice automatically gets her created & owned active docs (not archived)
    auth_alice = resolve_authorized_doc_keys(proj, username="alice", role="collaborator", persona="ba")
    assert auth_alice["authorized_doc_keys"] == {"doc-created-by-alice", "doc-owned-by-alice"}

    # Explicit DENY wins even over creator!
    grant_document_access(
        proj,
        subject_type="username",
        subject_value="alice",
        target_type="doc_key",
        target_value="doc-created-by-alice",
        effect="deny",
        granted_by_username="admin_1",
    )
    auth_alice2 = resolve_authorized_doc_keys(proj, username="alice", role="collaborator", persona="ba")
    assert "doc-created-by-alice" in auth_alice2["denied_doc_keys"]
    assert auth_alice2["authorized_doc_keys"] == {"doc-owned-by-alice"}

    # Persona rule + doc_role target + source_id target
    grant_document_access(
        proj,
        subject_type="persona",
        subject_value="qc",
        target_type="doc_role",
        target_value="test_plan",
        effect="allow",
        granted_by_username="admin_1",
    )
    grant_document_access(
        proj,
        subject_type="role",
        subject_value="collaborator",
        target_type="source_id",
        target_value="backend-api",
        effect="allow",
        granted_by_username="admin_1",
    )
    # Expired allow rule must be ignored
    grant_document_access(
        proj,
        subject_type="username",
        subject_value="charlie",
        target_type="doc_key",
        target_value="doc-created-by-alice",
        effect="allow",
        expires_at=int(time.time() * 1000) - 60_000,
        granted_by_username="admin_1",
    )
    active_rules = list_document_access_rules(proj, include_expired=False)
    all_rules = list_document_access_rules(proj, include_expired=True)
    assert len(all_rules) == len(active_rules) + 1

    auth_charlie = resolve_authorized_doc_keys(proj, username="charlie", role="collaborator", persona="qc")
    assert "doc-created-by-alice" not in auth_charlie["authorized_doc_keys"]
    assert "doc-qa-plan" in auth_charlie["authorized_doc_keys"]
    assert "doc-backend-api" in auth_charlie["authorized_doc_keys"]

    # Admin bypasses ACL when approved_only=False
    auth_admin = resolve_authorized_doc_keys(proj, username="root_admin", role="admin", persona="pm")
    assert auth_admin["acl_mode"] == "admin_unrestricted"
    assert auth_admin["restricted"] is False
    assert auth_admin["authorized_doc_keys"] is None
    assert auth_admin["authorized_count"] == 5  # all 5 active (archived excluded)

    # Client persona enforces approved_only=True (excludes approval_status='draft')
    grant_document_access(
        proj,
        subject_type="all",
        subject_value="*",
        target_type="folder_prefix",
        target_value="/product",
        effect="allow",
        granted_by_username="admin_1",
    )
    auth_client = resolve_authorized_doc_keys(proj, username="ext_client", role="reader", persona="client")
    assert "doc-created-by-alice" in auth_client["authorized_doc_keys"]
    assert "doc-draft-unapproved" not in auth_client["authorized_doc_keys"]


def test_legacy_open_mode_and_deny_only_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_legacy"
    _seed_doc(proj, "doc-alpha", folder_path="/a")
    _seed_doc(proj, "doc-beta", folder_path="/b")

    # Legacy project: enforce_doc_acl=False & 0 rules -> completely unrestricted
    auth = resolve_authorized_doc_keys(proj, username="dev1", role="collaborator", persona="developer")
    assert auth["restricted"] is False
    assert auth["authorized_doc_keys"] is None
    assert auth["acl_mode"] == "legacy_open"

    scope = resolve_effective_doc_scope(proj, username="dev1", role="collaborator", persona="developer")
    assert scope["allowed_doc_keys"] is None
    assert scope["restricted_by_acl"] is False
    assert scope["is_scoped"] is False

    # Adding only a DENY rule restricts just that doc
    grant_document_access(
        proj,
        subject_type="username",
        subject_value="dev1",
        target_type="doc_key",
        target_value="doc-beta",
        effect="deny",
    )
    auth2 = resolve_authorized_doc_keys(proj, username="dev1", role="collaborator", persona="developer")
    assert auth2["restricted"] is True
    assert auth2["acl_mode"] == "deny_only"
    assert auth2["authorized_doc_keys"] == {"doc-alpha"}
    assert auth2["denied_doc_keys"] == {"doc-beta"}


# =====================================================================
# 4. Multilingual EN / VI / JA Discovery Triage
# =====================================================================


def test_discovery_triage_unicode_vi_ja_and_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_i18n"

    _seed_doc(
        proj,
        "vi-hoan-tien-spec",
        folder_path="/payments/vn",
        doc_role="srs",
        title="Đặc tả Quy trình Hoàn tiền Thanh toán",
        change_summary="Xử lý hoàn tiền qua cổng thanh toán nội địa",
        tags=["hoàn tiền", "thanh toán"],
        units=[("Hoàn tiền tự động", "Khi đơn hàng bị hủy, hệ thống gửi yêu cầu hoàn tiền về ngân hàng.")],
    )
    _seed_doc(
        proj,
        "ja-henkin-webhook",
        folder_path="/payments/jp",
        doc_role="api_contract",
        title="返金ウェブフック連携仕様",
        change_summary="決済ゲートウェイからの返金通知処理",
        tags=["返金", "ウェブフック"],
        units=[("署名検証", "返金ウェブフックのHMAC署名を検証してから残高を更新します。")],
    )
    _seed_doc(
        proj,
        "en-auth-spec",
        folder_path="/security",
        doc_role="spec",
        title="OAuth2 Token Rotation",
        units=[("Refresh Tokens", "Rotate refresh tokens on every exchange.")],
    )

    # Vietnamese accented query
    res_vi = discover_relevant_documents(proj, "hoàn tiền thanh toán", username="dev1")
    assert res_vi["candidates"][0]["doc_key"] == "vi-hoan-tien-spec"
    assert res_vi["candidates"][0]["relevance_score"] > 0.3

    # Vietnamese unaccented query still matches accented document
    res_vi_ascii = discover_relevant_documents(proj, "hoan tien ngan hang", username="dev1")
    assert res_vi_ascii["candidates"][0]["doc_key"] == "vi-hoan-tien-spec"

    # Japanese query
    res_ja = discover_relevant_documents(proj, "返金ウェブフック", username="dev1")
    assert res_ja["candidates"][0]["doc_key"] == "ja-henkin-webhook"
    assert res_ja["candidates"][0]["matched_units_count"] == 1

    # Filter by doc_role & folder_prefix
    res_filtered = discover_relevant_documents(
        proj,
        "hoàn tiền",
        username="dev1",
        doc_role="api_contract",
        folder_prefix="/payments/jp",
    )
    assert res_filtered["matched_docs_count"] == 0
    assert res_filtered["candidates"] == []


# =====================================================================
# 5. Working Sets CRUD, Limits, Sharing, Precedence & Validation
# =====================================================================


def test_working_sets_crud_sharing_limits_and_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_ws"
    for dk in ("doc-1", "doc-2", "doc-3", "doc-4"):
        _seed_doc(proj, dk, folder_path="/core")

    # Max docs limit enforcement (ValueError / ValidationError 400)
    with pytest.raises(ValueError):
        create_working_set(
            proj,
            "Too Big",
            owner_username="alice",
            doc_keys=["doc-1", "doc-2", "doc-3"],
            max_docs_limit=2,
        )

    # Invalid doc_key format rejected
    with pytest.raises(ValidationError):
        create_working_set(
            proj,
            "Bad Key",
            owner_username="alice",
            doc_keys=["../escape"],
        )

    ws1 = create_working_set(
        proj,
        "Sprint 1",
        owner_username="alice",
        doc_keys=["doc-1", "doc-2"],
        activate=True,
        is_shared=False,
    )
    assert ws1["is_active"] is True

    # Duplicate name for same owner -> 409 ConflictError
    with pytest.raises(ConflictError):
        create_working_set(proj, "Sprint 1", owner_username="alice", doc_keys=["doc-1"])

    # Creating second active working set deactivates the first
    ws2 = create_working_set(
        proj,
        "Sprint 2 Shared",
        owner_username="alice",
        doc_keys=["doc-2", "doc-3", "doc-4"],
        activate=True,
        is_shared=True,
    )
    assert ws2["is_active"] is True
    assert get_working_set(proj, ws1["id"], username="alice")["is_active"] is False

    # Private working set is forbidden (403) for bob
    with pytest.raises(GovernancePermissionError):
        get_working_set(proj, ws1["id"], username="bob", role="collaborator")
    with pytest.raises(GovernancePermissionError):
        resolve_effective_doc_scope(proj, username="bob", role="collaborator", working_set_id=ws1["id"])

    # Shared working set IS readable by bob, and strictly intersected with bob's ACL!
    grant_document_access(
        proj,
        subject_type="username",
        subject_value="bob",
        target_type="doc_key",
        target_value="doc-4",
        effect="deny",
    )
    ws2_for_bob = get_working_set(proj, ws2["id"], username="bob", role="collaborator")
    assert ws2_for_bob["effective_docs_count"] == 2
    assert ws2_for_bob["revoked_count"] == 1
    assert ws2_for_bob["effective_doc_keys"] == ["doc-2", "doc-3"]

    # Bob cannot mutate or delete alice's shared working set (403)
    with pytest.raises(GovernancePermissionError):
        update_working_set(proj, ws2["id"], username="bob", role="collaborator", name="Hijacked")
    with pytest.raises(GovernancePermissionError):
        activate_working_set(proj, ws2["id"], username="bob", role="collaborator")
    with pytest.raises(GovernancePermissionError):
        delete_working_set(proj, ws2["id"], username="bob", role="collaborator")

    # Precedence: explicit doc_keys > explicit working_set_id > use_active_working_set
    s_explicit = resolve_effective_doc_scope(
        proj,
        username="alice",
        working_set_id=ws1["id"],
        doc_keys=["doc-4"],
        use_active_working_set=True,
    )
    assert s_explicit["allowed_doc_keys"] == ["doc-4"]
    assert s_explicit["working_set_id"] is None

    s_ws1 = resolve_effective_doc_scope(
        proj,
        username="alice",
        working_set_id=ws1["id"],
        use_active_working_set=True,
    )
    assert s_ws1["allowed_doc_keys"] == ["doc-1", "doc-2"]
    assert s_ws1["working_set_id"] == ws1["id"]

    # Activate ws1, then deactivate all, then delete
    act_ws1 = activate_working_set(proj, ws1["id"], username="alice")
    assert act_ws1["is_active"] is True
    assert get_working_set(proj, ws2["id"], username="alice")["is_active"] is False

    deact = deactivate_working_set(proj, username="alice")
    assert deact["deactivated_count"] == 1
    s_unscoped = resolve_effective_doc_scope(proj, username="alice", use_active_working_set=True)
    assert s_unscoped["is_scoped"] is False
    assert s_unscoped["allowed_doc_keys"] is None

    # List working sets for bob includes alice's shared set only (not private ws1)
    bob_sets = list_working_sets(proj, username="bob", role="collaborator", include_shared=True)
    assert [s["id"] for s in bob_sets] == [ws2["id"]]

    # Delete ws1
    del_res = delete_working_set(proj, ws1["id"], username="alice")
    assert del_res["deleted"] is True
    with pytest.raises(NotFoundError):
        get_working_set(proj, ws1["id"], username="alice")


def test_acl_enum_validation_and_upsert_idempotency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)
    proj = "proj_enum"

    with pytest.raises(ValidationError):
        grant_document_access(
            proj, subject_type="group", subject_value="eng", target_type="doc_key", target_value="doc-1"
        )
    with pytest.raises(ValidationError):
        grant_document_access(
            proj, subject_type="username", subject_value="alice", target_type="tag", target_value="v1"
        )
    with pytest.raises(ValidationError):
        grant_document_access(
            proj, subject_type="username", subject_value="alice", target_type="doc_key", target_value="doc-1", effect="maybe"
        )
    with pytest.raises(ValidationError):
        grant_document_access(
            proj, subject_type="username", subject_value="alice", target_type="doc_key", target_value="doc-1", access_level="super"
        )
    with pytest.raises(ValidationError):
        grant_document_access(
            proj, subject_type="username", subject_value="alice", target_type="doc_key", target_value="INVALID KEY!"
        )
    with pytest.raises(ValidationError):
        grant_document_access(
            proj, subject_type="username", subject_value="alice", target_type="folder_prefix", target_value="/payments/../secrets"
        )

    # Upsert on same unique tuple updates access_level & notes without duplicating row
    r1 = grant_document_access(
        proj,
        subject_type="username",
        subject_value="alice",
        target_type="doc_key",
        target_value="doc-1",
        effect="allow",
        access_level="read",
        notes="initial",
    )
    r2 = grant_document_access(
        proj,
        subject_type="username",
        subject_value="alice",
        target_type="doc_key",
        target_value="doc-1",
        effect="allow",
        access_level="write",
        notes="upgraded",
    )
    assert r1["id"] == r2["id"]
    assert r2["access_level"] == "write"
    assert r2["notes"] == "upgraded"
    assert len(list_document_access_rules(proj)) == 1

    with pytest.raises(NotFoundError):
        revoke_document_access(proj, "acl_nonexistent")
