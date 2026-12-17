"""Verification suite for Module M9: Migration 015 (Document ACL & Working Sets)."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, List, Optional, Tuple

import pytest

from projectbrain.core.config import env
from projectbrain.core.db import (
    _MASTER_ONLY_TABLES,
    _PROJECT_NO_BRANCH_TABLES,
    _PROJECT_ROOT_TABLES,
    db,
)
from projectbrain.core.tenant_manager import (
    ProjectDatabaseManager,
    _ensure_doc_v2_columns_on_conn,
    _ensure_v2_project_root_tables_on_conn,
    sanitize_branch_schema_for_project,
    tenant_context,
    tenant_manager,
)


M9_PROJECT_ROOT_TABLES = {
    "document_access_rules",
    "document_working_sets",
    "document_working_set_items",
}

M9_INDEXES = {
    "idx_doc_acl_proj_subj",
    "idx_doc_acl_proj_target",
    "idx_working_sets_owner",
    "idx_ws_items_set",
}


def _reset_db_to_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi_db: bool = True
) -> Path:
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
    return master_path


def _sqlite_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    return {r[0] for r in rows}


def _sqlite_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r[1] for r in rows}


def _sqlite_indexes(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
    ).fetchall()
    return {r[0] for r in rows}


# =====================================================================
# 1. Clean Migration 015 & Dual SQLite/PostgreSQL ANSI Compliance
# =====================================================================


def test_clean_migration_015_and_ansi_compliance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db_to_tmp(tmp_path, monkeypatch, multi_db=True)
    db.connect()

    mig_sql_path = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "projectbrain"
        / "migrations"
        / "015_doc_acl_and_working_sets.sql"
    )
    assert mig_sql_path.exists(), "Migration 015 SQL file is missing"
    sql_text = mig_sql_path.read_text(encoding="utf-8")
    upper_sql = sql_text.upper()

    # Dual SQLite/PG ANSI DDL checks
    assert "INSERT OR REPLACE" not in upper_sql
    assert "AUTOINCREMENT" not in upper_sql
    assert "$$" not in sql_text
    assert "ADD COLUMN IF NOT EXISTS" not in upper_sql

    # Recorded in _migrations
    applied = {r["name"] for r in db.fetchall("SELECT name FROM _migrations")}
    assert "015_doc_acl_and_working_sets.sql" in applied

    # Tables & indexes created on Master DB
    tables = _sqlite_tables(db.conn)
    assert M9_PROJECT_ROOT_TABLES.issubset(tables)

    indexes = _sqlite_indexes(db.conn)
    assert M9_INDEXES.issubset(indexes)

    # Master project_governance_policies has enforce_doc_acl defaulting to 0
    pgp_cols = _sqlite_cols(db.conn, "project_governance_policies")
    assert "enforce_doc_acl" in pgp_cols

    now_ms = int(time.time() * 1000)
    db.execute(
        "INSERT INTO project_governance_policies (project_id, updated_at) VALUES (?, ?)",
        ("acme/default-acl", now_ms),
    )
    row = db.fetchone(
        "SELECT enforce_doc_acl FROM project_governance_policies WHERE project_id = ?",
        ("acme/default-acl",),
    )
    assert row is not None
    assert row["enforce_doc_acl"] == 0

    # Re-running migrations is cleanly idempotent
    db.run_migrations()
    row_after = db.fetchone(
        "SELECT enforce_doc_acl FROM project_governance_policies WHERE project_id = ?",
        ("acme/default-acl",),
    )
    assert row_after is not None and row_after["enforce_doc_acl"] == 0


# =====================================================================
# 2. Pre-015 Upgraded SQLite Master & Project-Root DBs
# =====================================================================


def test_upgrade_pre_015_sqlite_master_and_pb_root_idempotent(tmp_path: Path):
    # (a) Master DB created under 014 (no enforce_doc_acl column yet)
    legacy_master = tmp_path / "pre_015_master.sqlite"
    m_conn = sqlite3.connect(str(legacy_master), isolation_level=None)
    m_conn.row_factory = sqlite3.Row
    m_conn.executescript(
        """
        CREATE TABLE project_governance_policies (
            project_id TEXT PRIMARY KEY,
            require_doc_approval INTEGER NOT NULL DEFAULT 1,
            governed_roles_json TEXT NOT NULL DEFAULT '["prd","srs"]',
            prevent_self_approval INTEGER NOT NULL DEFAULT 1,
            require_learning_approval INTEGER NOT NULL DEFAULT 1,
            updated_by TEXT NOT NULL DEFAULT 'system',
            updated_at BIGINT NOT NULL
        );
        INSERT INTO project_governance_policies (
            project_id, require_doc_approval, updated_by, updated_at
        ) VALUES ('acme/pre015', 1, 'admin', 1700000000000);
        """
    )

    _ensure_doc_v2_columns_on_conn(m_conn, is_pg=False)
    _ensure_doc_v2_columns_on_conn(m_conn, is_pg=False)  # idempotent 2nd pass

    assert "enforce_doc_acl" in _sqlite_cols(m_conn, "project_governance_policies")
    row = m_conn.execute(
        "SELECT project_id, require_doc_approval, enforce_doc_acl "
        "FROM project_governance_policies WHERE project_id = 'acme/pre015'"
    ).fetchone()
    assert row is not None
    assert row["require_doc_approval"] == 1
    assert row["enforce_doc_acl"] == 0
    m_conn.close()

    # (b) Pre-015 pb_root.sqlite (created under 014) missing the 3 M9 tables
    legacy_root = tmp_path / "pb_root_pre_015.sqlite"
    seed = sqlite3.connect(str(legacy_root), isolation_level=None)
    seed.execute(
        "CREATE TABLE document_baselines ("
        "id TEXT PRIMARY KEY, project_id TEXT NOT NULL, release_tag TEXT NOT NULL, "
        "title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', "
        "created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL)"
    )
    seed.close()

    r_conn = tenant_manager._open_sqlite_tenant_conn(str(legacy_root), include_root=True)
    try:
        # Also verify standalone helper idempotency
        _ensure_v2_project_root_tables_on_conn(r_conn, is_pg=False)
        assert M9_PROJECT_ROOT_TABLES.issubset(_sqlite_tables(r_conn))
        assert M9_INDEXES.issubset(_sqlite_indexes(r_conn))
    finally:
        r_conn.close()


# =====================================================================
# 3. Multi-DB Routing (_PROJECT_ROOT_TABLES -> pb_root) & UNIQUE Constraints
# =====================================================================


def test_m9_tables_route_to_project_root_and_enforce_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db_to_tmp(tmp_path, monkeypatch, multi_db=True)
    db.connect()

    # Table classification checks
    for tbl in M9_PROJECT_ROOT_TABLES:
        assert tbl in _PROJECT_ROOT_TABLES
        assert tbl not in _MASTER_ONLY_TABLES
        assert tbl not in _PROJECT_NO_BRANCH_TABLES

    # Provision project, feature branch, and sub-source
    tenant_manager.ensure_project_database("acme/scope")
    tenant_manager.ensure_branch_schema("acme/scope", "feat/acl-ui", base_branch="main")
    tenant_manager.register_project_source("acme/scope", "backend-api")

    root_conn, _, _, _ = tenant_manager.get_tenant_connection("acme/scope", "main")
    br_conn, _, _, _ = tenant_manager.get_tenant_connection("acme/scope", "feat/acl-ui")
    src_conn, _, _, _ = tenant_manager.get_tenant_connection(
        "acme/scope", "main", source_id="backend-api"
    )

    # All 3 M9 tables + 4 indexes exist in pb_root, NOT in branch/sub-source schemas
    assert M9_PROJECT_ROOT_TABLES.issubset(_sqlite_tables(root_conn))
    assert M9_INDEXES.issubset(_sqlite_indexes(root_conn))
    for tbl in M9_PROJECT_ROOT_TABLES:
        assert tbl not in _sqlite_tables(br_conn)
        assert tbl not in _sqlite_tables(src_conn)

    # Writes under a feature-branch tenant_context MUST land physically in pb_root
    now_ms = int(time.time() * 1000)
    with tenant_context("acme/scope", "feat/acl-ui"):
        db.execute(
            """
            INSERT INTO document_access_rules (
                id, project_id, subject_type, subject_value, target_type, target_value,
                effect, access_level, granted_by_username, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "acl_1",
                "acme/scope",
                "user",
                "alice",
                "folder_prefix",
                "/specs/payments",
                "allow",
                "read",
                "admin",
                now_ms,
                now_ms,
            ),
        )
        # Same target with opposite effect ('deny') is allowed by UNIQUE(... , effect)
        db.execute(
            """
            INSERT INTO document_access_rules (
                id, project_id, subject_type, subject_value, target_type, target_value,
                effect, access_level, granted_by_username, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "acl_2",
                "acme/scope",
                "user",
                "alice",
                "folder_prefix",
                "/specs/payments",
                "deny",
                "read",
                "admin",
                now_ms,
                now_ms,
            ),
        )
        # Duplicate effect fails UNIQUE
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """
                INSERT INTO document_access_rules (
                    id, project_id, subject_type, subject_value, target_type, target_value,
                    effect, access_level, granted_by_username, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "acl_dup",
                    "acme/scope",
                    "user",
                    "alice",
                    "folder_prefix",
                    "/specs/payments",
                    "allow",
                    "write",
                    "admin",
                    now_ms,
                    now_ms,
                ),
            )

        db.execute(
            """
            INSERT INTO document_working_sets (
                id, project_id, owner_username, name, description, is_active,
                is_shared, max_docs_limit, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ws_1",
                "acme/scope",
                "alice",
                "Payments Sprint 12",
                "Top 10 focus specs",
                1,
                0,
                15,
                now_ms,
                now_ms,
            ),
        )
        # Duplicate (project_id, owner_username, name) fails UNIQUE
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """
                INSERT INTO document_working_sets (
                    id, project_id, owner_username, name, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("ws_dup", "acme/scope", "alice", "Payments Sprint 12", now_ms, now_ms),
            )

        db.execute(
            """
            INSERT INTO document_working_set_items (
                id, project_id, working_set_id, doc_key, source_id, branch,
                pinned_version, relevance_score, added_reason, added_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "wsi_1",
                "acme/scope",
                "ws_1",
                "payment-srs",
                "__shared__",
                "main",
                "v2",
                0.94,
                "triage top-1",
                now_ms,
            ),
        )
        # Duplicate (working_set_id, source_id, doc_key) fails UNIQUE
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """
                INSERT INTO document_working_set_items (
                    id, project_id, working_set_id, doc_key, source_id, added_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("wsi_dup", "acme/scope", "ws_1", "payment-srs", "__shared__", now_ms),
            )

    # Physically verified in pb_root.sqlite
    assert (
        root_conn.execute(
            "SELECT COUNT(*) FROM document_access_rules WHERE project_id='acme/scope'"
        ).fetchone()[0]
        == 2
    )
    assert (
        root_conn.execute(
            "SELECT COUNT(*) FROM document_working_sets WHERE id='ws_1'"
        ).fetchone()[0]
        == 1
    )
    assert (
        root_conn.execute(
            "SELECT COUNT(*) FROM document_working_set_items WHERE id='wsi_1'"
        ).fetchone()[0]
        == 1
    )

    # Unfiltered fanout SELECT skips pb_br_* and pb_src_* cleanly without errors
    assert len(db.fetchall("SELECT id FROM document_access_rules")) >= 2
    assert any(r["id"] == "ws_1" for r in db.fetchall("SELECT id FROM document_working_sets"))
    assert any(
        r["id"] == "wsi_1" for r in db.fetchall("SELECT id FROM document_working_set_items")
    )


# =====================================================================
# 4. PostgreSQL DDL Compatibility (Root Provisioning & Master Upgrader)
# =====================================================================


def _render_psql(stmt: Any) -> str:
    if isinstance(stmt, str):
        return stmt
    if hasattr(stmt, "seq"):
        return "".join(_render_psql(item) for item in stmt.seq)
    if hasattr(stmt, "strings"):
        return ".".join(f'"{s}"' for s in stmt.strings)
    if hasattr(stmt, "string"):
        return str(stmt.string)
    return str(stmt)


class _RecordingPgCursor:
    def __init__(self, log: List[str]) -> None:
        self._log = log
        self.description = None

    def __enter__(self) -> "_RecordingPgCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        self._log.append(_render_psql(query).strip())

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        return None

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return []


class _RecordingPgConn:
    def __init__(self, log: List[str]) -> None:
        self._log = log
        self.autocommit = True
        self.closed = 0

    def cursor(self, *args, **kwargs) -> _RecordingPgCursor:
        return _RecordingPgCursor(self._log)

    def close(self) -> None:
        self.closed = 1


class _FakeMasterFacade:
    def __init__(self, conn: _RecordingPgConn) -> None:
        self.conn = conn
        self.is_postgres = True

    def connect(self) -> None:
        pass


def test_pg_provisioning_creates_m9_tables_only_in_root_and_ensures_enforce_doc_acl(
    monkeypatch: pytest.MonkeyPatch,
):
    pg_url = "postgresql://postgres:secret@localhost:5432/pb_master"
    sql_log: List[str] = []

    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setattr(env, "database_url", pg_url)
    monkeypatch.setattr(
        "projectbrain.core.tenant_manager.psycopg2.connect",
        lambda dsn, *a, **k: _RecordingPgConn(sql_log),
    )

    mgr = ProjectDatabaseManager()
    mgr.bind_master_db(_FakeMasterFacade(_RecordingPgConn(sql_log)))

    mgr.ensure_project_database("acme/pg-m9")
    mgr.ensure_branch_schema("acme/pg-m9", "feat/m9-branch", base_branch="main")
    branch_schema = sanitize_branch_schema_for_project("feat/m9-branch", "main")

    # Master catalog upgrader adds enforce_doc_acl to project_governance_policies
    assert any(
        "ALTER TABLE IF EXISTS project_governance_policies ADD COLUMN IF NOT EXISTS enforce_doc_acl INTEGER NOT NULL DEFAULT 0"
        in s
        for s in sql_log
    )

    # Split log at feature branch creation
    br_idx = next(
        i
        for i, s in enumerate(sql_log)
        if f'CREATE SCHEMA IF NOT EXISTS "{branch_schema}"' in s
    )
    root_phase_sql = sql_log[:br_idx]
    branch_phase_sql = sql_log[br_idx:]

    for tbl in M9_PROJECT_ROOT_TABLES:
        assert any(f"CREATE TABLE IF NOT EXISTS {tbl}" in s for s in root_phase_sql), (
            f"Missing PG root table DDL for {tbl}"
        )
        assert not any(
            f"CREATE TABLE IF NOT EXISTS {tbl}" in s for s in branch_phase_sql
        ), f"M9 root table {tbl} must NOT be created in feature branch schema"

    for idx in M9_INDEXES:
        assert any(f"CREATE INDEX IF NOT EXISTS {idx}" in s for s in root_phase_sql), (
            f"Missing PG root index DDL for {idx}"
        )
