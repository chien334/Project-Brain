"""Verification suite for TASK-V31-04: M2 Document Governance Workflow Engine."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

import pytest

from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import doc_governance as gov
from projectbrain.graphify_engine.doc_governance import (
    ConflictError,
    GovernanceAuditHook,
    GovernancePermissionError,
    NotFoundError,
    ValidationError,
    add_baseline_item,
    auto_seed_governance_policy_if_needed,
    compare_baselines,
    create_baseline,
    create_comment,
    freeze_baseline,
    get_approval_queue,
    get_baseline,
    get_canonical_lifecycle_state,
    get_governance_policy,
    get_notifications_feed,
    is_version_in_frozen_baseline,
    list_audit_logs,
    list_baselines,
    list_comments,
    list_document_reviews,
    list_templates,
    remove_baseline_item,
    resolve_comment,
    should_require_doc_approval,
    transition_document_version,
    upsert_governance_policy,
    upsert_template,
    verify_audit_chain,
)
from projectbrain.graphify_engine.v31_contracts import get_audit_hook, register_audit_hook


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


def _insert_doc_version(
    project_id: str,
    doc_key: str,
    version: str,
    *,
    branch: str = "main",
    source_id: str = "__default__",
    scope: str = "source",
    doc_role: str = "spec",
    status: str = "draft",
    approval_status: str = "draft",
    created_by_username: str = "alice",
    file_sha256: str = "sha_abc",
    supersedes_doc_keys: List[str] | None = None,
) -> None:
    import json

    ctx_src = None if source_id == "__default__" else source_id
    now_ms = int(time.time() * 1000)
    with tenant_context(project_id, branch, source_id=ctx_src):
        ensure_doc_versioning_tables()
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                total_units, status, created_at, source_id, scope, doc_role,
                title, author, created_by_username, approval_status,
                supersedes_doc_keys_json, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"dv_{uuid.uuid4().hex}",
                project_id,
                branch,
                doc_key,
                version,
                f"{doc_key}.md",
                file_sha256,
                2,
                status,
                now_ms,
                source_id,
                scope,
                doc_role,
                doc_key.upper(),
                created_by_username,
                created_by_username,
                approval_status,
                json.dumps(supersedes_doc_keys or []),
                now_ms,
            ),
        )
        db.commit()


# =====================================================================
# 1. GovernanceAuditHook & Hash-Chained Audit Verification
# =====================================================================


def test_audit_hook_auto_registered_and_hash_chain_tamper_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db(tmp_path, monkeypatch)

    hook = get_audit_hook()
    assert isinstance(hook, GovernanceAuditHook)

    id1 = hook.record_audit(
        project_id="proj-audit",
        entity_type="document",
        entity_key="spec-1",
        version="v1",
        action="upload",
        actor_username="alice",
        after_state={"status": "draft", "units": 3},
    )
    id2 = hook.record_audit(
        project_id="proj-audit",
        entity_type="document",
        entity_key="spec-1",
        version="v1",
        action="submit_review",
        actor_username="alice",
        after_state={"status": "draft", "approval_status": "in_review"},
    )
    id3 = hook.record_audit(
        project_id="proj-audit",
        entity_type="document",
        entity_key="spec-1",
        version="v1",
        action="approve",
        actor_username="bob",
        after_state={"status": "approved", "approval_status": "approved"},
    )

    check = verify_audit_chain("proj-audit")
    assert check == {"valid": True, "total_entries": 3, "broken_at_id": None}

    logs = list_audit_logs("proj-audit", entity_type="document", entity_key="spec-1")
    assert [l["id"] for l in logs] == [id3, id2, id1]
    assert logs[2]["prev_hash"] == "GENESIS"
    assert logs[1]["prev_hash"] == logs[2]["entry_hash"]
    assert logs[0]["prev_hash"] == logs[1]["entry_hash"]
    assert logs[0]["after_state"]["approval_status"] == "approved"

    # Empty project verifies cleanly
    assert verify_audit_chain("proj-empty") == {
        "valid": True,
        "total_entries": 0,
        "broken_at_id": None,
    }

    # Tamper with middle row's after_state_json directly in DB -> chain breaks at id2
    db.execute(
        "UPDATE governance_audit_logs SET after_state_json = ? WHERE project_id = ? AND id = ?",
        ('{"tampered":true}', "proj-audit", id2),
    )
    db.commit()

    tampered_check = verify_audit_chain("proj-audit")
    assert tampered_check["valid"] is False
    assert tampered_check["total_entries"] == 3
    assert tampered_check["broken_at_id"] == id2


# =====================================================================
# 2. Q1 Governance Policies & Legacy Backward Compatibility Guard
# =====================================================================


def test_q1_policy_and_legacy_backward_compat_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db(tmp_path, monkeypatch)
    monkeypatch.delenv("PB_REQUIRE_DOC_APPROVAL", raising=False)
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")

    # Legacy unauthenticated call with no policy row -> False (228+ baseline compat)
    assert (
        should_require_doc_approval(
            "legacy-proj",
            scope="project_shared",
            doc_role="prd",
            auth_method="internal",
            is_authenticated=False,
        )
        is False
    )

    # Web UI (auth_method == "session") -> True for project_shared and governed roles
    assert (
        should_require_doc_approval(
            "legacy-proj",
            scope="project_shared",
            doc_role="general",
            auth_method="session",
            is_authenticated=True,
        )
        is True
    )
    assert (
        should_require_doc_approval(
            "legacy-proj",
            scope="source",
            doc_role="architecture",
            auth_method="session",
            is_authenticated=True,
        )
        is True
    )
    # Non-governed source/general stays False even on session
    assert (
        should_require_doc_approval(
            "legacy-proj",
            scope="source",
            doc_role="general",
            auth_method="session",
            is_authenticated=True,
        )
        is False
    )

    # PB_REQUIRE_REST_AUTH=true only enforces when is_authenticated=True
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    assert (
        should_require_doc_approval(
            "legacy-proj",
            scope="project_shared",
            doc_role="srs",
            auth_method="bearer",
            is_authenticated=False,
        )
        is False
    )
    assert (
        should_require_doc_approval(
            "legacy-proj",
            scope="project_shared",
            doc_role="srs",
            auth_method="bearer",
            is_authenticated=True,
        )
        is True
    )

    # PB_REQUIRE_DOC_APPROVAL=true forces True for governed targets
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_REQUIRE_DOC_APPROVAL", "true")
    assert (
        should_require_doc_approval(
            "legacy-proj",
            scope="source",
            doc_role="api_contract",
            auth_method="internal",
            is_authenticated=False,
        )
        is True
    )
    monkeypatch.delenv("PB_REQUIRE_DOC_APPROVAL", raising=False)

    # auto_seed skips unauthenticated legacy project, seeds authenticated project
    assert auto_seed_governance_policy_if_needed("unauth-proj") is None
    assert get_governance_policy("unauth-proj")["exists"] is False

    seeded = auto_seed_governance_policy_if_needed(
        "auth-proj", auth_method="session", is_authenticated=True, actor_username="pm_linh"
    )
    assert seeded is not None
    assert seeded["exists"] is True
    assert seeded["require_doc_approval"] is True

    # Explicit policy row enforces approval even for internal calls
    assert (
        should_require_doc_approval(
            "auth-proj",
            scope="source",
            doc_role="adr",
            auth_method="internal",
            is_authenticated=False,
        )
        is True
    )

    # Admin can toggle policy off explicitly
    updated = upsert_governance_policy(
        "auth-proj",
        require_doc_approval=False,
        prevent_self_approval=False,
        actor_username="admin",
    )
    assert updated["require_doc_approval"] is False
    assert updated["prevent_self_approval"] is False
    assert (
        should_require_doc_approval(
            "auth-proj",
            scope="project_shared",
            doc_role="prd",
            auth_method="internal",
            is_authenticated=False,
        )
        is False
    )


# =====================================================================
# 3. Document Lifecycle State Machine, Self-Approval 403 & Lock 409
# =====================================================================


def test_lifecycle_transitions_self_approval_seed_token_and_optimistic_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db(tmp_path, monkeypatch)
    proj = "proj-life"

    _insert_doc_version(
        proj,
        "adr-001",
        "v1",
        scope="project_shared",
        source_id="__shared__",
        doc_role="adr",
        status="active",
        approval_status="approved",
        created_by_username="alice",
    )
    _insert_doc_version(
        proj,
        "adr-002",
        "v1",
        scope="project_shared",
        source_id="__shared__",
        doc_role="adr",
        status="draft",
        approval_status="draft",
        created_by_username="alice",
        supersedes_doc_keys=["adr-001"],
    )
    _insert_doc_version(
        proj,
        "adr-002",
        "v2",
        scope="project_shared",
        source_id="__shared__",
        doc_role="adr",
        status="draft",
        approval_status="draft",
        created_by_username="alice",
    )

    # Cannot approve straight from draft (must submit_review first)
    with pytest.raises(ConflictError):
        transition_document_version(
            proj,
            "adr-002",
            "v1",
            "approve",
            source_id="__shared__",
            actor_username="bob",
        )

    # Submit for review with assigned reviewers
    res_sub = transition_document_version(
        proj,
        "adr-002",
        "v1",
        "submit_review",
        source_id="__shared__",
        expected_state="draft",
        actor_username="alice",
        reviewers=["bob"],
    )
    assert res_sub["old_state"] == "draft"
    assert res_sub["new_state"] == "in_review"
    assert res_sub["doc_status"] == "draft"
    assert res_sub["approval_status"] == "in_review"

    queue = get_approval_queue(proj, source_id="__shared__", doc_roles=["adr"])
    assert [q["doc_key"] for q in queue] == ["adr-002"]

    # Optimistic lock mismatch -> 409 ConflictError
    with pytest.raises(ConflictError):
        transition_document_version(
            proj,
            "adr-002",
            "v1",
            "request_changes",
            source_id="__shared__",
            expected_state="draft",
            actor_username="bob",
        )

    # Request changes -> back to draft/changes_requested, then resubmit, then reject, then resubmit
    res_chg = transition_document_version(
        proj,
        "adr-002",
        "v1",
        "request_changes",
        source_id="__shared__",
        expected_state="in_review",
        actor_username="bob",
        comment="Clarify rollback strategy",
    )
    assert res_chg["new_state"] == "changes_requested"

    transition_document_version(
        proj,
        "adr-002",
        "v1",
        "submit_review",
        source_id="__shared__",
        actor_username="alice",
    )
    res_rej = transition_document_version(
        proj,
        "adr-002",
        "v1",
        "reject",
        source_id="__shared__",
        actor_username="bob",
        comment="Outdated scope",
    )
    assert res_rej["new_state"] == "rejected"

    transition_document_version(
        proj,
        "adr-002",
        "v1",
        "submit_review",
        source_id="__shared__",
        actor_username="alice",
    )

    # Self-approval -> 403 PermissionError + denied audit record
    with pytest.raises(PermissionError) as exc_info:
        transition_document_version(
            proj,
            "adr-002",
            "v1",
            "approve",
            source_id="__shared__",
            actor_username="alice",
        )
    assert isinstance(exc_info.value, GovernancePermissionError)

    # Default seed token -> 403 PermissionError on approve
    with pytest.raises(PermissionError):
        transition_document_version(
            proj,
            "adr-002",
            "v1",
            "approve",
            source_id="__shared__",
            actor_username="bob",
            has_default_token=True,
        )

    # Legitimate approval by bob
    res_app = transition_document_version(
        proj,
        "adr-002",
        "v1",
        "approve",
        source_id="__shared__",
        actor_username="bob",
        comment="LGTM",
    )
    assert res_app["new_state"] == "approved"
    assert res_app["doc_status"] == "approved"
    assert res_app["approval_status"] == "approved"
    assert res_app["document"]["approved_by"] == "bob"

    # Default seed token -> 403 PermissionError on publish
    with pytest.raises(PermissionError):
        transition_document_version(
            proj,
            "adr-002",
            "v1",
            "publish",
            source_id="__shared__",
            actor_username="bob",
            has_default_token=True,
        )

    # Publish with activate_fn and ADR superseding
    activated_calls: List[Dict[str, Any]] = []

    def _fake_activate(doc_key: str, version: str, project_id: str, **kwargs):
        activated_calls.append({"doc_key": doc_key, "version": version, "project_id": project_id})
        return {"indexed": True}

    res_pub = transition_document_version(
        proj,
        "adr-002",
        "v1",
        "publish",
        source_id="__shared__",
        actor_username="bob",
        activate_fn=_fake_activate,
    )
    assert res_pub["new_state"] == "active"
    assert res_pub["doc_status"] == "active"
    assert res_pub["activation_result"] == {"indexed": True}
    assert activated_calls == [{"doc_key": "adr-002", "version": "v1", "project_id": proj}]
    assert "adr-001" in res_pub["superseded_doc_keys"]

    # Verify adr-001 was marked superseded in DB
    with tenant_context(proj, "main", source_id="__shared__"):
        adr1 = db.fetchone(
            "SELECT status FROM document_versions WHERE project_id=? AND doc_key='adr-001' AND version='v1'",
            (proj,),
        )
    assert adr1 is not None and adr1["status"] == "superseded"

    # Deprecate -> Archive (with purge_fn) -> Restore to draft
    purged: List[str] = []
    res_dep = transition_document_version(
        proj, "adr-002", "v1", "deprecate", source_id="__shared__", actor_username="bob"
    )
    assert res_dep["new_state"] == "deprecated"

    res_arc = transition_document_version(
        proj,
        "adr-002",
        "v1",
        "archive",
        source_id="__shared__",
        actor_username="bob",
        purge_fn=lambda doc_key, version, **_: purged.append(f"{doc_key}@{version}"),
    )
    assert res_arc["new_state"] == "archived"
    assert purged == ["adr-002@v1"]

    res_rst = transition_document_version(
        proj, "adr-002", "v1", "restore", source_id="__shared__", actor_username="bob"
    )
    assert res_rst["new_state"] == "draft"
    assert res_rst["doc_status"] == "draft"
    assert res_rst["approval_status"] == "draft"

    reviews = list_document_reviews(proj, doc_key="adr-002", version="v1")
    assert len(reviews) == 1
    assert reviews[0]["decision"] == "approved"
    assert get_canonical_lifecycle_state("active", "auto_approved") == "active"
    assert verify_audit_chain(proj)["valid"] is True


# =====================================================================
# 4. Unit-Level Comments & Visibility Isolation
# =====================================================================


def test_comments_visibility_isolation_and_parent_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db(tmp_path, monkeypatch)
    proj = "proj-cmt"

    _insert_doc_version(
        proj,
        "prd-pay",
        "v1",
        status="active",
        approval_status="approved",
        created_by_username="ba_linh",
    )
    _insert_doc_version(
        proj,
        "prd-pay",
        "v2",
        status="draft",
        approval_status="draft",
        created_by_username="ba_linh",
    )

    internal_c = create_comment(
        proj,
        "prd-pay",
        "v1",
        "Internal tech debt note",
        unit_index=0,
        visibility="internal",
        author_username="dev_nam",
    )
    assert internal_c["visibility"] == "internal"

    # Client attempt to create internal comment is forced to client_visible
    client_c = create_comment(
        proj,
        "prd-pay",
        "v1",
        "Looks good from business side",
        unit_index=0,
        visibility="internal",
        author_username="client_acme",
        author_persona="client",
        is_client=True,
    )
    assert client_c["visibility"] == "client_visible"

    # Client commenting > 4000 chars fails validation
    with pytest.raises(ValidationError):
        create_comment(
            proj,
            "prd-pay",
            "v1",
            "x" * 4001,
            is_client=True,
            author_username="client_acme",
        )

    # Client cannot comment on draft doc v2
    with pytest.raises(PermissionError):
        create_comment(
            proj,
            "prd-pay",
            "v2",
            "Can I see draft?",
            is_client=True,
            author_username="client_acme",
        )

    # Client cannot reply to internal parent comment
    with pytest.raises(PermissionError):
        create_comment(
            proj,
            "prd-pay",
            "v1",
            "Trying to reply to internal",
            parent_comment_id=internal_c["id"],
            is_client=True,
            author_username="client_acme",
        )

    # Client cannot reply to comment from another doc/version or project
    other_ver_c = create_comment(
        proj, "prd-pay", "v2", "Public on v2", visibility="client_visible", author_username="pm"
    )
    with pytest.raises(ValidationError):
        create_comment(
            proj,
            "prd-pay",
            "v1",
            "Cross-version reply",
            parent_comment_id=other_ver_c["id"],
            is_client=True,
            author_username="client_acme",
        )
    other_proj_c = create_comment(
        "other-proj", "prd-pay", "v1", "Other project", visibility="client_visible"
    )
    with pytest.raises(NotFoundError):
        create_comment(
            proj,
            "prd-pay",
            "v1",
            "Cross-project reply",
            parent_comment_id=other_proj_c["id"],
            is_client=True,
            author_username="client_acme",
        )

    # Client CAN reply to client_visible parent on exact same (project_id, doc_key, version)
    reply = create_comment(
        proj,
        "prd-pay",
        "v1",
        "Follow-up question",
        parent_comment_id=client_c["id"],
        is_client=True,
        author_username="client_acme",
    )
    assert reply["parent_comment_id"] == client_c["id"]
    assert reply["visibility"] == "client_visible"

    # list_comments with client_only=True strictly hides internal comments
    all_v1 = list_comments(proj, "prd-pay", "v1")
    assert len(all_v1) == 3
    client_v1 = list_comments(proj, "prd-pay", "v1", client_only=True, visibility="internal")
    assert len(client_v1) == 2
    assert all(c["visibility"] == "client_visible" for c in client_v1)

    # resolve_comment enforces project_id isolation
    with pytest.raises(NotFoundError):
        resolve_comment("other-proj", client_c["id"], resolved=True, actor_username="pm")
    resolved = resolve_comment(proj, client_c["id"], resolved=True, actor_username="pm")
    assert resolved["status"] == "resolved"
    assert resolved["resolved_by"] == "pm"


# =====================================================================
# 5. Release Baselines, Freeze 409 & CR Scope Creep Compare
# =====================================================================


def test_baselines_freeze_immutability_and_cr_compare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db(tmp_path, monkeypatch)
    proj = "proj-bl"

    _insert_doc_version(
        proj, "srs-core", "v1", status="active", approval_status="approved", file_sha256="sha1"
    )
    _insert_doc_version(
        proj, "srs-core", "v2", status="active", approval_status="approved", file_sha256="sha2"
    )
    _insert_doc_version(
        proj, "api-v1", "v1", status="active", approval_status="approved", file_sha256="sha_api"
    )
    _insert_doc_version(
        proj, "legacy-spec", "v1", status="active", approval_status="approved", file_sha256="sha_leg"
    )
    _insert_doc_version(
        proj, "new-feat", "v1", status="active", approval_status="approved", file_sha256="sha_new"
    )

    b1 = create_baseline(
        proj,
        "v1.0.0",
        title="Release 1.0",
        items=[
            {"doc_key": "srs-core", "version": "v1"},
            {"doc_key": "api-v1", "version": "v1"},
            {"doc_key": "legacy-spec", "version": "v1"},
        ],
        actor_username="pm_huy",
    )
    assert b1["status"] == "draft"
    assert b1["item_count"] == 3
    assert is_version_in_frozen_baseline(proj, "srs-core", "v1") is False

    # Seed token blocked on freeze
    with pytest.raises(PermissionError):
        freeze_baseline(proj, "v1.0.0", actor_username="pm_huy", has_default_token=True)

    frozen_b1 = freeze_baseline(proj, "v1.0.0", readiness_score=92.5, actor_username="pm_huy")
    assert frozen_b1["status"] == "frozen"
    assert is_version_in_frozen_baseline(proj, "srs-core", "v1") is True

    # Mutating items after freeze raises 409 ConflictError
    with pytest.raises(ConflictError):
        add_baseline_item(proj, "v1.0.0", "new-feat", "v1", actor_username="pm_huy")
    with pytest.raises(ConflictError):
        remove_baseline_item(proj, "v1.0.0", "legacy-spec", actor_username="pm_huy")

    # Archiving a doc version pinned in a frozen baseline raises 409 ConflictError
    with pytest.raises(ConflictError):
        transition_document_version(proj, "srs-core", "v1", "archive", actor_username="pm_huy")

    # Create target baseline v1.1.0 with scope creep changes
    create_baseline(proj, "v1.1.0", title="Release 1.1", actor_username="pm_huy")
    add_baseline_item(proj, "v1.1.0", "srs-core", "v2", actor_username="pm_huy")
    add_baseline_item(proj, "v1.1.0", "api-v1", "v1", actor_username="pm_huy")
    add_baseline_item(proj, "v1.1.0", "new-feat", "v1", actor_username="pm_huy")
    freeze_baseline(proj, "v1.1.0", target_status="released", actor_username="pm_huy")

    all_bls = list_baselines(proj)
    assert len(all_bls) == 2
    assert get_baseline(proj, "v1.1.0")["status"] == "released"

    diff = compare_baselines(proj, "v1.0.0", "v1.1.0")
    assert [d["doc_key"] for d in diff["added_docs"]] == ["new-feat"]
    assert [d["doc_key"] for d in diff["removed_docs"]] == ["legacy-spec"]
    assert len(diff["changed_docs"]) == 1
    assert diff["changed_docs"][0]["doc_key"] == "srs-core"
    assert diff["changed_docs"][0]["from_version"] == "v1"
    assert diff["changed_docs"][0]["to_version"] == "v2"
    assert [d["doc_key"] for d in diff["unchanged_docs"]] == ["api-v1"]
    assert diff["summary"]["total_scope_changes"] == 3


# =====================================================================
# 6. Templates (Master DB __global__) & Notifications Feed
# =====================================================================


def test_templates_master_db_and_notifications_feed_client_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db(tmp_path, monkeypatch)
    proj = "proj-tpl"

    global_tpls = list_templates(proj)
    assert len(global_tpls) >= 10
    assert any(t["template_key"] == "prd" and t["is_builtin"] for t in global_tpls)
    adr_tpls = list_templates(proj, doc_role="adr")
    assert [t["template_key"] for t in adr_tpls] == ["adr"]

    # Upsert project override for 'prd' and a custom template
    custom = upsert_template(
        proj,
        "prd",
        "Custom Project PRD",
        "# {{project_name}} PRD\n## {{custom_section}}",
        target_persona="ba",
        doc_role="prd",
        actor_username="ba_linh",
    )
    assert custom["project_id"] == proj
    assert custom["variables"] == ["project_name", "custom_section"]

    merged_prd = list_templates(proj, doc_role="prd")
    assert len(merged_prd) == 1
    assert merged_prd[0]["title"] == "Custom Project PRD"

    # Never creates a tenant DB for '__global__'
    assert not tenant_manager.has_branch("__global__", "main")

    # Populate mixed internal and client-visible events for notifications feed
    _insert_doc_version(
        proj,
        "spec-feed",
        "v1",
        status="draft",
        approval_status="draft",
        created_by_username="alice",
    )
    transition_document_version(
        proj,
        "spec-feed",
        "v1",
        "submit_review",
        actor_username="alice",
        reviewers=["bob"],
    )
    create_comment(
        proj, "spec-feed", "v1", "Internal secret note", visibility="internal", author_username="alice"
    )
    transition_document_version(proj, "spec-feed", "v1", "approve", actor_username="bob")
    transition_document_version(proj, "spec-feed", "v1", "publish", actor_username="bob")
    create_comment(
        proj,
        "spec-feed",
        "v1",
        "Published for review",
        visibility="client_visible",
        author_username="client_1",
        is_client=True,
    )

    internal_feed = get_notifications_feed(proj, actor_username="bob", client_only=False)
    assert internal_feed["total"] >= 5

    client_feed = get_notifications_feed(proj, client_only=True)
    client_actions = {(it["entity_type"], it["action"]) for it in client_feed["items"]}
    assert ("document", "publish") in client_actions
    assert ("comment", "create_comment") in client_actions
    assert ("document", "submit_review") not in client_actions
    assert ("template", "upsert_template") not in client_actions
    for it in client_feed["items"]:
        if it["entity_type"] == "comment":
            assert (it.get("after_state") or {}).get("visibility") == "client_visible"


# =====================================================================
# 7. Single-DB Mode, Source Isolation & Same-Doc Superseding on Publish
# =====================================================================


def test_single_db_mode_same_doc_superseding_and_source_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db(tmp_path, monkeypatch, multi_db=False)
    proj = "proj-single"

    # Same (doc_key, version) in __default__ and __shared__ must stay isolated
    _insert_doc_version(
        proj,
        "api-spec",
        "v1",
        source_id="__default__",
        scope="source",
        doc_role="api_contract",
        status="active",
        approval_status="approved",
        created_by_username="alice",
    )
    _insert_doc_version(
        proj,
        "api-spec",
        "v1",
        source_id="__shared__",
        scope="project_shared",
        doc_role="api_contract",
        status="draft",
        approval_status="draft",
        created_by_username="alice",
    )
    _insert_doc_version(
        proj,
        "api-spec",
        "v2",
        source_id="__default__",
        scope="source",
        doc_role="api_contract",
        status="draft",
        approval_status="draft",
        created_by_username="alice",
    )

    # Pin __default__ v1 into a frozen baseline; __shared__ v1 is NOT pinned
    create_baseline(
        proj,
        "rel-1",
        items=[{"doc_key": "api-spec", "version": "v1", "source_id": "__default__"}],
        actor_username="pm",
    )
    freeze_baseline(proj, "rel-1", actor_username="pm")
    assert is_version_in_frozen_baseline(proj, "api-spec", "v1", source_id="__default__") is True
    assert is_version_in_frozen_baseline(proj, "api-spec", "v1", source_id="__shared__") is False

    # Archiving __shared__ v1 succeeds while __default__ v1 is protected
    res_shared_arc = transition_document_version(
        proj, "api-spec", "v1", "archive", source_id="__shared__", actor_username="pm"
    )
    assert res_shared_arc["new_state"] == "archived"
    with pytest.raises(ConflictError):
        transition_document_version(
            proj, "api-spec", "v1", "archive", source_id="__default__", actor_username="pm"
        )

    # Publishing __default__ v2 supersedes __default__ v1
    transition_document_version(
        proj, "api-spec", "v2", "submit_review", source_id="__default__", actor_username="alice"
    )
    transition_document_version(
        proj, "api-spec", "v2", "approve", source_id="__default__", actor_username="bob"
    )
    pub_v2 = transition_document_version(
        proj, "api-spec", "v2", "publish", source_id="__default__", actor_username="bob"
    )
    assert pub_v2["new_state"] == "active"
    assert pub_v2["superseded_versions"] == ["v1"]

    v1_after = db.fetchone(
        "SELECT status FROM document_versions "
        "WHERE project_id=? AND source_id='__default__' AND doc_key='api-spec' AND version='v1'",
        (proj,),
    )
    assert v1_after is not None and v1_after["status"] == "superseded"
    assert verify_audit_chain(proj)["valid"] is True

