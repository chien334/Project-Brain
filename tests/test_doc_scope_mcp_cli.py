"""Verification suite for M9: doc-acl-working-sets MCP & CLI Parity."""

from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
for p in (str(REPO_ROOT), str(SRC_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from projectbrain.ai import mcp as pb_mcp
from projectbrain.ai.mcp import (
    mcp_server,
    projectbrain_discover_documents,
    projectbrain_hybrid_query,
    projectbrain_list_working_sets,
    projectbrain_manage_working_set,
    projectbrain_query,
)
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import (
    doc_governance,
    doc_scope_engine,
    doc_versioning,
    v31_contracts,
)
from projectbrain.graphify_engine.v31_contracts import register_audit_hook
from projectbrain.main import _CLI_VALUE_FLAGS, _get_positional_args, cli_main
from projectbrain.memory.hsg import add_hsg_memory, invalidate_query_cache
from projectbrain.plugins import reset_default_registry
from projectbrain.server.routes import auth as auth_routes


@pytest.fixture
def isolated_m9_mcp_cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate Master DB, per-project DBs, blob jail, and auth ContextVars in tmp_path."""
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
        "PB_USER_NAME",
        "OM_USER_NAME",
    )
    orig_os_env = {k: os.environ.get(k) for k in env_keys}

    monkeypatch.chdir(tmp_path)
    master_db_path = tmp_path / "master_m9_mcp_cli.db"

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
    monkeypatch.setenv("PB_USER_NAME", "dev_alice")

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
    invalidate_query_cache()

    try:
        yield {"tmp_path": tmp_path, "master_db_path": master_db_path}
    finally:
        tenant_manager.reset()
        reset_default_registry()
        register_audit_hook(orig_audit_hook)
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


@contextmanager
def _auth_context(
    *,
    username: str,
    role: str = "collaborator",
    persona: str = "developer",
    capabilities: Optional[tuple] = None,
    allowed_projects: str = "*",
) -> Iterator[None]:
    t_user = auth_routes.request_username_ctx.set(username)
    t_role = auth_routes.request_role_ctx.set(role)
    t_pers = auth_routes.request_persona_ctx.set(persona)
    t_caps = auth_routes.request_capabilities_ctx.set(
        capabilities if capabilities is not None else ("doc:write",)
    )
    t_proj = auth_routes.request_allowed_projects_ctx.set(allowed_projects)
    try:
        yield
    finally:
        auth_routes.request_allowed_projects_ctx.reset(t_proj)
        auth_routes.request_capabilities_ctx.reset(t_caps)
        auth_routes.request_persona_ctx.reset(t_pers)
        auth_routes.request_role_ctx.reset(t_role)
        auth_routes.request_username_ctx.reset(t_user)


async def _seed_m9_workspace(project_id: str = "acme/m9-parity") -> Dict[str, Any]:
    """Seed documents across folders/roles/approval states plus HSG memories."""
    await doc_versioning.ingest_document_versioned(
        filename="payments_refund_spec.md",
        file_bytes=(
            "# Payments Refund Spec\n\n"
            "## Refund Webhook Retry\n"
            "Webhook retries use exponential backoff for idempotent refund processing.\n"
        ).encode("utf-8"),
        project_id=project_id,
        branch="main",
        doc_key="payments_refund_spec",
        doc_version="v1",
        doc_role="spec",
        folder_path="/specs/payments",
        title="Payments Refund Spec",
        initial_status="approved",
    )
    await doc_versioning.ingest_document_versioned(
        filename="hr_payroll_runbook.md",
        file_bytes=(
            "# HR Payroll Runbook\n\n"
            "## Confidential Compensation\n"
            "Internal payroll reconciliation and refund adjustments for staff.\n"
        ).encode("utf-8"),
        project_id=project_id,
        branch="main",
        doc_key="hr_payroll_runbook",
        doc_version="v1",
        doc_role="runbook",
        folder_path="/internal/hr",
        title="HR Payroll Runbook",
        initial_status="approved",
    )
    await doc_versioning.ingest_document_versioned(
        filename="checkout_draft.md",
        file_bytes=(
            "# Checkout Draft Notes\n\n"
            "## Experimental Refund Flow\n"
            "Unapproved draft refund note for internal engineering only.\n"
        ).encode("utf-8"),
        project_id=project_id,
        branch="main",
        doc_key="checkout_draft",
        doc_version="v1",
        doc_role="spec",
        folder_path="/specs/checkout",
        title="Checkout Draft Notes",
        initial_status="approved",
    )
    with tenant_manager.tenant_context(project_id, "main") if hasattr(tenant_manager, "tenant_context") else __import__("contextlib").nullcontext():
        pass
    from projectbrain.core.tenant_manager import tenant_context
    with tenant_context(project_id, "main"):
        db.execute(
            "UPDATE document_versions SET approval_status = 'draft' WHERE project_id = ? AND doc_key = ?",
            (project_id, "checkout_draft"),
        )
        db.commit()

    mem_uid = f"{project_id}:main"
    await add_hsg_memory(
        "Payments refund webhook uses exponential backoff and idempotency keys.",
        user_id=mem_uid,
        metadata={"doc_key": "payments_refund_spec"},
    )
    await add_hsg_memory(
        "Confidential HR payroll refund compensation adjustment ledger.",
        user_id=mem_uid,
        metadata={"doc_key": "hr_payroll_runbook"},
    )
    await add_hsg_memory(
        "Experimental checkout draft refund retry note.",
        user_id=mem_uid,
        metadata={"doc_key": "checkout_draft"},
    )
    invalidate_query_cache()
    return {"project_id": project_id, "mem_uid": mem_uid}


def _parse_mcp_query_output(raw: str) -> Dict[str, Any]:
    """Extract JSON object from `projectbrain_query`'s summary + JSON response."""
    idx = raw.find("{")
    assert idx >= 0, f"Expected JSON body in projectbrain_query output, got: {raw}"
    return json.loads(raw[idx:])


@pytest.mark.asyncio
async def test_m9_mcp_tool_annotations_and_registration(
    isolated_m9_mcp_cli_env: Dict[str, Any],
):
    """Verify M9 MCP tools and updated query tools have explicit ToolAnnotations."""
    tools_by_name = {t.name: t for t in mcp_server._tool_manager.list_tools()}
    expected_annotations = {
        "projectbrain_query": True,
        "projectbrain_hybrid_query": True,
        "projectbrain_discover_documents": True,
        "projectbrain_list_working_sets": True,
        "projectbrain_manage_working_set": False,
    }
    for tool_name, expected_ro in expected_annotations.items():
        assert tool_name in tools_by_name, f"Missing FastMCP tool: {tool_name}"
        ann = getattr(tools_by_name[tool_name], "annotations", None)
        assert ann is not None, f"Missing ToolAnnotations on {tool_name}"
        assert getattr(ann, "readOnlyHint", None) is expected_ro


@pytest.mark.asyncio
async def test_m9_mcp_discover_and_working_set_lifecycle(
    isolated_m9_mcp_cli_env: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    """Exercise projectbrain_discover_documents, projectbrain_list_working_sets, and projectbrain_manage_working_set."""
    seeded = await _seed_m9_workspace()
    project_id = seeded["project_id"]

    # Deny hr_payroll_runbook for dev_alice
    doc_scope_engine.grant_document_access(
        project_id,
        subject_type="username",
        subject_value="dev_alice",
        target_type="doc_key",
        target_value="hr_payroll_runbook",
        effect="deny",
    )

    with _auth_context(username="dev_alice", role="collaborator", persona="developer"):
        # 1. projectbrain_discover_documents excludes denied hr_payroll_runbook
        disc = json.loads(
            await projectbrain_discover_documents(
                query="refund",
                project_id=project_id,
                top_k=10,
            )
        )
        assert disc["status"] == "ok"
        cand_keys = [c["doc_key"] for c in disc["candidates"]]
        assert "payments_refund_spec" in cand_keys
        assert "hr_payroll_runbook" not in cand_keys

        # Filter by folder_prefix & doc_role
        disc_folder = json.loads(
            await projectbrain_discover_documents(
                query="refund",
                project_id=project_id,
                doc_role="spec",
                folder_prefix="/specs/payments",
                top_k=5,
            )
        )
        assert [c["doc_key"] for c in disc_folder["candidates"]] == ["payments_refund_spec"]

        # 2. projectbrain_manage_working_set: create (with ACL rejection on denied doc)
        denied_create = await projectbrain_manage_working_set(
            action="create",
            project_id=project_id,
            name="Bad Set",
            doc_keys=["hr_payroll_runbook"],
        )
        assert "Error" in denied_create

        created = json.loads(
            await projectbrain_manage_working_set(
                action="create",
                project_id=project_id,
                name="Payments Focus",
                doc_keys=["payments_refund_spec", "checkout_draft"],
                description="Active payment docs",
                activate=True,
                is_shared=True,
            )
        )
        assert created["status"] == "ok"
        ws_id = created["working_set"]["id"]
        assert created["working_set"]["is_active"] is True
        assert created["working_set"]["is_shared"] is True
        assert set(created["working_set"]["doc_keys"]) == {"payments_refund_spec", "checkout_draft"}

        # 3. projectbrain_list_working_sets
        listed = json.loads(
            await projectbrain_list_working_sets(project_id=project_id, include_shared=True)
        )
        assert listed["count"] == 1
        assert listed["active_working_set_id"] == ws_id

        # 4. update working set
        updated = json.loads(
            await projectbrain_manage_working_set(
                action="update",
                project_id=project_id,
                working_set_id=ws_id,
                name="Payments Focus Updated",
                doc_keys=["payments_refund_spec"],
                is_shared=True,
            )
        )
        assert updated["working_set"]["name"] == "Payments Focus Updated"
        assert updated["working_set"]["doc_keys"] == ["payments_refund_spec"]

        # 5. deactivate & activate
        deact = json.loads(
            await projectbrain_manage_working_set(
                action="deactivate",
                project_id=project_id,
                working_set_id=ws_id,
            )
        )
        assert deact["deactivated"] is True
        assert deact["deactivated_count"] == 1

        react = json.loads(
            await projectbrain_manage_working_set(
                action="activate",
                project_id=project_id,
                working_set_id=ws_id,
            )
        )
        assert react["working_set"]["is_active"] is True

    # Shared working set visible to dev_bob with include_shared=True, hidden with include_shared=False
    with _auth_context(username="dev_bob", role="collaborator", persona="developer"):
        bob_shared = json.loads(
            await projectbrain_list_working_sets(project_id=project_id, include_shared=True)
        )
        assert bob_shared["count"] == 1
        bob_private = json.loads(
            await projectbrain_list_working_sets(project_id=project_id, include_shared=False)
        )
        assert bob_private["count"] == 0

    # portal:only client sees only approved docs in discovery
    with _auth_context(
        username="client_user",
        role="reader",
        persona="client",
        capabilities=("portal:only", "doc:read_approved"),
        allowed_projects=project_id,
    ):
        client_disc = json.loads(
            await projectbrain_discover_documents(query="refund", project_id=project_id)
        )
        client_keys = [c["doc_key"] for c in client_disc["candidates"]]
        assert "checkout_draft" not in client_keys
        assert "payments_refund_spec" in client_keys

    # Read-only reader role cannot mutate working sets
    with _auth_context(username="ro_user", role="reader", persona="developer"):
        ro_err = await projectbrain_manage_working_set(
            action="create",
            project_id=project_id,
            name="Should Fail",
            doc_keys=["payments_refund_spec"],
        )
        assert "Permission denied" in ro_err

    # Read-only server mode blocks mutations
    monkeypatch.setenv("PB_READ_ONLY", "true")
    ro_srv = await projectbrain_manage_working_set(
        action="delete",
        project_id=project_id,
        working_set_id=ws_id,
    )
    assert "Read-Only" in ro_srv
    monkeypatch.setenv("PB_READ_ONLY", "false")

    # Invalid action & delete cleanup
    with _auth_context(username="dev_alice", role="collaborator", persona="developer"):
        bad_act = await projectbrain_manage_working_set(
            action="purge",
            project_id=project_id,
            working_set_id=ws_id,
        )
        assert "Invalid action" in bad_act

        deleted = json.loads(
            await projectbrain_manage_working_set(
                action="delete",
                project_id=project_id,
                working_set_id=ws_id,
            )
        )
        assert deleted["deleted"] is True


@pytest.mark.asyncio
async def test_m9_mcp_scoped_query_and_hybrid_query(
    isolated_m9_mcp_cli_env: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify projectbrain_query and projectbrain_hybrid_query resolve ACL + working sets and forward scope."""
    seeded = await _seed_m9_workspace()
    project_id = seeded["project_id"]

    # Deny hr_payroll_runbook for dev_alice
    doc_scope_engine.grant_document_access(
        project_id,
        subject_type="username",
        subject_value="dev_alice",
        target_type="doc_key",
        target_value="hr_payroll_runbook",
        effect="deny",
    )

    ws = doc_scope_engine.create_working_set(
        project_id,
        "Payments Only",
        owner_username="dev_alice",
        doc_keys=["payments_refund_spec"],
        activate=False,
    )

    # 1. projectbrain_query with explicit doc_keys (real HSG end-to-end)
    q_doc_raw = await projectbrain_query(
        query="refund",
        user_id=f"{project_id}:main",
        doc_keys=["payments_refund_spec"],
    )
    q_doc = _parse_mcp_query_output(q_doc_raw)
    assert q_doc["active_scope"]["is_scoped"] is True
    assert q_doc["active_scope"]["allowed_doc_keys"] == ["payments_refund_spec"]
    assert len(q_doc["contextual"]) >= 1
    assert all(
        "payroll" not in (m.get("content") or "").lower()
        and "checkout" not in (m.get("content") or "").lower()
        for m in q_doc["contextual"]
    )

    # 2. projectbrain_query with working_set_id + authenticated ACL (intersecting requested & denied)
    with _auth_context(username="dev_alice", role="collaborator", persona="developer"):
        q_ws_raw = await projectbrain_query(
            query="refund",
            user_id=f"{project_id}:main",
            working_set_id=ws["id"],
        )
        q_ws = _parse_mcp_query_output(q_ws_raw)
        assert q_ws["active_scope"]["working_set_id"] == ws["id"]
        assert q_ws["active_scope"]["allowed_doc_keys"] == ["payments_refund_spec"]
        assert "hr_payroll_runbook" in q_ws["active_scope"]["denied_doc_keys"]
        assert len(q_ws["contextual"]) >= 1
        assert all(
            "payroll" not in (m.get("content") or "").lower()
            and "checkout" not in (m.get("content") or "").lower()
            for m in q_ws["contextual"]
        )

        # Attempt to request denied doc_key directly -> fail-closed empty results + revoked_count == 1
        q_denied_raw = await projectbrain_query(
            query="payroll compensation",
            user_id=f"{project_id}:main",
            doc_keys=["hr_payroll_runbook"],
        )
        q_denied = _parse_mcp_query_output(q_denied_raw)
        assert q_denied["active_scope"]["allowed_doc_keys"] == []
        assert q_denied["active_scope"]["revoked_count"] == 1
        assert q_denied["contextual"] == []

    # 3. projectbrain_hybrid_query forwards doc_keys & denied_doc_keys to mem.search and filters doc graph nodes
    captured_search_calls: List[Dict[str, Any]] = []
    orig_mem_search = pb_mcp.mem.search

    async def _spy_mem_search(query: str, user_id: Optional[str] = None, limit: int = 10, **kwargs: Any):
        captured_search_calls.append({"query": query, "user_id": user_id, "limit": limit, **kwargs})
        return await orig_mem_search(query, user_id=user_id, limit=limit, **kwargs)

    monkeypatch.setattr(pb_mcp.mem, "search", _spy_mem_search)

    class _StubResolver:
        store = None

        def query(self, **kwargs: Any) -> Dict[str, Any]:
            return {
                "context_markdown": "# Stub Hybrid",
                "tier_breakdown": {"local": 0, "branch": 1, "root": 2},
                "nodes": [
                    {
                        "id": "fn_refund",
                        "label": "process_refund",
                        "file_type": "code",
                    },
                    {
                        "id": "chunk_pay_1",
                        "label": "payments_refund_spec",
                        "file_type": "document",
                        "metadata": {"chunk_id": "c1", "doc_key": "payments_refund_spec"},
                    },
                    {
                        "id": "chunk_hr_1",
                        "label": "hr_payroll_runbook",
                        "file_type": "document",
                        "metadata": {"chunk_id": "c2", "doc_key": "hr_payroll_runbook"},
                    },
                ],
                "shared_doc_chunks": [
                    {
                        "id": "chunk_hr_shared",
                        "label": "hr_payroll_runbook",
                        "file_type": "document",
                        "scope": "project_shared",
                        "metadata": {"chunk_id": "c3", "doc_key": "hr_payroll_runbook"},
                    }
                ],
                "cross_source_relations": [],
            }

    monkeypatch.setattr(pb_mcp, "get_hybrid_resolver", lambda: _StubResolver())

    with _auth_context(username="dev_alice", role="collaborator", persona="developer"):
        hyb = json.loads(
            await projectbrain_hybrid_query(
                query="refund",
                project_id=project_id,
                branch="main",
                working_set_id=ws["id"],
            )
        )
        assert hyb["active_scope"]["working_set_id"] == ws["id"]
        assert hyb["active_scope"]["allowed_doc_keys"] == ["payments_refund_spec"]
        assert "hr_payroll_runbook" in hyb["active_scope"]["denied_doc_keys"]

        # Verify mem.search received doc_keys & denied_doc_keys
        assert len(captured_search_calls) == 1
        assert captured_search_calls[0]["doc_keys"] == ["payments_refund_spec"]
        assert captured_search_calls[0]["denied_doc_keys"] == ["hr_payroll_runbook"]

        # Verify cognitive_memories only contains payments_refund_spec
        assert hyb["cognitive_memories_count"] >= 1
        assert len(hyb["cognitive_memories"]) == hyb["cognitive_memories_count"]
        for m in hyb["cognitive_memories"]:
            raw_meta = m.get("metadata") if m.get("metadata") is not None else m.get("meta")
            if isinstance(raw_meta, str):
                raw_meta = json.loads(raw_meta)
            if raw_meta and "doc_key" in raw_meta:
                assert raw_meta["doc_key"] == "payments_refund_spec"
            content_low = (m.get("content") or "").lower()
            assert "payroll" not in content_low and "checkout" not in content_low

        # Verify unauthorized doc nodes were stripped while code node & allowed doc node stay
        node_ids = {n["id"] for n in hyb["matched_nodes"]}
        assert node_ids == {"fn_refund", "chunk_pay_1"}
        assert [c["id"] for c in hyb["linked_doc_chunks"]] == ["chunk_pay_1"]
        assert hyb["shared_doc_chunks"] == []


@pytest.mark.asyncio
async def test_m9_cli_all_3_subcommands_parsing_and_execution(
    isolated_m9_mcp_cli_env: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Test argument parsing and JSON + human-readable execution for doc-discover, working-sets, and doc-acl."""
    seeded = await _seed_m9_workspace()
    project_id = seeded["project_id"]

    # Verify M9 flags are registered in _CLI_VALUE_FLAGS
    pos = _get_positional_args(
        [
            project_id,
            "--query",
            "refund",
            "--top-k",
            "5",
            "--doc-role",
            "spec",
            "--folder",
            "/specs/payments",
            "--user",
            "dev_alice",
            "--action",
            "create",
            "--name",
            "Sprint1",
            "--doc-keys",
            "payments_refund_spec,checkout_draft",
            "--subject-type",
            "username",
            "--subject",
            "dev_alice",
            "--target-type",
            "doc_key",
            "--target",
            "hr_payroll_runbook",
            "--effect",
            "deny",
            "--rule-id",
            "acl_123",
            "--json",
        ],
        _CLI_VALUE_FLAGS,
    )
    assert pos == [project_id]

    def _run_cli(*args: str) -> str:
        monkeypatch.setattr(sys, "argv", ["projectbrain", *args])
        cli_main()
        return capsys.readouterr().out

    # 1. doc-acl: grant deny rule -> list -> revoke
    acl_grant = json.loads(
        _run_cli(
            "doc-acl",
            project_id,
            "--action",
            "grant",
            "--subject-type",
            "username",
            "--subject",
            "dev_alice",
            "--target-type",
            "doc_key",
            "--target",
            "hr_payroll_runbook",
            "--effect",
            "deny",
            "--json",
        )
    )
    assert acl_grant["status"] == "ok"
    rule_id = acl_grant["rule"]["id"]
    assert acl_grant["rule"]["effect"] == "deny"

    acl_list_json = json.loads(_run_cli("doc-acl", project_id, "--action", "list", "--json"))
    assert acl_list_json["count"] == 1
    assert acl_list_json["rules"][0]["id"] == rule_id

    acl_list_human = _run_cli("doc-acl", project_id)
    assert "Document ACL Rules (1)" in acl_list_human
    assert "hr_payroll_runbook" in acl_list_human

    # 2. doc-discover: respects ACL deny for --user dev_alice
    disc_json = json.loads(
        _run_cli(
            "doc-discover",
            project_id,
            "--query",
            "refund",
            "--top-k",
            "10",
            "--user",
            "dev_alice",
            "--json",
        )
    )
    disc_keys = [c["doc_key"] for c in disc_json["candidates"]]
    assert "payments_refund_spec" in disc_keys
    assert "hr_payroll_runbook" not in disc_keys

    disc_filtered = json.loads(
        _run_cli(
            "doc-discover",
            project_id,
            "--query",
            "refund",
            "--doc-role",
            "spec",
            "--folder",
            "/specs/payments",
            "--user",
            "dev_alice",
            "--json",
        )
    )
    assert [c["doc_key"] for c in disc_filtered["candidates"]] == ["payments_refund_spec"]

    disc_human = _run_cli(
        "doc-discover",
        project_id,
        "--query",
        "refund",
        "--user",
        "dev_alice",
    )
    assert "Discovered" in disc_human
    assert "payments_refund_spec" in disc_human

    # 3. working-sets: create -> list -> deactivate -> activate -> delete
    ws_create = json.loads(
        _run_cli(
            "working-sets",
            project_id,
            "--action",
            "create",
            "--name",
            "CLI Focus",
            "--doc-keys",
            "payments_refund_spec,checkout_draft",
            "--user",
            "dev_alice",
            "--json",
        )
    )
    assert ws_create["status"] == "ok"
    ws_id = ws_create["working_set"]["id"]
    assert set(ws_create["working_set"]["doc_keys"]) == {"payments_refund_spec", "checkout_draft"}
    assert ws_create["working_set"]["is_active"] is True

    ws_list_json = json.loads(
        _run_cli("working-sets", project_id, "--action", "list", "--user", "dev_alice", "--json")
    )
    assert ws_list_json["count"] == 1
    assert ws_list_json["active_working_set_id"] == ws_id

    ws_list_human = _run_cli("working-sets", project_id, "--user", "dev_alice")
    assert "Working Sets (1)" in ws_list_human
    assert "CLI Focus" in ws_list_human

    ws_deact = json.loads(
        _run_cli(
            "working-sets",
            project_id,
            "--action",
            "deactivate",
            "--id",
            ws_id,
            "--user",
            "dev_alice",
            "--json",
        )
    )
    assert ws_deact["deactivated"] is True
    assert ws_deact["deactivated_count"] == 1

    ws_act = json.loads(
        _run_cli(
            "working-sets",
            project_id,
            "--action",
            "activate",
            "--id",
            ws_id,
            "--user",
            "dev_alice",
            "--json",
        )
    )
    assert ws_act["working_set"]["is_active"] is True

    ws_del = json.loads(
        _run_cli(
            "working-sets",
            project_id,
            "--action",
            "delete",
            "--id",
            ws_id,
            "--user",
            "dev_alice",
            "--json",
        )
    )
    assert ws_del["deleted"] is True

    # Revoke ACL rule via CLI
    acl_rev = json.loads(
        _run_cli(
            "doc-acl",
            project_id,
            "--action",
            "revoke",
            "--rule-id",
            rule_id,
            "--json",
        )
    )
    assert acl_rev["revoked"] is True
