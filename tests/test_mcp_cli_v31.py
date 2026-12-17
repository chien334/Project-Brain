"""Verification suite for TASK-V31-22: v3.1.0 MCP Tools & CLI Parity (AC-ROLE-03, AC-DMS-02, AC-DMS-08, AC-LEARN-04)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
for p in (str(REPO_ROOT), str(SRC_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from projectbrain.ai.mcp import (
    mcp_server,
    projectbrain_analyze_document_impact,
    projectbrain_cross_source_impact,
    projectbrain_diff_document_versions,
    projectbrain_doc_version_impact,
    projectbrain_get_document_content,
    projectbrain_get_release_readiness,
    projectbrain_get_uat_status,
    projectbrain_list_document_versions,
    projectbrain_query_learned_rules,
    projectbrain_query_rtm,
    projectbrain_rollback_document_version,
    projectbrain_submit_feedback,
    projectbrain_trace_feedback_attribution,
)
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import (
    ba_rtm,
    doc_governance,
    doc_versioning,
    learning_engine,
    qc_uat,
    v31_contracts,
)
from projectbrain.graphify_engine.v31_contracts import (
    register_audit_hook,
    register_learned_rules_provider,
    register_uat_status_provider,
)
from projectbrain.main import _CLI_VALUE_FLAGS, _get_positional_args, cli_main
from projectbrain.memory.hsg import invalidate_query_cache
from projectbrain.plugins import reset_default_registry
from projectbrain.server.routes import auth as auth_routes


@pytest.fixture
def isolated_v31_mcp_cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate Master DB, per-project DBs, blob jail, and ContextVars in tmp_path."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_multi_db = getattr(env, "multi_db_enabled", True)
    orig_require_rest_auth = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres
    orig_audit_hook = v31_contracts._audit_hook
    orig_learned_provider = v31_contracts._learned_rules_provider
    orig_uat_provider = v31_contracts._uat_status_provider

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_GRAPH_DB_PATH",
        "OM_GRAPH_DB_PATH",
        "OM_EMBED_PROVIDER",
        "PB_MULTI_DB_ENABLED",
        "OM_MULTI_DB_ENABLED",
        "PB_ROOT_BRANCH",
        "OM_ROOT_BRANCH",
        "PB_REQUIRE_REST_AUTH",
        "PB_REQUIRE_DOC_APPROVAL",
        "PB_READ_ONLY",
        "OM_READ_ONLY",
        "PB_MODE",
        "PB_DEFAULT_USER_ID",
        "OM_DEFAULT_USER_ID",
        "PB_DOC_BLOB_ROOT",
    )
    orig_os_env = {k: os.environ.get(k) for k in env_keys}

    monkeypatch.chdir(tmp_path)
    master_db_path = tmp_path / "master_v31_mcp_cli.db"

    monkeypatch.setenv("PB_DB_PATH", str(master_db_path))
    monkeypatch.setenv("OM_DB_PATH", str(master_db_path))
    monkeypatch.delenv("PB_GRAPH_DB_PATH", raising=False)
    monkeypatch.delenv("OM_GRAPH_DB_PATH", raising=False)
    monkeypatch.setenv("OM_EMBED_PROVIDER", "synthetic")
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_REQUIRE_DOC_APPROVAL", "false")
    monkeypatch.delenv("PB_ROOT_BRANCH", raising=False)
    monkeypatch.delenv("OM_ROOT_BRANCH", raising=False)
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("OM_READ_ONLY", "false")
    monkeypatch.delenv("PB_MODE", raising=False)
    monkeypatch.delenv("PB_DEFAULT_USER_ID", raising=False)
    monkeypatch.delenv("OM_DEFAULT_USER_ID", raising=False)
    monkeypatch.setenv("PB_DOC_BLOB_ROOT", str(tmp_path / "doc_blobs"))

    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_db_path}")
    monkeypatch.setattr(env, "db_path", str(master_db_path))
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "root_branch", "main")
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", False)

    tenant_manager.reset()
    reset_default_registry()
    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    tenant_manager.bind_master_db(db)
    tenant_manager.ensure_master_catalog()
    register_audit_hook(doc_governance.audit_hook)
    register_learned_rules_provider(learning_engine.learned_rules_provider)
    register_uat_status_provider(qc_uat.uat_status_provider)
    invalidate_query_cache()

    try:
        yield {"tmp_path": tmp_path, "master_db_path": master_db_path}
    finally:
        tenant_manager.reset()
        reset_default_registry()
        register_audit_hook(orig_audit_hook)
        register_learned_rules_provider(orig_learned_provider)
        register_uat_status_provider(orig_uat_provider)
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
        env.require_rest_auth = orig_require_rest_auth
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None

        for key, prev_val in orig_os_env.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val

        invalidate_query_cache()


async def _seed_v31_workspace(project_id: str = "acme/v31-parity") -> Dict[str, Any]:
    """Seed multi-source docs (v1, v2), OpenAPI spec, requirement, UAT cycle, and M8 rule."""
    tenant_manager.register_project_source(
        project_id=project_id,
        source_id="backend-api",
        display_name="Backend API",
        source_type="service",
        tech_stack=["python", "fastapi"],
        current_version="1.0.0",
    )
    tenant_manager.register_project_source(
        project_id=project_id,
        source_id="web-frontend",
        display_name="Web Frontend",
        source_type="web",
        tech_stack=["typescript", "react"],
        current_version="1.0.0",
    )
    tenant_manager.upsert_cross_source_relation(
        project_id=project_id,
        src_source_id="web-frontend",
        dst_source_id="backend-api",
        relation_type="calls_api",
        contract_key="GET:/v1/orders",
        contract_metadata={"endpoint": "/v1/orders"},
        status="pinned",
    )

    # Same doc_key in two different sources to verify strict source_id isolation
    v1_md = (
        "# Orders API Spec\n\n"
        "## Authentication\n"
        "All requests require a Bearer token.\n\n"
        "## GET /v1/orders\n"
        "Returns paginated list of orders.\n"
    )
    v2_md = (
        "# Orders API Spec\n\n"
        "## Authentication\n"
        "All requests require a Bearer token.\n\n"
        "## GET /v1/orders\n"
        "Returns paginated list of orders with cursor pagination and status filter.\n\n"
        "## POST /v1/orders\n"
        "Creates a new order and emits order.created event.\n"
    )
    be_v1 = await doc_versioning.ingest_document_versioned(
        filename="orders_spec.md",
        file_bytes=v1_md.encode("utf-8"),
        project_id=project_id,
        branch="main",
        source_id="backend-api",
        doc_key="orders_spec",
        doc_version="v1",
        doc_role="spec",
        title="Orders API Spec v1",
    )
    be_v2 = await doc_versioning.ingest_document_versioned(
        filename="orders_spec.md",
        file_bytes=v2_md.encode("utf-8"),
        project_id=project_id,
        branch="main",
        source_id="backend-api",
        doc_key="orders_spec",
        doc_version="v2",
        base_version="v1",
        doc_role="spec",
        title="Orders API Spec v2",
    )

    # Same doc_key in __shared__ with v1 only
    shared_v1 = await doc_versioning.ingest_document_versioned(
        filename="orders_spec.md",
        file_bytes="# Shared Orders Overview\nShared contract baseline.\n".encode("utf-8"),
        project_id=project_id,
        branch="main",
        scope="project_shared",
        doc_key="orders_spec",
        doc_version="v1",
        doc_role="architecture",
        title="Shared Orders Overview",
    )

    # Draft doc (should be hidden from portal:only client)
    draft_doc = await doc_versioning.ingest_document_versioned(
        filename="internal_secrets.md",
        file_bytes="# Internal Draft\nConfidential draft notes.\n".encode("utf-8"),
        project_id=project_id,
        branch="main",
        source_id="backend-api",
        doc_key="internal_draft",
        doc_version="v1",
        initial_status="draft",
    )

    # OpenAPI doc v1 -> v2 with breaking change (deleted endpoint)
    openapi_v1 = (
        "openapi: 3.0.3\n"
        "info:\n  title: Orders\n  version: 1.0.0\n"
        "paths:\n"
        "  /v1/orders:\n"
        "    get:\n"
        "      responses:\n        '200':\n          description: OK\n"
        "  /v1/legacy-orders:\n"
        "    delete:\n"
        "      responses:\n        '204':\n          description: Deleted\n"
    )
    openapi_v2 = (
        "openapi: 3.0.3\n"
        "info:\n  title: Orders\n  version: 2.0.0\n"
        "paths:\n"
        "  /v1/orders:\n"
        "    get:\n"
        "      parameters:\n"
        "        - name: tenant_id\n"
        "          in: query\n"
        "          required: true\n"
        "          schema:\n            type: string\n"
        "      responses:\n        '200':\n          description: OK\n"
    )
    await doc_versioning.ingest_document_versioned(
        filename="orders_openapi.yaml",
        file_bytes=openapi_v1.encode("utf-8"),
        project_id=project_id,
        branch="main",
        source_id="backend-api",
        doc_key="orders_openapi",
        doc_version="v1",
        doc_role="api_contract",
    )
    await doc_versioning.ingest_document_versioned(
        filename="orders_openapi.yaml",
        file_bytes=openapi_v2.encode("utf-8"),
        project_id=project_id,
        branch="main",
        source_id="backend-api",
        doc_key="orders_openapi",
        doc_version="v2",
        base_version="v1",
        doc_role="api_contract",
    )

    # BA Requirement anchored to orders_spec@v1 (so v2 shows drift / impact)
    req = ba_rtm.create_requirement(
        project_id=project_id,
        branch="main",
        req_code="REQ-ORD-001",
        title="Paginated Orders Listing",
        description="GET /v1/orders must return paginated orders.",
        gherkin_ac="Given authenticated user\nWhen GET /v1/orders is called\nThen return 200 OK",
        priority="P0",
        status="approved",
        source_id="backend-api",
        doc_key="orders_spec",
        doc_version="v1",
        unit_index=1,
        unit_sha256="stale_sha_from_v1",
        actor_username="ba_linh",
    )
    ba_rtm.link_requirement(
        project_id=project_id,
        req_id=req["id"],
        target_type="code_symbol",
        target_source_id="backend-api",
        target_ref="get_orders",
    )

    # UAT Cycle & Execution
    cycle = qc_uat.create_uat_cycle(
        project_id=project_id,
        name="Release v1.0 UAT",
        cycle_type="uat",
        branch="main",
        release_tag="v1.0.0",
        actor_username="qc_mai",
    )
    execution = qc_uat.add_uat_execution(
        project_id=project_id,
        cycle_id=cycle["id"],
        title="Verify GET /v1/orders pagination",
        requirement_id=req["id"],
        priority="P0",
        status="pass",
        executed_by="qc_mai",
    )

    # M8 Feedback + Approved Learned Rule
    fb = learning_engine.submit_feedback(
        project_id=project_id,
        source_surface="pm_search",
        feedback_type="domain_rule",
        user_correction_text="Cursor pagination is mandatory for GET /v1/orders in v2.",
        submitted_by_username="ba_linh",
        submitted_by_persona="ba",
        submitted_by_role="collaborator",
        doc_key="orders_spec",
        doc_version="v2",
        requirement_id=req["id"],
        query_text="orders pagination rule",
        responsible_owner="dev_nam",
        visibility="client_visible",
    )
    rev = await learning_engine.review_feedback(
        project_id=project_id,
        feedback_id=fb["id"],
        decision="approve",
        reviewer_username="pm_huy",
        reviewer_role="admin",
        reviewer_persona="pm",
        trigger_pattern="orders pagination",
        verified_correction="Always enforce cursor pagination for GET /v1/orders in v2.",
        target_doc_key="orders_spec",
        responsible_owner="dev_nam",
        visibility="client_visible",
    )

    fb_internal = learning_engine.submit_feedback(
        project_id=project_id,
        source_surface="ai_oracle",
        feedback_type="wrong_fact",
        user_correction_text="Internal debug port 9091 must never be exposed externally.",
        submitted_by_username="dev_nam",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
        doc_key="orders_spec",
        query_text="debug port internal",
        responsible_owner="dev_nam",
        visibility="internal",
    )
    await learning_engine.review_feedback(
        project_id=project_id,
        feedback_id=fb_internal["id"],
        decision="approve",
        reviewer_username="pm_huy",
        reviewer_role="admin",
        reviewer_persona="pm",
        trigger_pattern="debug port",
        verified_correction="Internal debug port 9091 is strictly internal.",
        target_doc_key="orders_spec",
        responsible_owner="dev_nam",
        visibility="internal",
    )

    return {
        "project_id": project_id,
        "be_v1": be_v1,
        "be_v2": be_v2,
        "shared_v1": shared_v1,
        "draft_doc": draft_doc,
        "req": req,
        "cycle": cycle,
        "execution": execution,
        "feedback": fb,
        "rule": rev["rule"],
    }


@pytest.mark.asyncio
async def test_v31_mcp_tool_annotations_and_registration(
    isolated_v31_mcp_cli_env: Dict[str, Any],
):
    """Verify all 9 new + 2 updated v3.1 MCP tools are registered with explicit ToolAnnotations."""
    tools_by_name = {t.name: t for t in mcp_server._tool_manager.list_tools()}
    expected_annotations = {
        "projectbrain_list_document_versions": True,
        "projectbrain_diff_document_versions": True,
        "projectbrain_cross_source_impact": True,
        "projectbrain_get_document_content": True,
        "projectbrain_rollback_document_version": False,
        "projectbrain_doc_version_impact": True,
        "projectbrain_analyze_document_impact": True,
        "projectbrain_query_rtm": True,
        "projectbrain_get_release_readiness": True,
        "projectbrain_get_uat_status": True,
        "projectbrain_submit_feedback": False,
        "projectbrain_query_learned_rules": True,
        "projectbrain_trace_feedback_attribution": True,
    }
    for tool_name, expected_ro in expected_annotations.items():
        assert tool_name in tools_by_name, f"Missing FastMCP tool: {tool_name}"
        ann = getattr(tools_by_name[tool_name], "annotations", None)
        assert ann is not None, f"Missing ToolAnnotations on {tool_name}"
        assert getattr(ann, "readOnlyHint", None) is expected_ro


@pytest.mark.asyncio
async def test_v31_mcp_tools_end_to_end_and_source_scoping(
    isolated_v31_mcp_cli_env: Dict[str, Any],
):
    """Exercise all updated and new v3.1 MCP tools in local mode."""
    seeded = await _seed_v31_workspace()
    project_id = seeded["project_id"]

    # 1. projectbrain_list_document_versions with source_id and composite tenant spec
    be_vers = json.loads(
        await projectbrain_list_document_versions(
            doc_key="orders_spec",
            project_id=project_id,
            branch="main",
            source_id="backend-api",
        )
    )
    assert be_vers["source_id"] == "backend-api"
    assert {v["version"] for v in be_vers["versions"]} == {"v1", "v2"}

    shared_vers = json.loads(
        await projectbrain_list_document_versions(
            doc_key="orders_spec",
            project_id=f"{project_id}@__shared__:main",
        )
    )
    assert shared_vers["source_id"] == "__shared__"
    assert [v["version"] for v in shared_vers["versions"]] == ["v1"]

    # 2. projectbrain_diff_document_versions with source_id + content + line diff
    diff_data = json.loads(
        await projectbrain_diff_document_versions(
            doc_key="orders_spec",
            from_version="v1",
            to_version="v2",
            project_id=project_id,
            branch="main",
            source_id="backend-api",
            include_content=True,
            include_line_diff=True,
        )
    )
    assert diff_data["from_source_id"] == "backend-api"
    assert diff_data["to_source_id"] == "backend-api"
    assert diff_data["summary"]["modified"] >= 1 or diff_data["summary"]["added"] >= 1
    assert any("unified_diff" in item for item in (diff_data["modified"] + diff_data["added"]))

    # 3. projectbrain_get_document_content (paginated)
    content_data = json.loads(
        await projectbrain_get_document_content(
            doc_key="orders_spec",
            version="v2",
            project_id=project_id,
            branch="main",
            source_id="backend-api",
            unit_offset=0,
            unit_limit=2,
            format="both",
        )
    )
    assert content_data["doc_key"] == "orders_spec"
    assert content_data["version"] == "v2"
    assert content_data["source_id"] == "backend-api"
    assert len(content_data["units"]) <= 2
    assert "Orders API Spec" in content_data["markdown_content"]

    # 4. projectbrain_doc_version_impact (& alias)
    impact_data = json.loads(
        await projectbrain_doc_version_impact(
            doc_key="orders_openapi",
            from_version="v1",
            to_version="v2",
            project_id=project_id,
            branch="main",
            source_id="backend-api",
        )
    )
    assert impact_data["doc_key"] == "orders_openapi"
    assert impact_data["openapi_diff"]["is_openapi"] is True
    assert len(impact_data["openapi_diff"]["breaking_changes"]) >= 1
    alias_data = json.loads(
        await projectbrain_analyze_document_impact(
            doc_key="orders_spec",
            from_version="v1",
            to_version="v2",
            project_id=project_id,
            branch="main",
            source_id="backend-api",
        )
    )
    assert any(r.get("req_code") == "REQ-ORD-001" for r in alias_data["impacted_requirements"])

    # 5. projectbrain_cross_source_impact (delegates to tenant_manager.analyze_cross_source_impact)
    cs_impact = json.loads(
        await projectbrain_cross_source_impact(
            project_id=project_id,
            target="/v1/orders",
            source_id="web-frontend",
            branch="main",
        )
    )
    assert cs_impact["status"] == "ok"
    assert "backend-api" in cs_impact["affected_sources"]
    assert "intra_source_impact" in cs_impact

    # 6. projectbrain_query_rtm
    rtm_data = json.loads(
        await projectbrain_query_rtm(project_id=project_id, branch="main", filter_mode="all")
    )
    assert rtm_data["summary"]["total"] == 1
    assert rtm_data["rows"][0]["req_code"] == "REQ-ORD-001"
    assert rtm_data["rows"][0]["uat_status"] == "pass"

    # 7. projectbrain_get_uat_status
    uat_data = json.loads(
        await projectbrain_get_uat_status(
            project_id=project_id,
            release_tag="v1.0.0",
            branch="main",
            cycle_id=seeded["cycle"]["id"],
        )
    )
    assert uat_data["status"] == "ok"
    assert uat_data["passed_count"] == 1
    assert len(uat_data["cycles"]) == 1
    assert len(uat_data["executions"]) == 1

    # 8. projectbrain_get_release_readiness
    rel_data = json.loads(
        await projectbrain_get_release_readiness(
            project_id=project_id,
            release_tag="v1.0.0",
            branch="main",
        )
    )
    assert "verdict" in rel_data
    assert 0.0 <= float(rel_data["score"]) <= 100.0
    assert rel_data["uat_metrics"]["p0_pass_rate"] == 100.0

    # 9. projectbrain_submit_feedback
    fb_res = json.loads(
        await projectbrain_submit_feedback(
            user_correction_text="Include rate limit headers on 429 responses.",
            project_id=project_id,
            feedback_type="missing_context",
            source_surface="mcp_tool",
            doc_key="orders_spec",
            doc_version="v2",
            responsible_owner="dev_nam",
        )
    )
    assert fb_res["status"] == "ok"
    assert fb_res["feedback"]["status"] == "pending_review"

    # 10. projectbrain_query_learned_rules
    rules_res = json.loads(
        await projectbrain_query_learned_rules(
            project_id=project_id,
            query="pagination",
            status="active",
        )
    )
    assert rules_res["status"] == "ok"
    assert rules_res["count"] == 1
    assert rules_res["rules"][0]["rule_code"] == "LR-001"

    # 11. projectbrain_trace_feedback_attribution
    attr_res = json.loads(
        await projectbrain_trace_feedback_attribution(
            project_id=project_id,
            rule_code="LR-001",
        )
    )
    assert attr_res["status"] == "ok"
    assert attr_res["count"] == 1
    assert attr_res["attribution"][0]["contributed_by_username"] == "ba_linh"
    assert attr_res["attribution"][0]["approved_by_username"] == "pm_huy"
    assert attr_res["attribution"][0]["responsible_owner"] == "dev_nam"

    # 12. projectbrain_rollback_document_version (non-destructive v1 -> v3, 0 OCR)
    rb_res = json.loads(
        await projectbrain_rollback_document_version(
            doc_key="orders_spec",
            target_version="v1",
            project_id=project_id,
            branch="main",
            source_id="backend-api",
            reason="Restore v1 contract",
        )
    )
    assert rb_res["new_version"] == "v3"
    assert rb_res["rollback_from_version"] == "v1"
    assert rb_res["ocr_calls"] == 0


@pytest.mark.asyncio
async def test_v31_mcp_auth_context_enforcement(
    isolated_v31_mcp_cli_env: Dict[str, Any],
):
    """Enforce allowed_projects and portal:only restrictions when ContextVars are set."""
    seeded = await _seed_v31_workspace()
    project_id = seeded["project_id"]

    # A. Project scope denial via allowed_projects ContextVar
    t_user = auth_routes.request_username_ctx.set("scoped_dev")
    t_role = auth_routes.request_role_ctx.set("collaborator")
    t_pers = auth_routes.request_persona_ctx.set("developer")
    t_caps = auth_routes.request_capabilities_ctx.set(("doc:write",))
    t_proj = auth_routes.request_allowed_projects_ctx.set("other-project")
    try:
        denied_msg = await projectbrain_get_document_content(
            doc_key="orders_spec",
            version="v2",
            project_id=project_id,
            source_id="backend-api",
        )
        assert "Permission denied" in denied_msg
        denied_rtm = await projectbrain_query_rtm(project_id=project_id)
        assert "Permission denied" in denied_rtm
    finally:
        auth_routes.request_allowed_projects_ctx.reset(t_proj)
        auth_routes.request_capabilities_ctx.reset(t_caps)
        auth_routes.request_persona_ctx.reset(t_pers)
        auth_routes.request_role_ctx.reset(t_role)
        auth_routes.request_username_ctx.reset(t_user)

    # B. Client portal:only least-privilege enforcement
    t_user = auth_routes.request_username_ctx.set("client_exec")
    t_role = auth_routes.request_role_ctx.set("reader")
    t_pers = auth_routes.request_persona_ctx.set("client")
    t_caps = auth_routes.request_capabilities_ctx.set(
        ("portal:only", "doc:read_approved", "learning:submit_feedback")
    )
    t_proj = auth_routes.request_allowed_projects_ctx.set(project_id)
    try:
        # Draft doc blocked
        draft_denied = await projectbrain_get_document_content(
            doc_key="internal_draft",
            version="v1",
            project_id=project_id,
            source_id="backend-api",
        )
        assert "not an approved active version" in draft_denied or "Permission denied" in draft_denied

        # Approved doc allowed
        ok_content = json.loads(
            await projectbrain_get_document_content(
                doc_key="orders_spec",
                version="v2",
                project_id=project_id,
                source_id="backend-api",
            )
        )
        assert ok_content["version"] == "v2"

        # Internal-only tools denied for portal:only
        for denied_call in (
            await projectbrain_doc_version_impact(
                doc_key="orders_spec", from_version="v1", to_version="v2", project_id=project_id
            ),
            await projectbrain_query_rtm(project_id=project_id),
            await projectbrain_get_release_readiness(project_id=project_id),
            await projectbrain_get_uat_status(project_id=project_id),
            await projectbrain_trace_feedback_attribution(project_id=project_id),
            await projectbrain_rollback_document_version(
                doc_key="orders_spec", target_version="v1", project_id=project_id
            ),
        ):
            assert "Permission denied" in denied_call

        # Learned rules filtered strictly to client_visible
        client_rules = json.loads(
            await projectbrain_query_learned_rules(project_id=project_id, status="all")
        )
        assert all(r["visibility"] == "client_visible" for r in client_rules["rules"])
        assert all(r["rule_code"] != "LR-002" for r in client_rules["rules"])

        # Client feedback allowed, forces visibility='client_visible' and strips internal IDs
        client_fb = json.loads(
            await projectbrain_submit_feedback(
                user_correction_text="Client portal note about pagination.",
                project_id=project_id,
                requirement_id=seeded["req"]["id"],
                source_memory_ids=["mem_secret_1"],
                visibility="internal",
            )
        )
        assert client_fb["feedback"]["visibility"] == "client_visible"
        assert client_fb["feedback"]["requirement_id"] is None
        assert client_fb["feedback"]["source_memory_ids"] == []
    finally:
        auth_routes.request_allowed_projects_ctx.reset(t_proj)
        auth_routes.request_capabilities_ctx.reset(t_caps)
        auth_routes.request_persona_ctx.reset(t_pers)
        auth_routes.request_role_ctx.reset(t_role)
        auth_routes.request_username_ctx.reset(t_user)


@pytest.mark.asyncio
async def test_v31_cli_all_10_subcommands_parsing_and_execution(
    isolated_v31_mcp_cli_env: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Test argument parsing and execution for all 10 new v3.1 CLI commands."""
    seeded = await _seed_v31_workspace()
    project_id = seeded["project_id"]
    tmp_path = isolated_v31_mcp_cli_env["tmp_path"]

    # Verify new flags are registered in _CLI_VALUE_FLAGS
    pos = _get_positional_args(
        [project_id, "--status", "active", "--source-id", "backend-api", "--doc-role", "spec", "--json"],
        _CLI_VALUE_FLAGS,
    )
    assert pos == [project_id]

    def _run_cli(*args: str) -> str:
        monkeypatch.setattr(sys, "argv", ["projectbrain", *args])
        cli_main()
        return capsys.readouterr().out

    # 1. list-docs (--json & human-readable)
    out_json = json.loads(_run_cli("list-docs", project_id, "--source-id", "backend-api", "--json"))
    assert out_json["total"] >= 2
    out_human = _run_cli("list-docs", project_id, "--source-id", "backend-api")
    assert "orders_spec" in out_human

    # 2. doc-versions
    vers_json = json.loads(_run_cli("doc-versions", project_id, "orders_spec", "--source-id", "backend-api", "--json"))
    assert {v["version"] for v in vers_json["versions"]} == {"v1", "v2"}

    # 3. doc-diff
    diff_json = json.loads(
        _run_cli(
            "doc-diff",
            project_id,
            "orders_spec",
            "v1",
            "v2",
            "--source-id",
            "backend-api",
            "--include-content",
            "--line-diff",
            "--json",
        )
    )
    assert diff_json["from_version"] == "v1"
    assert diff_json["to_version"] == "v2"

    # 4. doc-export (md & docx)
    md_out = tmp_path / "exports" / "orders_v2.md"
    exp_md = json.loads(
        _run_cli(
            "doc-export",
            project_id,
            "orders_spec",
            "v2",
            "--source-id",
            "backend-api",
            "--format",
            "md",
            "--output",
            str(md_out),
            "--json",
        )
    )
    assert exp_md["bytes"] > 0
    assert md_out.is_file()
    assert "Orders API Spec" in md_out.read_text(encoding="utf-8")

    docx_out = tmp_path / "exports" / "orders_v2.docx"
    exp_docx = json.loads(
        _run_cli(
            "doc-export",
            project_id,
            "orders_spec",
            "v2",
            "--source-id",
            "backend-api",
            "--format",
            "docx",
            "--output",
            str(docx_out),
            "--json",
        )
    )
    assert exp_docx["bytes"] > 0
    assert docx_out.is_file()
    assert docx_out.read_bytes().startswith(b"PK\x03\x04")

    # 5. doc-rollback
    rb_json = json.loads(
        _run_cli(
            "doc-rollback",
            project_id,
            "orders_spec",
            "v1",
            "--source-id",
            "backend-api",
            "--reason",
            "CLI rollback test",
            "--json",
        )
    )
    assert rb_json["new_version"] == "v3"
    assert rb_json["ocr_calls"] == 0

    # 6. sync-docs
    sync_dir = tmp_path / "sync_bundle"
    sync_dir.mkdir(parents=True, exist_ok=True)
    (sync_dir / "guide.md").write_text("# Developer Guide\nUse sync-docs for batch upload.\n", encoding="utf-8")
    (sync_dir / "runbook.md").write_text("# Runbook\nRestart worker safely.\n", encoding="utf-8")
    sync_res1 = json.loads(
        _run_cli(
            "sync-docs",
            project_id,
            str(sync_dir),
            "--source-id",
            "backend-api",
            "--doc-role",
            "runbook",
            "--json",
        )
    )
    assert len(sync_res1["uploaded"]) == 2
    assert sync_res1["errors"] == []

    # Second sync skips unchanged files
    sync_res2 = json.loads(
        _run_cli(
            "sync-docs",
            project_id,
            str(sync_dir),
            "--source-id",
            "backend-api",
            "--json",
        )
    )
    assert len(sync_res2["skipped_unchanged"]) == 2

    # 7. release-readiness
    rr_json = json.loads(
        _run_cli("release-readiness", project_id, "--release-tag", "v1.0.0", "--json")
    )
    assert "verdict" in rr_json
    assert "score" in rr_json
    rr_human = _run_cli("release-readiness", project_id, "--release-tag", "v1.0.0")
    assert "Release Readiness" in rr_human

    # 8. feedback-list
    fb_json = json.loads(
        _run_cli("feedback-list", project_id, "--doc-key", "orders_spec", "--json")
    )
    assert fb_json["count"] >= 2

    # 9. learning-rules (note: doc-rollback on orders_spec marked LR-001 as needs_revalidation!)
    lr_reval = json.loads(
        _run_cli("learning-rules", project_id, "--status", "needs_revalidation", "-q", "pagination", "--json")
    )
    assert lr_reval["count"] == 1
    assert lr_reval["rules"][0]["rule_code"] == "LR-001"

    lr_all = json.loads(
        _run_cli("learning-rules", project_id, "--status", "all", "--json")
    )
    assert lr_all["count"] == 2

    # 10. learning-attribution (json, csv, xlsx)
    attr_json = json.loads(
        _run_cli("learning-attribution", project_id, "--rule-code", "LR-001", "--json")
    )
    assert attr_json["count"] == 1
    assert attr_json["attribution"][0]["approved_by_username"] == "pm_huy"

    csv_out = tmp_path / "exports" / "attribution.csv"
    attr_csv = json.loads(
        _run_cli(
            "learning-attribution",
            project_id,
            "--format",
            "csv",
            "--output",
            str(csv_out),
            "--json",
        )
    )
    assert attr_csv["bytes"] > 0
    assert "LR-001" in csv_out.read_text(encoding="utf-8")

    xlsx_out = tmp_path / "exports" / "attribution.xlsx"
    attr_xlsx = json.loads(
        _run_cli(
            "learning-attribution",
            project_id,
            "--format",
            "xlsx",
            "--output",
            str(xlsx_out),
            "--json",
        )
    )
    assert attr_xlsx["bytes"] > 0
    assert xlsx_out.is_file()
    assert xlsx_out.read_bytes().startswith(b"PK\x03\x04")
