"""Regression tests for K-01 live MCP production fixes.

Covers:
1. PostgreSQL ``datetime``/``date``/``time``/``Decimal``/``UUID``/``set`` JSON
   serialization in ``projectbrain_query_graphify`` and sibling graph read tools.
2. Default branch resolution when server CWD is checked out on ``develop-ges``:
   explicit tenant IDs and HTTP request-scoped ContextVar IDs must NEVER inherit
   the server's own git branch; omitted/empty ``branch`` resolves to the target
   project's registered ``root_branch`` (defaulting to ``main``), while explicit
   ``branch="feat/x"`` is always respected verbatim.
"""

from __future__ import annotations

import datetime
import decimal
import json
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from projectbrain.ai import mcp as pb_mcp


def _init_git_repo_on_branch(repo_dir: Path, branch: str = "develop-ges") -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", branch], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-m",
            "init",
        ],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )


# ---------------------------------------------------------------------------
# 1. JSON serialization of PostgreSQL non-JSON-native values
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_query_graphify_serializes_pg_datetime_and_rich_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = datetime.datetime(2026, 12, 22, 5, 30, 15, tzinfo=datetime.timezone.utc)
    day = datetime.date(2026, 12, 22)
    t_only = datetime.time(5, 30, 15)
    uid = uuid.UUID("12345678-1234-5678-1234-567812345678")

    fake_res: Dict[str, Any] = {
        "query": "ContextForwarder",
        "nodes": [
            {
                "id": "svc:ContextForwarder",
                "label": "ContextForwarder",
                "created_at": ts,
                "release_date": day,
                "run_time": t_only,
                "score": decimal.Decimal("0.9875"),
                "uuid": uid,
                "tags": {"b", "a"},
                "raw": b"utf8-ok",
            }
        ],
        "edges": [{"source": "a", "target": "b", "updated_at": ts}],
        "cross_source_relations": [{"id": "rel_1", "created_at": ts, "status": "active"}],
    }

    fake_store = MagicMock()
    fake_resolver = MagicMock()
    fake_resolver.store = fake_store
    fake_resolver.query.return_value = fake_res
    monkeypatch.setattr(pb_mcp, "get_hybrid_resolver", lambda: fake_resolver)
    monkeypatch.setattr(pb_mcp, "_resolve_mcp_project_root_branch", lambda proj: "main")

    raw = await pb_mcp.projectbrain_query_graphify(
        query="ContextForwarder",
        project_id="hospital-suite",
        action="query",
    )
    assert not raw.startswith("Error"), raw
    parsed = json.loads(raw)
    node = parsed["nodes"][0]
    assert node["created_at"] == ts.isoformat()
    assert node["release_date"] == day.isoformat()
    assert node["run_time"] == t_only.isoformat()
    assert node["score"] == "0.9875"
    assert node["uuid"] == str(uid)
    assert node["tags"] == ["a", "b"]
    assert node["raw"] == "utf8-ok"
    assert parsed["edges"][0]["updated_at"] == ts.isoformat()
    assert parsed["cross_source_relations"][0]["created_at"] == ts.isoformat()
    fake_store.close.assert_called_once()


@pytest.mark.asyncio
async def test_sibling_graph_read_tools_serialize_datetime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = datetime.datetime(2026, 12, 22, 6, 0, 0, tzinfo=datetime.timezone.utc)

    # projectbrain_local_graphify_diff
    fake_store = MagicMock()
    fake_resolver = MagicMock()
    fake_resolver.store = fake_store
    fake_resolver.diff_local_vs_remote.return_value = {"added": [{"id": "n1", "updated_at": ts}]}
    fake_resolver.query.return_value = {
        "nodes": [{"id": "n1", "created_at": ts}],
        "edges": [],
        "cross_source_relations": [],
        "context_markdown": "ok",
        "tier_breakdown": {"root": 1},
    }
    monkeypatch.setattr(pb_mcp, "get_hybrid_resolver", lambda: fake_resolver)
    monkeypatch.setattr(pb_mcp, "is_pb_remote_mode", lambda: False)
    monkeypatch.setattr(pb_mcp, "_resolve_mcp_project_root_branch", lambda proj: "main")
    monkeypatch.setattr(pb_mcp.mem, "search", AsyncMock(return_value=[]))

    diff_raw = await pb_mcp.projectbrain_local_graphify_diff(
        project_id="hospital-suite",
        refresh_local=False,
    )
    assert json.loads(diff_raw)["added"][0]["updated_at"] == ts.isoformat()

    hyb_raw = await pb_mcp.projectbrain_hybrid_query(
        query="SpaAppointment",
        project_id="hospital-suite",
    )
    assert json.loads(hyb_raw)["matched_nodes"][0]["created_at"] == ts.isoformat()


# ---------------------------------------------------------------------------
# 2. Default branch isolation from server's git checkout (develop-ges)
# ---------------------------------------------------------------------------


def test_resolve_mcp_user_id_never_leaks_server_git_branch_on_tenant_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init_git_repo_on_branch(tmp_path, "develop-ges")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PB_DEFAULT_USER_ID", raising=False)
    monkeypatch.delenv("OM_DEFAULT_USER_ID", raising=False)
    monkeypatch.delenv("PB_USER_ID", raising=False)
    monkeypatch.delenv("OM_USER_ID", raising=False)
    monkeypatch.setattr(pb_mcp.env, "active_project", None)

    # Explicit tenant project ID never gets :develop-ges
    assert pb_mcp.resolve_mcp_user_id("hospital-suite") == "hospital-suite"
    assert pb_mcp.resolve_mcp_user_id("hospital-suite:feat/x") == "hospital-suite:feat/x"
    assert pb_mcp.resolve_mcp_user_id("hospital-suite@hospital-be") == "hospital-suite@hospital-be"

    # Request-scoped ContextVar (HTTP/SSE middleware) never gets :develop-ges
    tok = pb_mcp.mcp_request_project_id.set("hospital-suite")
    try:
        assert pb_mcp.resolve_mcp_user_id(None) == "hospital-suite"
    finally:
        pb_mcp.mcp_request_project_id.reset(tok)

    # Local env fallback (no explicit user_id and no HTTP ContextVar) keeps CLI branch suffix
    monkeypatch.setenv("PB_DEFAULT_USER_ID", "local-cli-proj")
    assert pb_mcp.resolve_mcp_user_id(None) == "local-cli-proj:develop-ges"


@pytest.mark.asyncio
@pytest.mark.parametrize("omitted_branch", [None, ""])
async def test_read_tools_resolve_project_default_branch_not_server_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    omitted_branch: Any,
) -> None:
    _init_git_repo_on_branch(tmp_path, "develop-ges")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pb_mcp, "is_pb_remote_mode", lambda: False)
    monkeypatch.setattr(
        pb_mcp,
        "_resolve_mcp_project_root_branch",
        lambda proj: "main" if proj == "hospital-suite" else "master",
    )

    # 1. projectbrain_query (explicit user_id without branch)
    mock_mem_search = AsyncMock(return_value=[{"id": "m1", "score": 0.9, "content": "SpaAppointment"}])
    monkeypatch.setattr(pb_mcp.mem, "search", mock_mem_search)
    q_raw = await pb_mcp.projectbrain_query(query="SpaAppointment", user_id="hospital-suite")
    q_parsed = json.loads(q_raw.split("\n\n", 1)[1])
    assert len(q_parsed["contextual"]) == 1
    assert mock_mem_search.call_args.kwargs["user_id"] == "hospital-suite"

    # 2. _resolve_project_source_branch (registered root_branch vs main vs explicit)
    assert pb_mcp._resolve_project_source_branch("hospital-suite", branch=omitted_branch) == (
        "hospital-suite",
        None,
        "main",
    )
    assert pb_mcp._resolve_project_source_branch("legacy-proj", branch=omitted_branch) == (
        "legacy-proj",
        None,
        "master",
    )
    assert pb_mcp._resolve_project_source_branch("hospital-suite", branch="feat/x") == (
        "hospital-suite",
        None,
        "feat/x",
    )

    # 3. projectbrain_query_graphify
    seen_graphify_branches: List[str] = []
    fake_store = MagicMock()
    fake_resolver = MagicMock()
    fake_resolver.store = fake_store

    def _capture_query(**kwargs: Any) -> Dict[str, Any]:
        seen_graphify_branches.append(kwargs["branch"])
        return {"nodes": [], "edges": [], "cross_source_relations": [], "context_markdown": ""}

    fake_resolver.query.side_effect = _capture_query
    monkeypatch.setattr(pb_mcp, "get_hybrid_resolver", lambda: fake_resolver)

    await pb_mcp.projectbrain_query_graphify(
        query="ContextForwarder", project_id="hospital-suite", branch=omitted_branch
    )
    await pb_mcp.projectbrain_query_graphify(
        query="ContextForwarder", project_id="legacy-proj", branch=omitted_branch
    )
    await pb_mcp.projectbrain_query_graphify(
        query="ContextForwarder", project_id="hospital-suite", branch="feat/x"
    )
    assert seen_graphify_branches == ["main", "master", "feat/x"]

    # 4. projectbrain_hybrid_query
    hyb_default = json.loads(
        await pb_mcp.projectbrain_hybrid_query(
            query="SpaAppointment", project_id="hospital-suite", branch=omitted_branch
        )
    )
    hyb_master = json.loads(
        await pb_mcp.projectbrain_hybrid_query(
            query="SpaAppointment", project_id="legacy-proj", branch=omitted_branch
        )
    )
    hyb_explicit = json.loads(
        await pb_mcp.projectbrain_hybrid_query(
            query="SpaAppointment", project_id="hospital-suite", branch="feat/x"
        )
    )
    assert hyb_default["branch"] == "main"
    assert hyb_master["branch"] == "master"
    assert hyb_explicit["branch"] == "feat/x"

    # 5. projectbrain_query_codegraph
    seen_cg_branches: List[str] = []
    fake_cg_store = MagicMock()

    def _capture_visjs(**kwargs: Any) -> Dict[str, Any]:
        seen_cg_branches.append(kwargs["branch_name"])
        return {"nodes": [{"id": "cg1", "label": "ContextForwarder"}], "edges": []}

    fake_cg_store.to_legacy_visjs.side_effect = _capture_visjs
    monkeypatch.setattr(pb_mcp, "_get_mcp_graph_store", lambda: fake_cg_store)
    fake_cursor = MagicMock()
    fake_cursor.fetchall.return_value = []
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    monkeypatch.setattr(pb_mcp.db, "connect", lambda: None)
    monkeypatch.setattr(pb_mcp.db, "conn", fake_conn)

    cg_default = json.loads(
        await pb_mcp.projectbrain_query_codegraph(project_id="hospital-suite", query="ContextForwarder")
    )
    cg_master = json.loads(
        await pb_mcp.projectbrain_query_codegraph(project_id="legacy-proj", query="ContextForwarder")
    )
    cg_explicit = json.loads(
        await pb_mcp.projectbrain_query_codegraph(
            project_id="hospital-suite:feat/x", query="ContextForwarder"
        )
    )
    assert cg_default["project_id"] == "hospital-suite"
    assert cg_master["project_id"] == "legacy-proj"
    assert cg_explicit["project_id"] == "hospital-suite:feat/x"
    assert seen_cg_branches == ["main", "master", "feat/x"]

    # 6. projectbrain_discover_documents
    import projectbrain.graphify_engine.doc_scope_engine as dse

    seen_dms_branches: List[str] = []

    def _capture_discover(**kwargs: Any) -> Dict[str, Any]:
        seen_dms_branches.append(kwargs["branch"])
        return {"total_project_docs": 1, "authorized_docs_count": 1, "matched_docs_count": 1, "candidates": []}

    monkeypatch.setattr(dse, "discover_relevant_documents", _capture_discover)
    dms_default = json.loads(
        await pb_mcp.projectbrain_discover_documents(
            query="SpaAppointment", project_id="hospital-suite", branch=omitted_branch
        )
    )
    dms_master = json.loads(
        await pb_mcp.projectbrain_discover_documents(
            query="SpaAppointment", project_id="legacy-proj", branch=omitted_branch
        )
    )
    dms_explicit = json.loads(
        await pb_mcp.projectbrain_discover_documents(
            query="SpaAppointment", project_id="hospital-suite", branch="feat/x"
        )
    )
    assert dms_default["branch"] == "main"
    assert dms_master["branch"] == "master"
    assert dms_explicit["branch"] == "feat/x"
    assert seen_dms_branches == ["main", "master", "feat/x"]


# ---------------------------------------------------------------------------
# 3. Compact MCP response budget guard (RC-3: ~10KB valid JSON)
# ---------------------------------------------------------------------------


def _build_oversized_graph_payload(
    *,
    num_nodes: int = 200,
    num_edges: int = 500,
) -> Dict[str, Any]:
    long_blob = "Detailed implementation summary for ContextForwarder routing. " * 12  # >700 chars
    nodes = [
        {
            "id": f"sym:fn_{i}",
            "label": f"handler_function_{i}",
            "name": f"handler_function_{i}",
            "file_path": f"src/modules/service_{i % 15}/handler_{i}.py",
            "line": i + 10,
            "kind": "function",
            "source_id": "backend-api",
            "score": round(1.0 - (i * 0.001), 4),
            "docstring": long_blob,
            "content": long_blob,
            "summary": long_blob,
            "embedding": [0.123456] * 32,
            "empty_meta": {},
            "empty_tags": [],
            "unused_note": None,
        }
        for i in range(num_nodes)
    ]
    edges = [
        {
            "id": f"edge_{i}",
            "source": f"sym:fn_{i % num_nodes}",
            "target": f"sym:fn_{(i * 7 + 3) % num_nodes}",
            "relation": "calls",
            "line": (i % 400) + 1,
            "body": long_blob[:350],
            "metadata": {"empty": None, "vector": [0.5] * 8},
        }
        for i in range(num_edges)
    ]
    return {
        "status": "ok",
        "project_id": "hospital-suite",
        "branch": "main",
        "context_markdown": long_blob * 20,
        "nodes": nodes,
        "edges": edges,
    }


def test_compact_mcp_payload_caps_large_graph_and_preserves_totals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _build_oversized_graph_payload(num_nodes=200, num_edges=500)
    raw_full = json.dumps(payload)
    assert len(raw_full) > 60000

    out = pb_mcp._compact_mcp_payload(payload, max_chars=10000, max_items_per_list=25)
    assert len(out) <= 10000
    parsed = json.loads(out)
    assert parsed["truncated"] is True
    assert "Compact MCP output applied" in parsed["hint"]
    assert parsed["total_nodes"] == 200
    assert parsed["total_edges"] == 500
    assert 0 < len(parsed["nodes"]) <= 25
    assert 0 < len(parsed["edges"]) <= 25

    n0 = parsed["nodes"][0]
    assert n0["id"] == "sym:fn_0"
    assert n0["label"] == "handler_function_0"
    assert n0["file_path"] == "src/modules/service_0/handler_0.py"
    assert n0["line"] == 10
    assert "embedding" not in n0
    assert "empty_meta" not in n0
    assert "empty_tags" not in n0
    assert "unused_note" not in n0
    assert len(n0["docstring"]) <= 280
    assert len(n0["content"]) <= 280
    assert len(n0["summary"]) <= 280
    # Original input dict must remain unmutated.
    assert len(payload["nodes"]) == 200
    assert "embedding" in payload["nodes"][0]

    # Env clamping: default 10000, min 2000, max 100000
    monkeypatch.delenv("PB_MCP_MAX_RESPONSE_CHARS", raising=False)
    monkeypatch.delenv("OM_MCP_MAX_RESPONSE_CHARS", raising=False)
    assert pb_mcp._mcp_max_response_chars() == 10000
    monkeypatch.setenv("PB_MCP_MAX_RESPONSE_CHARS", "500")
    assert pb_mcp._mcp_max_response_chars() == 2000
    monkeypatch.setenv("PB_MCP_MAX_RESPONSE_CHARS", "999999")
    assert pb_mcp._mcp_max_response_chars() == 100000
    monkeypatch.setenv("PB_MCP_MAX_RESPONSE_CHARS", "not-a-number")
    assert pb_mcp._mcp_max_response_chars() == 10000

    # Extreme budget still produces valid parseable JSON with exact counts
    tiny_out = pb_mcp._compact_mcp_payload(payload, max_chars=500, max_items_per_list=25)
    assert len(tiny_out) <= 500
    tiny_parsed = json.loads(tiny_out)
    assert tiny_parsed["truncated"] is True
    assert tiny_parsed["total_nodes"] == 200
    assert tiny_parsed["total_edges"] == 500


def test_compact_mcp_payload_nested_impact_and_root_list() -> None:
    ts = datetime.datetime(2026, 12, 22, 8, 0, 0, tzinfo=datetime.timezone.utc)
    nested_payload = {
        "status": "ok",
        "intra_source_impact": {
            "found": True,
            "callers": [
                {"id": f"c{i}", "label": f"caller_{i}", "file_path": f"src/f{i % 10}.py", "line": i}
                for i in range(24)
            ],
            "affected_files": [f"src/f{i}.py" for i in range(10)],
        },
        "updated_at": ts,
        "score": decimal.Decimal("0.91"),
        "tags": {"z", "a"},
    }
    raw = pb_mcp._compact_mcp_payload(nested_payload, max_chars=10000, max_items_per_list=10)
    parsed = json.loads(raw)
    assert parsed["truncated"] is True
    assert parsed["intra_source_impact"]["total_callers"] == 24
    assert len(parsed["intra_source_impact"]["callers"]) == 10
    assert len(parsed["intra_source_impact"]["affected_files"]) == 10
    assert parsed["updated_at"] == ts.isoformat()
    assert parsed["score"] == "0.91"
    assert parsed["tags"] == ["a", "z"]

    big_list = [{"id": f"g{i}", "label": f"god_{i}", "summary": "x" * 400} for i in range(50)]
    list_out = pb_mcp._compact_mcp_payload(big_list, max_chars=10000, max_items_per_list=25)
    assert len(list_out) <= 10000
    list_parsed = json.loads(list_out)
    assert list_parsed["truncated"] is True
    assert list_parsed["total_items"] == 50
    assert len(list_parsed["items"]) <= 25


@pytest.mark.asyncio
async def test_all_five_heavy_mcp_tools_return_compact_valid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import projectbrain.core.tenant_manager as tm_mod
    import projectbrain.graphify_engine.kb_linker as kb_mod

    monkeypatch.setenv("PB_MCP_MAX_RESPONSE_CHARS", "10000")
    monkeypatch.setattr(pb_mcp, "is_pb_remote_mode", lambda: False)
    monkeypatch.setattr(pb_mcp, "_resolve_mcp_project_root_branch", lambda proj: "main")

    big_graph = _build_oversized_graph_payload(num_nodes=120, num_edges=250)
    long_text = "Cross-source contract payload description for SpaAppointment. " * 10
    big_rels = [
        {
            "id": f"rel_{i}",
            "src_source_id": "web-frontend",
            "dst_source_id": "backend-api",
            "relation_type": "calls_api",
            "contract_key": f"/api/v1/items/{i}",
            "src_file_path": f"src/api/client_{i}.ts",
            "status": "active" if i % 5 else "drifted",
            "contract_metadata_json": long_text,
        }
        for i in range(80)
    ]

    # Shared resolver mock
    fake_store = MagicMock()
    fake_store.get_resolved_subgraph.return_value = {"nodes": big_graph["nodes"][:80]}
    fake_resolver = MagicMock()
    fake_resolver.store = fake_store
    fake_resolver.query.return_value = {
        **big_graph,
        "cross_source_relations": big_rels,
        "tier_breakdown": {"root": 120},
    }
    fake_resolver.get_impact_radius.return_value = {
        "found": True,
        "callers": [
            {"id": f"caller_{i}", "label": f"Caller{i}", "file_path": f"src/c_{i}.py", "line": i, "snippet": long_text}
            for i in range(60)
        ],
        "affected_files": [f"src/file_{i}.py" for i in range(40)],
    }
    monkeypatch.setattr(pb_mcp, "get_hybrid_resolver", lambda: fake_resolver)

    # Shared GraphStore mock for codegraph fallback & trace_code_and_docs
    fake_cg_store = MagicMock()
    fake_cg_store.to_legacy_visjs.return_value = {
        "nodes": big_graph["nodes"],
        "edges": big_graph["edges"],
    }
    fake_cg_store.get_resolved_subgraph.return_value = {"nodes": big_graph["nodes"][:80]}
    monkeypatch.setattr(pb_mcp, "_get_mcp_graph_store", lambda: fake_cg_store)

    # Empty project_nodes cursor so codegraph triggers Graphify fallback
    fake_cursor = MagicMock()
    fake_cursor.fetchall.return_value = []
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    monkeypatch.setattr(pb_mcp.db, "connect", lambda: None)
    monkeypatch.setattr(pb_mcp.db, "conn", fake_conn)

    # TenantManager mocks
    monkeypatch.setattr(tm_mod.tenant_manager, "list_cross_source_relations", lambda *a, **kw: big_rels)
    monkeypatch.setattr(tm_mod.tenant_manager, "list_shared_doc_bindings", lambda *a, **kw: [])
    monkeypatch.setattr(
        tm_mod.tenant_manager,
        "analyze_cross_source_impact",
        lambda **kw: {
            "status": "ok",
            "project_id": "hospital-suite",
            "target": kw["target"],
            "source_id": kw.get("source_id"),
            "branch": "main",
            "relation_depth": kw.get("relation_depth", 2),
            "affected_sources": ["web-frontend", "backend-api"],
            "direct_relations": big_rels,
            "propagated_relations": big_rels,
            "drifted_relations": [r for r in big_rels if r["status"] == "drifted"],
            "shared_doc_bindings": [],
        },
    )

    # Memory mock for hybrid_query
    big_memories = [
        {"id": f"mem_{i}", "score": 0.9, "content": long_text, "source_id": "backend-api", "embedding": [0.1] * 16}
        for i in range(40)
    ]
    monkeypatch.setattr(pb_mcp.mem, "search", AsyncMock(return_value=big_memories))

    # UnifiedKBBuilder mock for trace_code_and_docs
    class _FakeKBBuilder:
        def __init__(self, workspace_path: str = ".") -> None:
            self.workspace_path = workspace_path
            self.store = None

        def trace_code_and_docs(self, **kwargs: Any) -> Dict[str, Any]:
            return {
                "target": kwargs["target"],
                "matches": big_graph["nodes"][:80],
                "callers": [
                    {"id": f"tr_c_{i}", "label": f"TrCaller{i}", "file_path": f"src/tr_{i}.py", "line": i, "summary": long_text}
                    for i in range(50)
                ],
                "callees": [],
            }

    monkeypatch.setattr(kb_mod, "UnifiedKBBuilder", _FakeKBBuilder)

    # 1. projectbrain_query_graphify
    gq_raw = await pb_mcp.projectbrain_query_graphify(
        query="ContextForwarder", project_id="hospital-suite", action="query"
    )
    assert len(gq_raw) <= 10000
    gq = json.loads(gq_raw)
    assert gq["truncated"] is True
    assert gq["total_nodes"] == 120
    assert gq["total_edges"] == 250

    # 2. projectbrain_query_codegraph
    cg_raw = await pb_mcp.projectbrain_query_codegraph(
        project_id="hospital-suite", query="ContextForwarder", follow_connections=True
    )
    assert len(cg_raw) <= 10000
    cg = json.loads(cg_raw)
    assert cg["project_id"] == "hospital-suite"
    assert cg["nodes_count"] == 120
    assert cg["edges_count"] == 250
    assert cg["truncated"] is True
    assert cg["total_nodes"] == 120
    assert cg["total_edges"] == 250

    # 3. projectbrain_cross_source_impact
    imp_raw = await pb_mcp.projectbrain_cross_source_impact(
        project_id="hospital-suite", target="SpaAppointment", source_id="web-frontend"
    )
    assert len(imp_raw) <= 10000
    imp = json.loads(imp_raw)
    assert imp["status"] == "ok"
    assert imp["truncated"] is True
    assert imp["total_direct_relations"] == 80
    assert imp["total_propagated_relations"] == 80
    assert imp["intra_source_impact"]["total_callers"] == 60
    assert imp["intra_source_impact"]["total_affected_files"] == 40

    # 4. projectbrain_hybrid_query
    hyb_raw = await pb_mcp.projectbrain_hybrid_query(
        query="SpaAppointment", project_id="hospital-suite"
    )
    assert len(hyb_raw) <= 10000
    hyb = json.loads(hyb_raw)
    assert hyb["project_id"] == "hospital-suite"
    assert hyb["branch"] == "main"
    assert hyb["truncated"] is True
    assert hyb["total_matched_nodes"] == 120
    assert hyb["cognitive_memories_count"] == 40
    assert hyb["total_cognitive_memories"] == 40

    # 5. projectbrain_trace_code_and_docs
    tr_raw = await pb_mcp.projectbrain_trace_code_and_docs(
        target="handler_function", project_id="hospital-suite"
    )
    assert len(tr_raw) <= 10000
    tr = json.loads(tr_raw)
    assert tr["project_id"] == "hospital-suite"
    assert tr["branch"] == "main"
    assert tr["truncated"] is True
    assert tr["total_matches"] == 80
    assert tr["total_callers"] == 50
    assert tr["total_cross_source_relations"] == 80
