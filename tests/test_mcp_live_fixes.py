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
