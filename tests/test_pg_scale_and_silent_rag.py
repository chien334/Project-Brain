"""Wave 1 unit & mock-PG tests for Project-Brain v3.2.0 (M1 pg-scale & M2 silent-rag).

Covers:
- INV-01 / AC-PG-01: _sync_to_root_pg, _sync_branch_full_pg, _sync_branch_partial_pg
  deduplication, IDs > 255 chars, RecordingMockConnection compatibility, and
  simulated psycopg2.extensions.cursor execute_values + BEGIN/COMMIT/ROLLBACK.
- ensure_root_schema(): pg_trgm DDL runs ONLY on PG cursors and handles
  psycopg2.Error gracefully inside SAVEPOINT with a single warning.
- INV-04 / AC-PG-02: search_nodes() on PostgresSchemaGraphStore & SqliteOverlayGraphStore
  (empty terms, LIKE/ILIKE wildcard escaping, branch fallback, full-graph diversity).
- extractor_registry._is_vendored_or_minified_path & ExtractorRegistry filtering.
- INV-02 / AC-SRAG-01: /sources/upload with PB_DOC_SYNC_GRAPHIFY=false & override.
- 5x HSG embedding deduplication across embed_multi_sector, embed_batch_for_sector,
  and embed_query_for_all_sectors, including empty/non-list edge inputs.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psycopg2
import psycopg2.extensions
import psycopg2.extras
import psycopg2.sql as psql
import pytest
from fastapi.testclient import TestClient

from projectbrain.ai import runtime_settings as rt_mod
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.graphify_engine import doc_governance as doc_gov_mod
from projectbrain.graphify_engine import extractor_registry as reg_mod
from projectbrain.graphify_engine import store as store_mod
from projectbrain.graphify_engine.extractor_registry import (
    ExtractorRegistry,
    _is_vendored_or_minified_path,
)
from projectbrain.graphify_engine.models import GraphDelta, GraphEdge, GraphHyperedge, GraphNode
from projectbrain.graphify_engine.store import PostgresSchemaGraphStore, SqliteOverlayGraphStore
from projectbrain.graphify_engine.v31_contracts import register_audit_hook
from projectbrain.memory import embed as embed_mod
from projectbrain.memory import hsg as hsg_mod
from projectbrain.memory.hsg import invalidate_query_cache
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes


# =====================================================================
# Local Mock Helpers (RecordingMock & Simulated psycopg2.extensions.cursor)
# =====================================================================


def _stringify_sql(stmt: Any) -> str:
    if isinstance(stmt, str):
        return stmt
    if isinstance(stmt, psql.Composed):
        parts: List[str] = []
        for part in stmt._wrapped:
            if isinstance(part, psql.Identifier):
                parts.append('"' + ".".join(str(s) for s in part._wrapped) + '"')
            elif isinstance(part, psql.Literal):
                parts.append("'" + str(part._wrapped).replace("'", "''") + "'")
            elif isinstance(part, psql.SQL):
                parts.append(part._wrapped)
            elif isinstance(part, psql.Composed):
                parts.append(_stringify_sql(part))
            else:
                parts.append(str(part))
        return "".join(parts)
    return str(stmt)


class RecordingMockCursor:
    """Non-PG mock cursor verifying fallback behavior of _pg_bulk_execute & DDL."""

    def __init__(self, conn: "RecordingMockConnection"):
        self.conn = conn
        self.rowcount = 1
        self._rows: List[Any] = []

    def execute(self, stmt: Any, params: Optional[Any] = None) -> None:
        sql_text = _stringify_sql(stmt)
        self.conn.executed_sqls.append({"sql": sql_text, "params": params})
        sql_upper = sql_text.upper()
        if "FROM PB_ROOT.GRAPH_BRANCHES" in sql_upper:
            self._rows = list(self.conn.branch_rows)
        elif "FROM PB_ROOT.NODES" in sql_upper and "SELECT" in sql_upper:
            self._rows = list(self.conn.root_nodes_rows)
        elif "FROM PB_ROOT.EDGES" in sql_upper and "SELECT" in sql_upper:
            self._rows = list(self.conn.root_edges_rows)
        elif "FROM PB_ROOT.HYPEREDGES" in sql_upper and "SELECT" in sql_upper:
            self._rows = list(self.conn.root_hyper_rows)
        elif "V_RESOLVED_NODES" in sql_upper and "SELECT" in sql_upper:
            if self.conn.raise_on_branch_search is not None:
                raise self.conn.raise_on_branch_search
            self._rows = list(self.conn.branch_search_rows)
        else:
            self._rows = []

    def fetchall(self) -> List[Any]:
        return list(self._rows)

    def __enter__(self) -> "RecordingMockCursor":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        return None


class RecordingMockConnection:
    """Mock connection returning RecordingMockCursor (not psycopg2.extensions.cursor)."""

    def __init__(self, autocommit: bool = True):
        self.autocommit = autocommit
        self.closed = False
        self.executed_sqls: List[Dict[str, Any]] = []
        self.branch_rows: List[Dict[str, Any]] = []
        self.root_nodes_rows: List[Dict[str, Any]] = []
        self.root_edges_rows: List[Dict[str, Any]] = []
        self.root_hyper_rows: List[Dict[str, Any]] = []
        self.branch_search_rows: List[Dict[str, Any]] = []
        self.raise_on_branch_search: Optional[Exception] = None
        self.raise_on_pg_trgm: bool = False
        self.rollback_calls = 0

    def cursor(self, cursor_factory: Optional[Any] = None) -> RecordingMockCursor:
        return RecordingMockCursor(self)

    def rollback(self) -> None:
        self.rollback_calls += 1


class SimulatedPgCursor:
    """Simulated cursor treated as psycopg2.extensions.cursor via monkeypatch."""

    def __init__(self, conn: "SimulatedPgConnection"):
        self.conn = conn
        self.rowcount = 1
        self._rows: List[Any] = []

    def execute(self, stmt: Any, params: Optional[Any] = None) -> None:
        sql_text = _stringify_sql(stmt)
        self.conn.executed_sqls.append({"sql": sql_text, "params": params})
        sql_upper = sql_text.upper()
        if self.conn.raise_on_pg_trgm and "CREATE EXTENSION IF NOT EXISTS PG_TRGM" in sql_upper:
            raise psycopg2.ProgrammingError('permission denied to create extension "pg_trgm"')
        if "V_RESOLVED_NODES" in sql_upper and "SELECT" in sql_upper and self.conn.raise_on_branch_search:
            raise self.conn.raise_on_branch_search
        if "FROM PB_ROOT.GRAPH_BRANCHES" in sql_upper:
            self._rows = list(self.conn.branch_rows)
        elif "FROM PB_ROOT.NODES" in sql_upper and "SELECT" in sql_upper:
            self._rows = list(self.conn.root_nodes_rows)
        elif "FROM PB_ROOT.EDGES" in sql_upper and "SELECT" in sql_upper:
            self._rows = list(self.conn.root_edges_rows)
        elif "FROM PB_ROOT.HYPEREDGES" in sql_upper and "SELECT" in sql_upper:
            self._rows = list(self.conn.root_hyper_rows)
        else:
            self._rows = []

    def fetchall(self) -> List[Any]:
        return list(self._rows)

    def __enter__(self) -> "SimulatedPgCursor":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        return None


class SimulatedPgConnection(RecordingMockConnection):
    def cursor(self, cursor_factory: Optional[Any] = None) -> SimulatedPgCursor:
        return SimulatedPgCursor(self)


def _patch_simulated_pg(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    """Patch psycopg2 cursor isinstance check, Composed.as_string, and execute_values spy."""
    real_pg_cursor = psycopg2.extensions.cursor
    monkeypatch.setattr(
        store_mod.psycopg2.extensions,
        "cursor",
        (real_pg_cursor, SimulatedPgCursor),
    )

    orig_as_string = psql.Composed.as_string

    def _safe_as_string(self: psql.Composed, context: Any) -> str:
        if isinstance(context, SimulatedPgCursor):
            return _stringify_sql(self)
        return orig_as_string(self, context)

    monkeypatch.setattr(psql.Composed, "as_string", _safe_as_string)

    bulk_calls: List[Dict[str, Any]] = []

    def _spy_execute_values(
        cur: Any,
        sql: str,
        argslist: Any,
        template: Optional[str] = None,
        page_size: int = 100,
        fetch: bool = False,
    ) -> List[Any]:
        rows = list(argslist)
        bulk_calls.append(
            {
                "cur": cur,
                "sql": sql,
                "rows": rows,
                "template": template,
                "page_size": page_size,
            }
        )
        return []

    monkeypatch.setattr(store_mod.psycopg2.extras, "execute_values", _spy_execute_values)
    return bulk_calls


# =====================================================================
# 1. AC-PG-01 / INV-01: PG DDL, Deduplication, Long IDs, Bulk Sync & TX
# =====================================================================


def test_pg_ddl_uses_text_ids_not_varchar255():
    store = PostgresSchemaGraphStore(conn=RecordingMockConnection())
    root_ddl = "\n".join(_stringify_sql(s) for s in store.generate_root_schema_ddl())
    branch_ddl = "\n".join(
        _stringify_sql(s) for s in store.generate_branch_schema_ddl("proj_a", "feat/long")
    )

    for ddl in (root_ddl, branch_ddl):
        assert "id TEXT NOT NULL" in ddl
        assert "source TEXT NOT NULL" in ddl
        assert "target TEXT NOT NULL" in ddl
        assert "source_file TEXT" in ddl
        assert "VARCHAR(255)" not in ddl.split("graph_branches")[0]


def _make_long_and_dup_delta(project_id: str, branch: str) -> Tuple[GraphDelta, str, str]:
    long_id_1 = "node_" + "a" * 300
    long_id_2 = "node_" + "b" * 310
    delta = GraphDelta(
        project_id=project_id,
        branch=branch,
        nodes=[
            GraphNode(id=long_id_1, project_id=project_id, label="OldLabel", source_file="src/a.py"),
            GraphNode(id=long_id_1, project_id=project_id, label="FinalLabel", source_file="src/a.py"),
            GraphNode(id=long_id_2, project_id=project_id, label="TargetNode", source_file="src/b.py"),
        ],
        edges=[
            GraphEdge(
                project_id=project_id,
                source=long_id_1,
                target=long_id_2,
                relation="calls",
                weight=1.0,
                source_file="src/a.py",
            ),
            GraphEdge(
                project_id=project_id,
                source=long_id_1,
                target=long_id_2,
                relation="calls",
                weight=2.5,
                source_file="src/a.py",
            ),
        ],
        hyperedges=[
            GraphHyperedge(
                id="he_" + "h" * 280,
                project_id=project_id,
                label="FirstHE",
                nodes=[long_id_1, long_id_2],
                relation="co_occurs",
                source_file="src/a.py",
            ),
            GraphHyperedge(
                id="he_" + "h" * 280,
                project_id=project_id,
                label="LastHE",
                nodes=[long_id_1, long_id_2],
                relation="co_occurs",
                source_file="src/a.py",
            ),
        ],
        synced_files=[{"file_path": "src/a.py", "sha256": "sha_a"}],
    )
    return delta, long_id_1, long_id_2


def test_sync_to_root_pg_mock_and_simulated_pg_cursor(monkeypatch: pytest.MonkeyPatch):
    project_id = "proj_pg_root"
    delta, long_id_1, long_id_2 = _make_long_and_dup_delta(project_id, "main")

    # 1. RecordingMockConnection (fallback to row-by-row cur.execute, no execute_values)
    mock_conn = RecordingMockConnection(autocommit=True)
    mock_store = PostgresSchemaGraphStore(conn=mock_conn)
    res_mock = mock_store._sync_to_root_pg(
        mock_conn, project_id, delta, partial=False, synced_files=None, deleted_files=None
    )
    assert res_mock["nodes_upserted"] == 2
    assert res_mock["edges_upserted"] == 1
    node_inserts = [
        e for e in mock_conn.executed_sqls if "INSERT INTO pb_root.nodes" in e["sql"]
    ]
    edge_inserts = [
        e for e in mock_conn.executed_sqls if "INSERT INTO pb_root.edges" in e["sql"]
    ]
    assert len(node_inserts) == 2
    assert any(e["params"][0] == long_id_1 and e["params"][2] == "FinalLabel" for e in node_inserts)
    assert len(edge_inserts) == 1
    assert edge_inserts[0]["params"][1] == long_id_1
    assert edge_inserts[0]["params"][2] == long_id_2
    assert edge_inserts[0]["params"][8] == 2.5

    # 2. Simulated psycopg2.extensions.cursor (execute_values + BEGIN/COMMIT)
    bulk_calls = _patch_simulated_pg(monkeypatch)
    pg_conn = SimulatedPgConnection(autocommit=True)
    pg_store = PostgresSchemaGraphStore(conn=pg_conn)
    res_pg = pg_store._sync_to_root_pg(
        pg_conn, project_id, delta, partial=False, synced_files=None, deleted_files=None
    )
    assert res_pg["nodes_upserted"] == 2
    assert res_pg["edges_upserted"] == 1

    sql_list = [e["sql"] for e in pg_conn.executed_sqls]
    assert sql_list[0] == "BEGIN;"
    assert sql_list[-1] == "COMMIT;"
    assert "ROLLBACK;" not in sql_list
    assert len(bulk_calls) == 3  # nodes, edges, hyperedges
    assert len(bulk_calls[0]["rows"]) == 2
    assert any(r[0] == long_id_1 and r[2] == "FinalLabel" for r in bulk_calls[0]["rows"])
    assert len(bulk_calls[1]["rows"]) == 1
    assert bulk_calls[1]["rows"][0][8] == 2.5
    assert len(bulk_calls[2]["rows"]) == 1
    assert bulk_calls[2]["rows"][0][2] == "LastHE"

    # 3. Transaction rollback when execute_values fails mid-sync
    pg_conn_err = SimulatedPgConnection(autocommit=True)
    pg_store_err = PostgresSchemaGraphStore(conn=pg_conn_err)

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated bulk write failure")

    monkeypatch.setattr(store_mod.psycopg2.extras, "execute_values", _boom)
    with pytest.raises(RuntimeError, match="simulated bulk write failure"):
        pg_store_err._sync_to_root_pg(
            pg_conn_err, project_id, delta, partial=False, synced_files=None, deleted_files=None
        )
    err_sqls = [e["sql"] for e in pg_conn_err.executed_sqls]
    assert err_sqls[0] == "BEGIN;"
    assert "ROLLBACK;" in err_sqls
    assert "COMMIT;" not in err_sqls


def test_sync_branch_full_and_partial_pg_dedup_long_ids_and_tx(monkeypatch: pytest.MonkeyPatch):
    project_id = "proj_pg_br"
    branch = "feature/scale"
    delta, long_id_1, long_id_2 = _make_long_and_dup_delta(project_id, branch)

    # 1. RecordingMockConnection compatibility for both full & partial branch sync
    mock_conn = RecordingMockConnection(autocommit=True)
    mock_conn.root_nodes_rows = [
        {"id": "obsolete_root_node", "label": "Old", "file_type": "code", "source_file": "src/old.py", "source_location": "1:1", "community": 1, "metadata": {}}
    ]
    mock_store = PostgresSchemaGraphStore(conn=mock_conn)
    res_full_mock = mock_store.sync_branch_delta(project_id, branch, delta, partial=False)
    assert res_full_mock["nodes_upserted"] == 2
    assert res_full_mock["nodes_tombstoned"] == 1
    assert res_full_mock["edges_upserted"] == 1

    res_part_mock = mock_store.sync_branch_delta(
        project_id,
        branch,
        delta,
        partial=True,
        synced_files=["src/a.py", "src/b.py"],
        deleted_files=["src/deleted.py"],
    )
    assert res_part_mock["partial"] is True
    assert res_part_mock["nodes_upserted"] == 2
    assert res_part_mock["edges_upserted"] == 1

    # 2. Simulated psycopg2.extensions.cursor for _sync_branch_full_pg & _sync_branch_partial_pg
    bulk_calls = _patch_simulated_pg(monkeypatch)
    pg_conn = SimulatedPgConnection(autocommit=True)
    pg_conn.root_nodes_rows = [
        {"id": "obsolete_root_node", "label": "Old", "file_type": "code", "source_file": "src/old.py", "source_location": "1:1", "community": 1, "metadata": {}}
    ]
    pg_store = PostgresSchemaGraphStore(conn=pg_conn)

    res_full_pg = pg_store.sync_branch_delta(project_id, branch, delta, partial=False)
    assert res_full_pg["nodes_upserted"] == 2
    assert res_full_pg["nodes_tombstoned"] == 1
    assert res_full_pg["edges_upserted"] == 1
    full_sqls = [e["sql"] for e in pg_conn.executed_sqls]
    assert "BEGIN;" in full_sqls
    assert "COMMIT;" in full_sqls
    assert "ROLLBACK;" not in full_sqls
    assert any("node_upserts" in c["sql"] and len(c["rows"]) == 2 for c in bulk_calls)
    assert any("edge_upserts" in c["sql"] and len(c["rows"]) == 1 for c in bulk_calls)
    assert any("node_tombstones" in c["sql"] and len(c["rows"]) == 1 for c in bulk_calls)
    assert any(
        "node_upserts" in c["sql"] and any(r[0] == long_id_1 and len(r[0]) > 255 for r in c["rows"])
        for c in bulk_calls
    )

    bulk_calls.clear()
    pg_conn.executed_sqls.clear()
    res_part_pg = pg_store.sync_branch_delta(
        project_id,
        branch,
        delta,
        partial=True,
        synced_files=["src/a.py", "src/b.py"],
        deleted_files=["src/deleted.py"],
    )
    assert res_part_pg["partial"] is True
    assert res_part_pg["nodes_upserted"] == 2
    assert res_part_pg["edges_upserted"] == 1
    part_sqls = [e["sql"] for e in pg_conn.executed_sqls]
    assert "BEGIN;" in part_sqls
    assert "COMMIT;" in part_sqls
    assert any("node_upserts" in c["sql"] and len(c["rows"]) == 2 for c in bulk_calls)
    assert any("edge_upserts" in c["sql"] and len(c["rows"]) == 1 for c in bulk_calls)
    assert any("synced_files" in c["sql"] for c in bulk_calls)
    assert any(
        "edge_upserts" in c["sql"] and c["rows"][0][1] == long_id_1 and c["rows"][0][2] == long_id_2
        for c in bulk_calls
    )

    # 3. Verify ROLLBACK on branch sync failure
    def _branch_boom(*args, **kwargs):
        raise RuntimeError("branch batch failure")

    monkeypatch.setattr(store_mod.psycopg2.extras, "execute_values", _branch_boom)
    pg_conn.executed_sqls.clear()
    with pytest.raises(RuntimeError, match="branch batch failure"):
        pg_store.sync_branch_delta(project_id, branch, delta, partial=True, synced_files=["src/a.py"])
    err_sqls = [e["sql"] for e in pg_conn.executed_sqls]
    assert "BEGIN;" in err_sqls
    assert "ROLLBACK;" in err_sqls
    assert "COMMIT;" not in err_sqls


# =====================================================================
# 2. ensure_root_schema(): pg_trgm DDL & SAVEPOINT warning fallback
# =====================================================================


def test_ensure_root_schema_pg_trgm_runs_only_on_pg_cursor_and_savepoint_warns_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    # 1. RecordingMockConnection (NOT a psycopg2.extensions.cursor) -> no pg_trgm DDL
    mock_conn = RecordingMockConnection()
    PostgresSchemaGraphStore(conn=mock_conn).ensure_root_schema()
    mock_sqls = [e["sql"] for e in mock_conn.executed_sqls]
    assert not any("pg_trgm" in s.lower() for s in mock_sqls)
    assert not any("SAVEPOINT" in s.upper() for s in mock_sqls)

    # 2. Simulated PG cursor (autocommit=False) -> SAVEPOINT + pg_trgm + GIN indexes + RELEASE
    _patch_simulated_pg(monkeypatch)
    pg_conn = SimulatedPgConnection(autocommit=False)
    PostgresSchemaGraphStore(conn=pg_conn).ensure_root_schema()
    pg_sqls = [e["sql"] for e in pg_conn.executed_sqls]
    assert "SAVEPOINT pb_pg_trgm_sp;" in pg_sqls
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm;" in pg_sqls
    assert any("idx_pb_root_nodes_label_trgm" in s and "gin_trgm_ops" in s for s in pg_sqls)
    assert any("idx_pb_root_nodes_file_trgm" in s and "gin_trgm_ops" in s for s in pg_sqls)
    assert "RELEASE SAVEPOINT pb_pg_trgm_sp;" in pg_sqls

    # 3. Non-superuser psycopg2.Error -> ROLLBACK TO SAVEPOINT + RELEASE + single warning
    pg_conn_err = SimulatedPgConnection(autocommit=False)
    pg_conn_err.raise_on_pg_trgm = True
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=store_mod.logger.name):
        PostgresSchemaGraphStore(conn=pg_conn_err).ensure_root_schema()

    err_sqls = [e["sql"] for e in pg_conn_err.executed_sqls]
    assert "SAVEPOINT pb_pg_trgm_sp;" in err_sqls
    assert "ROLLBACK TO SAVEPOINT pb_pg_trgm_sp;" in err_sqls
    assert "RELEASE SAVEPOINT pb_pg_trgm_sp;" in err_sqls
    trgm_warnings = [r for r in caplog.records if "Skipping pg_trgm GIN index setup" in r.message]
    assert len(trgm_warnings) == 1


# =====================================================================
# 3. AC-PG-02 / INV-04: search_nodes() (PG & SQLite) + Diversity
# =====================================================================


def test_pg_search_nodes_params_wildcard_escape_and_branch_fallback():
    mock_conn = RecordingMockConnection(autocommit=False)
    store = PostgresSchemaGraphStore(conn=mock_conn)

    # Empty / too-short terms and non-positive limit short-circuit without SQL
    assert store.search_nodes("proj", []) == []
    assert store.search_nodes("proj", ["", " ", "a"]) == []
    assert store.search_nodes("proj", ["billing"], limit=0) == []
    assert mock_conn.executed_sqls == []

    # Root branch search escapes % and _ safely and never queries edges
    mock_conn.root_nodes_rows = [
        {
            "id": "n1",
            "project_id": "proj",
            "label": "calc_100%_fee",
            "file_type": "code",
            "source_file": "src/billing/fee_100%.py",
            "source_location": "1:1",
            "community": 1,
            "metadata": {},
        }
    ]
    res = store.search_nodes("proj", ["100%_fee", "a"], branch_name="main", limit=10)
    assert len(res) == 1
    assert res[0]["label"] == "calc_100%_fee"
    assert len(mock_conn.executed_sqls) == 1
    exec_rec = mock_conn.executed_sqls[0]
    assert "pb_root" in exec_rec["sql"] and "nodes" in exec_rec["sql"]
    assert "edges" not in exec_rec["sql"].lower()
    # Params: (score_p1, score_p1, project_id, patterns, patterns, limit)
    assert exec_rec["params"] == (
        "%100\\%\\_fee%",
        "%100\\%\\_fee%",
        "proj",
        ["%100\\%\\_fee%"],
        ["%100\\%\\_fee%"],
        10,
    )

    # Branch search fallback to root when branch view raises psycopg2.Error
    mock_conn.executed_sqls.clear()
    mock_conn.raise_on_branch_search = psycopg2.errors.UndefinedTable("missing branch schema")
    res_fb = store.search_nodes("proj", ["100%_fee"], branch_name="feature/missing", limit=5)
    assert len(res_fb) == 1
    assert mock_conn.rollback_calls == 1
    assert len(mock_conn.executed_sqls) == 2
    assert "v_resolved_nodes" in mock_conn.executed_sqls[0]["sql"]
    assert "nodes" in mock_conn.executed_sqls[1]["sql"]


def test_sqlite_search_nodes_wildcards_branch_fallback_and_diversity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    graph_db_path = tmp_path / "search_scale.db"
    sqlite_store = SqliteOverlayGraphStore(db_path=str(graph_db_path))
    project_id = "hospital_emr"

    # Populate > 500 nodes across 12 files so naive 500-row scan misses late nodes
    nodes: List[GraphNode] = []
    for idx in range(520):
        nodes.append(
            GraphNode(
                id=f"filler_node_{idx:04d}",
                project_id=project_id,
                label=f"HelperFn_{idx:04d}",
                source_file=f"src/utils/helper_{idx % 4}.py",
            )
        )

    # Target symbols placed AFTER index 520 across 8 distinct files + wildcard trap nodes
    target_specs = [
        ("ctrl_billing", "BillingController", "src/Controllers/BillingController.cs"),
        ("ctrl_pharmacy", "PharmacyController", "src/Controllers/PharmacyController.cs"),
        ("svc_billing", "BillingService", "src/Services/BillingService.cs"),
        ("svc_pharmacy", "PharmacyService", "src/Services/PharmacyService.cs"),
        ("dal_billing", "BillingRepository", "src/DAL/BillingRepository.cs"),
        ("dal_pharmacy", "PharmacyRepository", "src/DAL/PharmacyRepository.cs"),
        ("fe_billing", "BillingComponent", "src/Frontend/BillingComponent.ts"),
        ("fe_pharmacy", "PharmacyComponent", "src/Frontend/PharmacyComponent.ts"),
        ("wc_literal", "rate_100%_calc", "src/Finance/rate_100%.py"),
        ("wc_trap", "rateX100abcXcalc", "src/Finance/rateX100abcXcalc.py"),
    ]
    for nid, lbl, sf in target_specs:
        nodes.append(GraphNode(id=nid, project_id=project_id, label=lbl, source_file=sf))

    sqlite_store.sync_branch_delta(project_id, "main", GraphDelta(project_id=project_id, branch="main", nodes=nodes))

    # Empty / <2-char terms and non-positive limit return []
    assert sqlite_store.search_nodes(project_id, []) == []
    assert sqlite_store.search_nodes(project_id, ["", "x"]) == []
    assert sqlite_store.search_nodes(project_id, ["Billing"], limit=0) == []

    # Wildcard % and _ escaping: must match literal "100%_" and NOT "100abcX"
    wc_hits = sqlite_store.search_nodes(project_id, ["100%_"], branch_name="main", limit=10)
    assert [h["id"] for h in wc_hits] == ["wc_literal"]

    # Nonexistent branch falls back cleanly to main root
    fb_hits = sqlite_store.search_nodes(project_id, ["Billing"], branch_name="nonexistent/branch", limit=10)
    assert any(h["id"] == "ctrl_billing" for h in fb_hits)

    # Branch overlay search picks up branch-specific node
    br_delta = GraphDelta(
        project_id=project_id,
        branch="feat/rx",
        nodes=nodes
        + [
            GraphNode(
                id="br_rx_node",
                project_id=project_id,
                label="RxDispenseHandler",
                source_file="src/Handlers/RxDispenseHandler.cs",
            )
        ],
    )
    sqlite_store.sync_branch_delta(project_id, "feat/rx", br_delta)
    br_hits = sqlite_store.search_nodes(project_id, ["RxDispense"], branch_name="feat/rx", limit=10)
    assert any(h["id"] == "br_rx_node" for h in br_hits)

    # Full-graph lookup_project_graph_matches uses search_nodes() & enforces multi-file diversity
    monkeypatch.setattr(rt_mod, "get_graph_store", lambda *args, **kwargs: sqlite_store)

    matches = rt_mod.lookup_project_graph_matches(
        user_id=project_id,
        query="Billing Pharmacy controller service",
        limit=8,
        include_shared_docs=False,
    )
    assert len(matches) == 8
    distinct_files = {m["source_file"] for m in matches if m.get("source_file")}
    assert len(distinct_files) >= 6
    matched_ids = {m["id"] for m in matches}
    assert "ctrl_billing" in matched_ids or "ctrl_pharmacy" in matched_ids


# =====================================================================
# 4. extractor_registry._is_vendored_or_minified_path & Filtering
# =====================================================================


def test_is_vendored_or_minified_path_and_env_overrides(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PB_GRAPHIFY_INCLUDE_VENDORED", raising=False)
    monkeypatch.delenv("PB_GRAPHIFY_EXTRA_EXCLUDES", raising=False)

    excluded = [
        "wwwroot/assets/app.js",
        "DanpheEMR/wwwroot/themes/default/main.css",
        "frontend/node_modules/lodash/lodash.js",
        "static/js/vendor.min.js",
        "static/js/app.bundle.js",
        "vendor/bootstrap/bootstrap.js",
    ]
    for path in excluded:
        assert _is_vendored_or_minified_path(path) is True, f"Expected excluded: {path}"

    kept = [
        "src/controllers/BillingController.cs",
        "src/projectbrain/graphify_engine/store.py",
        "frontend/src/pages/PatientView.tsx",
    ]
    for path in kept:
        assert _is_vendored_or_minified_path(path) is False, f"Expected kept: {path}"

    # PB_GRAPHIFY_EXTRA_EXCLUDES
    monkeypatch.setenv("PB_GRAPHIFY_EXTRA_EXCLUDES", "generated, *.pb.go, legacy/stubs/**")
    assert _is_vendored_or_minified_path("src/generated/client.py") is True
    assert _is_vendored_or_minified_path("proto/user.pb.go") is True
    assert _is_vendored_or_minified_path("app/legacy/stubs/mock_api.py") is True
    assert _is_vendored_or_minified_path("src/services/user_service.py") is False

    # PB_GRAPHIFY_INCLUDE_VENDORED=true escape hatch
    monkeypatch.setenv("PB_GRAPHIFY_INCLUDE_VENDORED", "true")
    for path in excluded:
        assert _is_vendored_or_minified_path(path) is False


def test_extractor_registry_skips_vendored_files_and_extracts_src(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("PB_GRAPHIFY_INCLUDE_VENDORED", raising=False)
    monkeypatch.delenv("PB_GRAPHIFY_EXTRA_EXCLUDES", raising=False)

    vendored_file = tmp_path / "wwwroot" / "assets" / "app.js"
    vendored_file.parent.mkdir(parents=True, exist_ok=True)
    vendored_file.write_text("function vendoredHelper() { return 1; }\n", encoding="utf-8")

    minified_file = tmp_path / "dist" / "app.min.js"
    minified_file.parent.mkdir(parents=True, exist_ok=True)
    minified_file.write_text("function minFn(){return 2}\n", encoding="utf-8")

    src_file = tmp_path / "src" / "billing.py"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text("def compute_bill(amount):\n    return amount * 1.1\n", encoding="utf-8")

    registry = ExtractorRegistry()
    d_vend = registry.extract_code(vendored_file, "wwwroot/assets/app.js", "proj", "main")
    d_min = registry.extract_code(minified_file, "dist/app.min.js", "proj", "main")
    d_src = registry.extract_code(src_file, "src/billing.py", "proj", "main")

    assert d_vend.nodes == [] and d_vend.edges == []
    assert d_min.nodes == [] and d_min.edges == []
    assert len(d_src.nodes) >= 1


# =====================================================================
# 5. AC-SRAG-01 / INV-02: /sources/upload Silent RAG Isolation & Override
# =====================================================================


def test_sources_upload_silent_rag_isolation_and_sync_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    temp_db = tmp_path / "srag_test.db"
    temp_graph_db = tmp_path / "srag_graph.db"
    temp_blobs = tmp_path / "srag_blobs"
    temp_blobs.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("PB_DB_PATH", str(temp_db))
    monkeypatch.setenv("OM_DB_PATH", str(temp_db))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(temp_graph_db))
    monkeypatch.setenv("OM_GRAPH_DB_PATH", str(temp_graph_db))
    monkeypatch.setenv("PB_DOC_BLOBS_DIR", str(temp_blobs))
    monkeypatch.setenv("PB_STORE_RAW_DOC_BLOBS", "true")
    monkeypatch.setenv("PB_DOC_SYNC_GRAPHIFY", "false")
    monkeypatch.setenv("PB_SILENT_RAG", "true")
    monkeypatch.delenv("PB_REQUIRE_REST_AUTH", raising=False)
    monkeypatch.delenv("PB_REQUIRE_DOC_APPROVAL", raising=False)
    monkeypatch.delenv("PB_READ_ONLY", raising=False)

    monkeypatch.setattr(env, "database_url", f"sqlite:///{temp_db}")
    monkeypatch.setattr(env, "db_path", str(temp_db))
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "root_branch", "main")
    monkeypatch.setattr(env, "require_rest_auth", False)

    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    register_audit_hook(doc_gov_mod.audit_hook)
    invalidate_query_cache()

    try:
        client = TestClient(create_app())
        hdr = {"Authorization": "Bearer pb_tok_admin"}

        # 1. With PB_DOC_SYNC_GRAPHIFY=false -> doc_rag_only=True, graphify_synced=False, 0 nodes
        md_doc = "# Pharmacy Manual\nDispense medicine workflow.\n\n## Inventory\nStock check.\n"
        r_silent = client.post(
            "/sources/upload",
            data={
                "project_id": "emr_proj",
                "doc_key": "pharmacy_manual",
                "initial_status": "approved",
            },
            files={"file": ("pharmacy_manual.md", io.BytesIO(md_doc.encode("utf-8")), "text/markdown")},
            headers=hdr,
        )
        assert r_silent.status_code == 200, r_silent.text
        b_silent = r_silent.json()
        assert b_silent["graphify_synced"] is False
        assert b_silent["doc_rag_only"] is True
        assert b_silent["nodes_upserted"] == 0
        assert b_silent["edges_upserted"] == 0

        # CodeGraph must have 0 nodes for emr_proj
        gstore = SqliteOverlayGraphStore(db_path=str(temp_graph_db))
        try:
            g_conn = gstore.get_conn()
            node_cnt = g_conn.execute(
                "SELECT COUNT(*) FROM root_nodes WHERE project_id = ?", ("emr_proj",)
            ).fetchone()[0]
            assert node_cnt == 0
        finally:
            gstore.close()

        # DMS & HSG RAG tables must be populated in the tenant store
        from projectbrain.core.tenant_manager import tenant_manager

        t_conn, _t_is_pg, _, _ = tenant_manager.get_tenant_connection("emr_proj", "main")
        doc_ver_cnt = t_conn.execute(
            "SELECT COUNT(*) FROM document_versions WHERE project_id = ?", ("emr_proj",)
        ).fetchone()[0]
        doc_unit_cnt = t_conn.execute(
            "SELECT COUNT(*) FROM document_units WHERE project_id = ?", ("emr_proj",)
        ).fetchone()[0]
        mem_cnt = t_conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        vec_cnt = t_conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
        assert doc_ver_cnt >= 1
        assert doc_unit_cnt >= 1
        assert mem_cnt >= 1
        assert vec_cnt >= 1

        # 2. Explicit sync_graphify=true overrides PB_DOC_SYNC_GRAPHIFY=false
        r_override = client.post(
            "/sources/upload",
            data={
                "project_id": "emr_proj",
                "doc_key": "billing_manual",
                "initial_status": "approved",
                "sync_graphify": "true",
            },
            files={"file": ("billing_manual.md", io.BytesIO(md_doc.encode("utf-8")), "text/markdown")},
            headers=hdr,
        )
        assert r_override.status_code == 200, r_override.text
        b_over = r_override.json()
        assert b_over["graphify_synced"] is True
        assert b_over["doc_rag_only"] is False
        assert b_over["nodes_upserted"] > 0

        gstore2 = SqliteOverlayGraphStore(db_path=str(temp_graph_db))
        try:
            node_cnt_after = gstore2.get_conn().execute(
                "SELECT COUNT(*) FROM root_nodes WHERE project_id = ?", ("emr_proj",)
            ).fetchone()[0]
            assert node_cnt_after > 0
        finally:
            gstore2.close()
    finally:
        if db.conn is not None and db.conn is not orig_conn:
            try:
                db.conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.root_branch = orig_root_branch
        env.require_rest_auth = orig_require_rest
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None
        invalidate_query_cache()


# =====================================================================
# 6. 5x HSG Embedding Deduplication & Safe Edge Input Handling
# =====================================================================


@pytest.mark.asyncio
async def test_hsg_5x_embedding_deduplication_and_edge_inputs(monkeypatch: pytest.MonkeyPatch):
    sectors_5 = ["semantic", "procedural", "episodic", "reflective", "emotional"]
    calls: List[Tuple[str, str, str]] = []

    class _NoopQ:
        @staticmethod
        def ins_log(**kwargs):
            return None

        @staticmethod
        def upd_log(**kwargs):
            return None

    async def _fake_emb_dispatch(provider: str, text: str, sector: str) -> List[float]:
        calls.append((provider, text, sector))
        return [float(len(text) or 1), 0.5, 0.25]

    monkeypatch.setattr(embed_mod, "q", _NoopQ)
    monkeypatch.setattr(embed_mod, "emb_dispatch", _fake_emb_dispatch)
    monkeypatch.setattr(env, "emb_kind", "ollama")

    # 1. embed_multi_sector: non-synthetic provider called STRICTLY ONCE across 5 sectors
    calls.clear()
    res_multi = await embed_mod.embed_multi_sector("mem_1", "Discharge summary PDF", sectors_5)
    assert len(calls) == 1
    assert calls[0][0] == "ollama"
    assert calls[0][1] == "Discharge summary PDF"
    assert [r["sector"] for r in res_multi] == sectors_5
    assert all(r["vector"] == [21.0, 0.5, 0.25] for r in res_multi)
    assert res_multi[0]["vector"] is not res_multi[1]["vector"]

    # Safe handling of empty string, None text, string sector, empty/non-list sectors
    assert await embed_mod.embed_multi_sector("mem_empty_secs", "hi", []) == []
    assert await embed_mod.embed_multi_sector("mem_none_secs", "hi", None) == []  # type: ignore[arg-type]
    assert await embed_mod.embed_multi_sector("mem_bad_secs", "hi", 123) == []  # type: ignore[arg-type]

    calls.clear()
    res_empty_txt = await embed_mod.embed_multi_sector("mem_empty_txt", "", "semantic")  # type: ignore[arg-type]
    assert len(calls) == 1
    assert len(res_empty_txt) == 1 and res_empty_txt[0]["sector"] == "semantic"

    calls.clear()
    res_none_txt = await embed_mod.embed_multi_sector("mem_none_txt", None, sectors_5)  # type: ignore[arg-type]
    assert len(calls) == 1
    assert len(res_none_txt) == 5

    # Synthetic provider still computes per distinct sector
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    calls.clear()
    res_syn = await embed_mod.embed_multi_sector("mem_syn", "text", sectors_5)
    assert len(calls) == 5
    assert len(res_syn) == 5

    # 2. embed_batch_for_sector: deduplicates repeated texts & handles empty/non-list safely
    monkeypatch.setattr(env, "emb_kind", "ollama")
    calls.clear()
    batch_vecs = await embed_mod.embed_batch_for_sector(
        ["alpha", "beta", "alpha", "alpha", ""], sector="semantic"
    )
    assert len(batch_vecs) == 5
    assert len(calls) == 3  # "alpha", "beta", ""
    assert batch_vecs[0] == batch_vecs[2] == batch_vecs[3]

    assert await embed_mod.embed_batch_for_sector("", sector="semantic") == []
    assert await embed_mod.embed_batch_for_sector(None, sector="semantic") == []
    assert await embed_mod.embed_batch_for_sector(999, sector="semantic") == []
    calls.clear()
    single_str_vec = await embed_mod.embed_batch_for_sector("single", sector="semantic")
    assert len(single_str_vec) == 1 and len(calls) == 1

    # 3. embed_query_for_all_sectors: non-synthetic calls provider STRICTLY ONCE across 5 sectors
    calls.clear()
    q_vecs = await hsg_mod.embed_query_for_all_sectors("pharmacy billing query", sectors_5)
    assert len(calls) == 1
    assert set(q_vecs.keys()) == set(sectors_5)
    assert all(v == [22.0, 0.5, 0.25] for v in q_vecs.values())

    # Safe edge inputs on embed_query_for_all_sectors
    assert await hsg_mod.embed_query_for_all_sectors("q", []) == {}
    assert await hsg_mod.embed_query_for_all_sectors("q", None) == {}  # type: ignore[arg-type]
    assert await hsg_mod.embed_query_for_all_sectors("q", 42) == {}  # type: ignore[arg-type]

    calls.clear()
    q_empty = await hsg_mod.embed_query_for_all_sectors("", "semantic")  # type: ignore[arg-type]
    assert len(calls) == 1 and list(q_empty.keys()) == ["semantic"]

    calls.clear()
    q_none = await hsg_mod.embed_query_for_all_sectors(None, sectors_5)  # type: ignore[arg-type]
    assert len(calls) == 1 and len(q_none) == 5
