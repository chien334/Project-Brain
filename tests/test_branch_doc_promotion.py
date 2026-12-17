"""Unit tests for TASK-V31-05:
- GraphStore.promote_branch_to_root pre_drop_callback, rollback_callback, and dry_run (zero doc_versioning import)
- UnifiedKBBuilder store injection, source_id filtering, and pre-fetched graph_data in trace_code_and_docs
- doc_synthesizer.export_xlsx_traceability_matrix CWE-1236 formula injection sanitization
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import openpyxl
import pytest

from projectbrain.graphify_engine.doc_synthesizer import ProjectDocSynthesizer
from projectbrain.graphify_engine.kb_linker import UnifiedKBBuilder
from projectbrain.graphify_engine.models import GraphDelta, GraphEdge, GraphNode
from projectbrain.graphify_engine.store import (
    PostgresSchemaGraphStore,
    SqliteOverlayGraphStore,
)


# ---------------------------------------------------------------------------
# 1. GraphStore.promote_branch_to_root Hook & Rollback Tests
# ---------------------------------------------------------------------------


def _seed_sqlite_branch(store: SqliteOverlayGraphStore, project_id: str = "proj-hook") -> str:
    branch = "feat/v31-hook"
    store.sync_branch_delta(
        project_id,
        "main",
        GraphDelta(
            project_id=project_id,
            nodes=[
                GraphNode(
                    id="node_root",
                    project_id=project_id,
                    label="RootNode",
                    source_file="src/root.py",
                )
            ],
        ),
    )
    store.sync_branch_delta(
        project_id,
        branch,
        GraphDelta(
            project_id=project_id,
            nodes=[
                GraphNode(
                    id="node_branch",
                    project_id=project_id,
                    label="BranchNode",
                    source_file="src/branch.py",
                )
            ],
            edges=[
                GraphEdge(
                    project_id=project_id,
                    source="node_branch",
                    target="node_root",
                    relation="calls",
                )
            ],
        ),
    )
    return branch


def test_sqlite_promote_pre_drop_callback_runs_while_source_schema_exists(tmp_path: Path):
    db_path = str(tmp_path / "hook_pre_drop.db")
    store = SqliteOverlayGraphStore(db_path=db_path)
    try:
        project_id = "proj-hook"
        branch = _seed_sqlite_branch(store, project_id)
        schema_name = store._branch_schema_name(project_id, branch)

        observations: Dict[str, Any] = {}

        def stub_pre_drop() -> Dict[str, Any]:
            conn = store.get_conn()
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (f"{schema_name}_node_upserts",),
            ).fetchone()
            branches = [b["branch_name"] for b in store.list_branches(project_id)]
            observations["table_existed"] = tbl is not None
            observations["branch_listed"] = branch in branches
            # Root must not yet have branch node before promotion commits
            root_ids = {n["id"] for n in store.get_resolved_subgraph(project_id, "main")["nodes"]}
            observations["root_had_branch_node"] = "node_branch" in root_ids
            return {"promoted_docs": ["spec.md"], "token": "stub-ok"}

        stub_rollback = MagicMock()

        res = store.promote_branch_to_root(
            project_id,
            branch,
            pre_drop_callback=stub_pre_drop,
            rollback_callback=stub_rollback,
        )

        assert observations["table_existed"] is True
        assert observations["branch_listed"] is True
        assert observations["root_had_branch_node"] is False
        assert res["status"] == "promoted"
        assert res["pre_drop_result"] == {"promoted_docs": ["spec.md"], "token": "stub-ok"}
        stub_rollback.assert_not_called()

        # After promotion, branch schema is dropped and node is in root
        root_ids = {n["id"] for n in store.get_resolved_subgraph(project_id, "main")["nodes"]}
        assert "node_branch" in root_ids
        assert branch not in [b["branch_name"] for b in store.list_branches(project_id)]
    finally:
        store.close()


def test_sqlite_promote_rollback_callback_runs_on_graph_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = str(tmp_path / "hook_rollback.db")
    store = SqliteOverlayGraphStore(db_path=db_path)
    try:
        project_id = "proj-hook"
        branch = _seed_sqlite_branch(store, project_id)

        pre_drop_payload = {"promoted_ids": ["doc-1", "doc-2"]}
        stub_pre_drop = MagicMock(return_value=pre_drop_payload)
        rolled_back_with: List[Any] = []

        def stub_rollback(res: Any) -> None:
            rolled_back_with.append(res)

        real_conn = store.get_conn()

        class FailingConnWrapper:
            def __init__(self, inner):
                self._inner = inner

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                return self._inner.__exit__(exc_type, exc_val, exc_tb)

            def execute(self, sql: str, params: Any = ()):
                if "INSERT INTO root_nodes" in sql:
                    raise RuntimeError("Simulated graph promotion DB failure")
                return self._inner.execute(sql, params)

            def __getattr__(self, name: str):
                return getattr(self._inner, name)

        monkeypatch.setattr(store, "get_conn", lambda: FailingConnWrapper(real_conn))

        with pytest.raises(RuntimeError, match="Simulated graph promotion DB failure"):
            store.promote_branch_to_root(
                project_id,
                branch,
                pre_drop_callback=stub_pre_drop,
                rollback_callback=stub_rollback,
            )

        stub_pre_drop.assert_called_once()
        assert rolled_back_with == [pre_drop_payload]

        # Restore real get_conn and verify source branch still exists & root unmutated
        monkeypatch.undo()
        assert branch in [b["branch_name"] for b in store.list_branches(project_id)]
        root_ids = {n["id"] for n in store.get_resolved_subgraph(project_id, "main")["nodes"]}
        assert "node_branch" not in root_ids
    finally:
        store.close()


def test_sqlite_promote_dry_run_does_not_drop_or_mutate(tmp_path: Path):
    db_path = str(tmp_path / "hook_dry_run.db")
    store = SqliteOverlayGraphStore(db_path=db_path)
    try:
        project_id = "proj-hook"
        branch = _seed_sqlite_branch(store, project_id)

        stub_pre_drop = MagicMock(return_value={"should_not": "run"})
        stub_rollback = MagicMock()

        res = store.promote_branch_to_root(
            project_id,
            branch,
            pre_drop_callback=stub_pre_drop,
            rollback_callback=stub_rollback,
            dry_run=True,
        )

        assert res["status"] == "dry_run"
        assert res["dry_run"] is True
        assert res["branch"] == branch
        assert res["target_branch"] == "main"
        assert res["upserted_nodes"] >= 1
        assert res["upserted_edges"] >= 1
        assert "pre_drop_result" not in res
        stub_pre_drop.assert_not_called()
        stub_rollback.assert_not_called()

        # Source branch and overlay remain intact; root was not mutated
        assert branch in [b["branch_name"] for b in store.list_branches(project_id)]
        root_ids = {n["id"] for n in store.get_resolved_subgraph(project_id, "main")["nodes"]}
        assert "node_branch" not in root_ids
    finally:
        store.close()


def test_sqlite_promote_backward_compatible_without_callbacks(tmp_path: Path):
    db_path = str(tmp_path / "hook_compat.db")
    store = SqliteOverlayGraphStore(db_path=db_path)
    try:
        project_id = "proj-hook"
        branch = _seed_sqlite_branch(store, project_id)
        res = store.promote_branch_to_root(project_id, branch)
        assert res["status"] == "promoted"
        assert "pre_drop_result" not in res
    finally:
        store.close()


def test_postgres_promote_hooks_dry_run_and_rollback(monkeypatch: pytest.MonkeyPatch):
    class FakeCursor:
        def __init__(self, executed: List[str], fail_on_drop: bool = False):
            self.executed = executed
            self.fail_on_drop = fail_on_drop

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return False

        def execute(self, query: Any, params: Any = None):
            q_str = str(query)
            self.executed.append(q_str)
            if self.fail_on_drop and "DROP SCHEMA" in q_str:
                raise RuntimeError("PG drop schema failure")

    class FakeConn:
        def __init__(self, fail_on_drop: bool = False):
            self.autocommit = False
            self.executed: List[str] = []
            self.committed = False
            self.rolled_back = False
            self.fail_on_drop = fail_on_drop

        def cursor(self):
            return FakeCursor(self.executed, fail_on_drop=self.fail_on_drop)

        def commit(self):
            self.committed = True

        def rollback(self):
            self.rolled_back = True

    pg_store = PostgresSchemaGraphStore.__new__(PostgresSchemaGraphStore)
    pg_store.root_branch = "main"
    pg_store.project_scoped_schemas = True
    pg_store.source_id = None
    pg_store.root_schema = "public"
    pg_store._branch_schema_name = lambda p, b: "pb_proj_feat"  # type: ignore[method-assign]
    pg_store._get_branch_overlay = lambda p, b: {  # type: ignore[method-assign]
        "schema_name": "pb_proj_feat",
        "node_upserts": {
            "n1": {
                "id": "n1",
                "label": "Svc",
                "file_type": "code",
                "source_file": "a.py",
                "metadata": {},
            }
        },
        "node_tombstones": set(),
        "edge_upserts": {},
        "edge_tombstones": set(),
        "hyperedge_upserts": {},
        "hyperedge_tombstones": set(),
    }

    # 1. Dry-run executes zero SQL
    conn_dry = FakeConn()
    pg_store.get_conn = lambda: conn_dry  # type: ignore[method-assign]
    pre_cb = MagicMock(return_value="token-1")
    rb_cb = MagicMock()
    dry_res = pg_store.promote_branch_to_root(
        "proj", "feat/pg", pre_drop_callback=pre_cb, rollback_callback=rb_cb, dry_run=True
    )
    assert dry_res["status"] == "dry_run"
    assert dry_res["dry_run"] is True
    assert dry_res["upserted_nodes"] == 1
    assert conn_dry.executed == []
    pre_cb.assert_not_called()
    rb_cb.assert_not_called()

    # 2. Failure during DROP SCHEMA triggers rollback_callback with pre_drop_result
    conn_fail = FakeConn(fail_on_drop=True)
    pg_store.get_conn = lambda: conn_fail  # type: ignore[method-assign]
    pre_cb2 = MagicMock(return_value={"doc_batch": 42})
    rb_cb2 = MagicMock()
    with pytest.raises(RuntimeError, match="PG drop schema failure"):
        pg_store.promote_branch_to_root(
            "proj", "feat/pg", pre_drop_callback=pre_cb2, rollback_callback=rb_cb2
        )
    assert conn_fail.rolled_back is True
    pre_cb2.assert_called_once()
    rb_cb2.assert_called_once_with({"doc_batch": 42})

    # 3. Success returns pre_drop_result and commits
    conn_ok = FakeConn(fail_on_drop=False)
    pg_store.get_conn = lambda: conn_ok  # type: ignore[method-assign]
    pre_cb3 = MagicMock(return_value={"doc_batch": 99})
    rb_cb3 = MagicMock()
    ok_res = pg_store.promote_branch_to_root(
        "proj", "feat/pg", pre_drop_callback=pre_cb3, rollback_callback=rb_cb3
    )
    assert ok_res["status"] == "promoted"
    assert ok_res["pre_drop_result"] == {"doc_batch": 99}
    assert conn_ok.committed is True
    rb_cb3.assert_not_called()


# ---------------------------------------------------------------------------
# 2. UnifiedKBBuilder store injection, source_id & graph_data Tests
# ---------------------------------------------------------------------------


def test_kb_linker_trace_with_injected_store_and_source_id(tmp_path: Path):
    db_path = str(tmp_path / "linker_source.db")
    store = SqliteOverlayGraphStore(db_path=db_path)
    try:
        project_id = "proj-multi"
        store.sync_branch_delta(
            project_id,
            "main",
            GraphDelta(
                project_id=project_id,
                nodes=[
                    GraphNode(
                        id="be_order_svc",
                        project_id=project_id,
                        label="OrderService",
                        file_type="code",
                        source_file="backend/orders.py",
                        metadata={"source_id": "backend-api", "doc_coverage": "documented"},
                    ),
                    GraphNode(
                        id="be_doc_chunk",
                        project_id=project_id,
                        label="OrderService Spec",
                        file_type="document",
                        source_file="docs/backend_orders.md",
                        metadata={
                            "source_id": "backend-api",
                            "heading_breadcrumb": "Backend > OrderService",
                            "content": "OrderService creates orders.",
                        },
                    ),
                    GraphNode(
                        id="fe_order_svc",
                        project_id=project_id,
                        label="OrderService",
                        file_type="code",
                        source_file="frontend/orders.ts",
                        metadata={"source_id": "web-frontend", "doc_coverage": "undocumented"},
                    ),
                ],
                edges=[
                    GraphEdge(
                        project_id=project_id,
                        source="be_doc_chunk",
                        target="be_order_svc",
                        relation="documents_symbol",
                    )
                ],
            ),
        )

        builder = UnifiedKBBuilder(workspace_path=tmp_path, store=store)
        assert builder.store is store

        res_be = builder.trace_code_and_docs(
            project_id=project_id,
            target="OrderService",
            branch="main",
            source_id="backend-api",
        )
        assert [n["id"] for n in res_be.code_nodes] == ["be_order_svc"]
        assert [d["chunk_id"] for d in res_be.doc_chunks] == ["be_doc_chunk"]
        assert res_be.coverage_status == "documented"

        res_fe = builder.trace_code_and_docs(
            project_id=project_id,
            target="OrderService",
            branch="main",
            source_id="web-frontend",
        )
        assert [n["id"] for n in res_fe.code_nodes] == ["fe_order_svc"]
        assert res_fe.doc_chunks == []
        assert res_fe.coverage_status == "undocumented"

        # Unscoped preserves all matches
        res_all = builder.trace_code_and_docs(
            project_id=project_id,
            target="OrderService",
            branch="main",
        )
        assert {n["id"] for n in res_all.code_nodes} == {"be_order_svc", "fe_order_svc"}
    finally:
        store.close()


def test_kb_linker_trace_uses_prefetched_graph_data_without_reloading_store(tmp_path: Path):
    mock_store = MagicMock()
    mock_store.get_resolved_subgraph.side_effect = AssertionError(
        "get_resolved_subgraph must NOT be called when graph_data is supplied"
    )

    prefetched = {
        "nodes": [
            {
                "id": "sym_a",
                "label": "compute_invoice",
                "file_type": "code",
                "source_file": "svc/billing.py",
                "source_id": "billing-svc",
                "metadata": {"source_id": "billing-svc", "doc_coverage": "documented"},
            },
            {
                "id": "doc_a",
                "label": "Billing Spec",
                "file_type": "document",
                "source_file": "docs/billing.md",
                "source_id": "billing-svc",
                "metadata": {"source_id": "billing-svc", "heading_breadcrumb": "Billing"},
            },
            {
                "id": "sym_other",
                "label": "compute_invoice",
                "file_type": "code",
                "source_file": "legacy/billing.py",
                "source_id": "legacy-svc",
                "metadata": {"source_id": "legacy-svc"},
            },
        ],
        "edges": [
            {
                "source": "doc_a",
                "target": "sym_a",
                "relation": "documents_symbol",
            },
            {
                "source": "sym_other",
                "target": "sym_a",
                "relation": "calls",
            },
        ],
    }

    builder = UnifiedKBBuilder(workspace_path=tmp_path, store=mock_store)
    res = builder.trace_code_and_docs(
        project_id="proj-prefetched",
        target="compute_invoice",
        branch="main",
        source_id="billing-svc",
        graph_data=prefetched,
    )

    mock_store.get_resolved_subgraph.assert_not_called()
    assert [n["id"] for n in res.code_nodes] == ["sym_a"]
    assert [d["chunk_id"] for d in res.doc_chunks] == ["doc_a"]
    # Caller from another source_id is excluded when scoped to billing-svc
    assert res.callers == []


def test_kb_linker_trace_passes_source_id_to_store_when_supported(tmp_path: Path):
    class SourceAwareStore:
        def __init__(self):
            self.calls: List[Dict[str, Any]] = []

        def get_resolved_subgraph(
            self,
            project_id: str,
            branch_name: str,
            files: Optional[List[str]] = None,
            limit: int = 1000,
            source_id: Optional[str] = None,
        ) -> Dict[str, Any]:
            self.calls.append(
                {
                    "project_id": project_id,
                    "branch_name": branch_name,
                    "limit": limit,
                    "source_id": source_id,
                }
            )
            return {
                "nodes": [
                    {
                        "id": "n_scoped",
                        "label": "TargetSymbol",
                        "file_type": "code",
                        "source_file": "app/main.py",
                        "metadata": {"doc_coverage": "documented"},
                    }
                ],
                "edges": [],
            }

    aware_store = SourceAwareStore()
    builder = UnifiedKBBuilder(workspace_path=tmp_path)
    res = builder.trace_code_and_docs(
        project_id="proj-aware",
        target="TargetSymbol",
        branch="feature/x",
        source_id="api-gateway",
        store=aware_store,  # type: ignore[arg-type]
    )

    assert len(aware_store.calls) == 1
    assert aware_store.calls[0]["source_id"] == "api-gateway"
    assert [n["id"] for n in res.code_nodes] == ["n_scoped"]


# ---------------------------------------------------------------------------
# 3. doc_synthesizer .xlsx Formula Injection Neutralization Tests (CWE-1236)
# ---------------------------------------------------------------------------


def test_doc_synthesizer_xlsx_neutralizes_formula_injection(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    synthesizer = ProjectDocSynthesizer(workspace_path=ws)

    payloads = [
        "=CMD|'/C calc'!A0",
        "+1+1",
        "-2+3",
        "@SUM(1,2)",
        "\t=1+1",
        "\r+2+2",
    ]

    graph = GraphDelta(
        project_id="proj-sec",
        nodes=[
            GraphNode(
                id="n_formula_1",
                project_id="proj-sec",
                label=payloads[0],
                file_type="code",
                source_file=payloads[1],
            ),
        ],
    )

    linker_index = {
        "links": [
            {
                "symbol_name": payloads[0],
                "symbol_type": "function",
                "source_file": payloads[1],
                "line": 10,
                "doc_file": payloads[2],
                "heading": payloads[3],
                "relation": "documents_symbol",
                "confidence": "EXTRACTED",
            },
            {
                "symbol_name": payloads[4],
                "symbol_type": "class",
                "source_file": payloads[5],
                "line": 20,
                "doc_file": "docs/safe.md",
                "heading": "Safe Heading",
                "relation": "documents_symbol",
                "confidence": "EXTRACTED",
            },
        ],
        "chunks": [
            {
                "chunk_id": "=chk_1",
                "doc_path": "+evil.md",
                "heading_breadcrumb": "@SUM(1,2)",
                "start_line": 1,
                "end_line": 5,
                "tokens": 42,
                "sector": "-semantic",
            }
        ],
        "coverage": {
            "total_symbols": "=10",
            "documented_symbols": "+5",
            "documented_pct": "@100",
        },
    }

    out_xlsx = tmp_path / "traceability_safe.xlsx"
    res = synthesizer.export_xlsx_traceability_matrix(
        graph,
        output_path=out_xlsx,
        linker_index=linker_index,
    )
    assert Path(res.file_path).exists()

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    ws_links = wb["Code_To_Doc_Links"]
    row2 = [ws_links.cell(row=2, column=c).value for c in range(1, 9)]
    assert row2[0] == "'" + payloads[0]
    assert row2[2] == "'" + payloads[1]
    assert row2[3] == 10  # numeric preserved
    assert row2[4] == "'" + payloads[2]
    assert row2[5] == "'" + payloads[3]

    row3 = [ws_links.cell(row=3, column=c).value for c in range(1, 9)]
    assert row3[0] == "'" + payloads[4]
    assert row3[2] == "'" + payloads[5]

    ws_chunks = wb["Doc_Chunks_Inventory"]
    chunk_row2 = [ws_chunks.cell(row=2, column=c).value for c in range(1, 7)]
    assert chunk_row2[0] == "'=chk_1"
    assert chunk_row2[1] == "'+evil.md"
    assert chunk_row2[2] == "'@SUM(1,2)"
    assert chunk_row2[5] == "'-semantic"

    # Global sweep: no string cell in any worksheet starts with an unescaped formula prefix
    formula_prefixes = ("=", "+", "-", "@", "\t", "\r")
    for sheet in wb.worksheets:
        for row in sheet.iter_rows(values_only=True):
            for val in row:
                if isinstance(val, str) and val:
                    assert not val.startswith(formula_prefixes), (
                        f"Unsanitized formula cell found in {sheet.title}: {val!r}"
                    )
