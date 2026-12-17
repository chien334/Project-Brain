"""Verification suite for TASK-V31-01: Migration 014, DMS v2 & Multi-DB Foundation."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, List, Optional, Tuple

import pytest

from projectbrain.core.config import env
from projectbrain.core.db import (
    DB,
    _MASTER_ONLY_TABLES,
    _PROJECT_NO_BRANCH_TABLES,
    _PROJECT_ROOT_TABLES,
    db,
    ensure_doc_versioning_tables,
)
from projectbrain.core.tenant_manager import (
    _DOC_V2_COLUMNS,
    ProjectDatabaseManager,
    _ensure_doc_v2_columns_on_conn,
    _ensure_v2_project_root_tables_on_conn,
    analyze_cross_source_impact,
    sanitize_branch_schema_for_project,
    tenant_context,
    tenant_manager,
)


EXPECTED_GLOBAL_TEMPLATES = {
    "status_report",
    "prd",
    "srs",
    "brd",
    "user_story",
    "gherkin_ac",
    "gap_analysis",
    "api_contract",
    "change_request",
    "adr",
    "test_plan",
    "uat_checklist",
    "release_notes",
    "roadmap",
}

EXPECTED_NEW_PROJECT_ROOT_TABLES = {
    "document_reviews",
    "document_comments",
    "document_baselines",
    "document_baseline_items",
    "governance_audit_logs",
    "requirements",
    "requirement_revisions",
    "requirement_links",
    "uat_cycles",
    "uat_executions",
    "release_waivers",
    "ai_feedback_records",
    "learned_knowledge_rules",
    "learned_rule_applications",
    "learned_rule_votes",
}


def _reset_db_to_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi_db: bool = True) -> Path:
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
# 1. Clean Migration 014 & ANSI Compliance + Seeded __global__ Templates
# =====================================================================


def test_clean_migration_014_and_seeded_global_templates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db_to_tmp(tmp_path, monkeypatch, multi_db=True)
    db.connect()

    mig_sql_path = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "projectbrain"
        / "migrations"
        / "014_doc_versioning_v2_and_stakeholders.sql"
    )
    sql_text = mig_sql_path.read_text(encoding="utf-8")
    upper_sql = sql_text.upper()
    assert "INSERT OR REPLACE" not in upper_sql
    assert "AUTOINCREMENT" not in upper_sql
    assert "$$" not in sql_text

    # Recorded in _migrations
    applied = {
        r["name"]
        for r in db.fetchall("SELECT name FROM _migrations")
    }
    assert "014_doc_versioning_v2_and_stakeholders.sql" in applied

    # Master tables + 15 root tables exist on Master DB
    tables = _sqlite_tables(db.conn)
    for tbl in (
        "project_governance_policies",
        "account_persona_profiles",
        "document_templates",
        "v3_rca_incidents",
        *EXPECTED_NEW_PROJECT_ROOT_TABLES,
    ):
        assert tbl in tables, f"Missing table {tbl} after migration 014"

    # Composite indexes exist
    indexes = _sqlite_indexes(db.conn)
    for idx in (
        "idx_doc_reviews_lookup",
        "idx_doc_comments_doc_scope",
        "idx_doc_baselines_proj",
        "idx_baseline_items_doc_lookup",
        "idx_gov_audit_doc",
        "idx_requirements_proj_status",
        "idx_requirements_doc_anchor",
        "idx_req_links_req",
        "idx_uat_cycles_proj",
        "idx_uat_exec_cycle_rca",
        "idx_uat_exec_req",
        "idx_release_waivers_tag",
        "idx_feedback_proj_status",
        "idx_feedback_submitter",
        "idx_feedback_doc_anchor",
        "idx_learned_rules_active",
        "idx_learned_rules_doc",
        "idx_learned_rules_contributor",
        "idx_rule_apps_rule",
        "idx_rule_votes_rule",
        "idx_doc_units_version",
        "idx_doc_versions_scope_status",
    ):
        assert idx in indexes, f"Missing index {idx} after migration 014"

    # Built-in __global__ templates seeded
    tpl_rows = db.fetchall(
        "SELECT id, project_id, template_key, is_builtin FROM document_templates WHERE project_id = ?",
        ("__global__",),
    )
    keys = {r["template_key"] for r in tpl_rows}
    assert EXPECTED_GLOBAL_TEMPLATES.issubset(keys)
    assert all(r["is_builtin"] == 1 for r in tpl_rows)

    # Running run_migrations again is a clean idempotent no-op
    db.run_migrations()
    tpl_rows_after = db.fetchall(
        "SELECT template_key FROM document_templates WHERE project_id = ?",
        ("__global__",),
    )
    assert len(tpl_rows_after) == len(tpl_rows)

    # Querying __global__ templates must NEVER provision pb_proj___global__
    proj_rows = db.fetchall("SELECT project_id FROM master_projects")
    assert all(r["project_id"] != "__global__" for r in proj_rows)


# =====================================================================
# 2. Legacy v3.0 SQLite DB Upgrade (009..013 -> v3.1)
# =====================================================================


def test_legacy_v30_sqlite_upgrade_idempotent(tmp_path: Path):
    legacy_db_path = tmp_path / "legacy_v30.sqlite"
    conn = sqlite3.connect(str(legacy_db_path), isolation_level=None)
    conn.row_factory = sqlite3.Row

    # Create legacy 009 document_versions (4-col UNIQUE, no source_id / no v2 cols)
    conn.executescript(
        """
        CREATE TABLE document_versions (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            doc_key TEXT NOT NULL,
            version TEXT NOT NULL,
            parent_version TEXT,
            base_branch TEXT,
            filename TEXT NOT NULL,
            file_sha256 TEXT NOT NULL,
            total_units INTEGER DEFAULT 0,
            reused_units INTEGER DEFAULT 0,
            new_units INTEGER DEFAULT 0,
            deleted_units INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active',
            created_at BIGINT NOT NULL,
            UNIQUE(project_id, branch, doc_key, version)
        );
        CREATE TABLE document_units (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            doc_key TEXT NOT NULL,
            version TEXT NOT NULL,
            unit_index INTEGER NOT NULL,
            unit_type TEXT NOT NULL,
            unit_title TEXT,
            unit_sha256 TEXT NOT NULL,
            markdown_text TEXT NOT NULL,
            memory_ids_json TEXT DEFAULT '[]'
        );
        CREATE TABLE master_shared_doc_bindings (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            doc_key TEXT NOT NULL,
            target_source_id TEXT NOT NULL DEFAULT '*',
            pinned_version TEXT,
            binding_role TEXT DEFAULT 'reference',
            priority DOUBLE PRECISION DEFAULT 1.0,
            status TEXT DEFAULT 'active',
            created_at BIGINT NOT NULL,
            updated_at BIGINT NOT NULL,
            UNIQUE(project_id, doc_key, target_source_id)
        );
        CREATE TABLE v3_rca_incidents (
            incident_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            signature_hash TEXT NOT NULL,
            fault_domain TEXT NOT NULL,
            normalized_signature TEXT NOT NULL,
            ticket_refs_json TEXT DEFAULT '[]',
            occurrence_count INTEGER DEFAULT 1,
            last_run_id TEXT,
            self_heal_hint TEXT,
            metadata_json TEXT DEFAULT '{}',
            first_seen_at BIGINT NOT NULL,
            last_seen_at BIGINT NOT NULL,
            UNIQUE(project_id, signature_hash)
        );
        INSERT INTO document_versions (
            id, project_id, branch, doc_key, version, filename, file_sha256,
            total_units, status, created_at
        ) VALUES (
            'dv_legacy_1', 'proj_legacy', 'main', 'spec-auth', 'v1',
            'auth.md', 'sha_legacy', 3, 'active', 1700000000000
        );
        """
    )

    # First upgrade pass
    _ensure_doc_v2_columns_on_conn(conn, is_pg=False)
    _ensure_v2_project_root_tables_on_conn(conn, is_pg=False)

    # Second pass must be 100% idempotent
    _ensure_doc_v2_columns_on_conn(conn, is_pg=False)
    _ensure_v2_project_root_tables_on_conn(conn, is_pg=False)

    dv_cols = _sqlite_cols(conn, "document_versions")
    for col_name, _ in _DOC_V2_COLUMNS:
        assert col_name in dv_cols, f"Missing v2 column {col_name}"
    assert {"source_id", "scope", "doc_role"}.issubset(dv_cols)

    # Existing legacy row preserved with source_id defaulted to '__default__'
    row = conn.execute(
        "SELECT * FROM document_versions WHERE id = 'dv_legacy_1'"
    ).fetchone()
    assert row is not None
    assert row["doc_key"] == "spec-auth"
    assert row["source_id"] == "__default__"
    assert row["approval_status"] == "auto_approved"

    # master_shared_doc_bindings upgraded
    sb_cols = _sqlite_cols(conn, "master_shared_doc_bindings")
    assert {"resolution_mode", "baseline_tag"}.issubset(sb_cols)

    # v3_rca_incidents upgraded
    rca_cols = _sqlite_cols(conn, "v3_rca_incidents")
    assert {"severity", "status", "resolved_at", "uat_execution_id"}.issubset(rca_cols)

    # All 15 v3.1 project-root tables created
    tables = _sqlite_tables(conn)
    assert EXPECTED_NEW_PROJECT_ROOT_TABLES.issubset(tables)

    # Upgraded 5-col UNIQUE allows same (doc_key, version) in '__shared__' alongside '__default__'
    conn.execute(
        """
        INSERT INTO document_versions (
            id, project_id, branch, doc_key, version, filename, file_sha256,
            total_units, status, created_at, source_id, scope
        ) VALUES (
            'dv_shared_1', 'proj_legacy', 'main', 'spec-auth', 'v1',
            'auth-shared.md', 'sha_shared', 5, 'active', 1700000001000, '__shared__', 'project_shared'
        )
        """
    )
    cnt = conn.execute(
        "SELECT COUNT(*) FROM document_versions WHERE project_id='proj_legacy' AND doc_key='spec-auth' AND version='v1'"
    ).fetchone()[0]
    assert cnt == 2

    conn.close()


def test_open_pre_v31_tenant_sqlite_upgrades_columns_before_creating_indexes(tmp_path: Path):
    """Opening a pre-v3.1 tenant SQLite file must add v2 columns before creating v2 indexes."""
    legacy_root = tmp_path / "pb_root_pre_v31.sqlite"
    seed = sqlite3.connect(str(legacy_root), isolation_level=None)
    seed.executescript(
        """
        CREATE TABLE document_versions (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            doc_key TEXT NOT NULL,
            version TEXT NOT NULL,
            parent_version TEXT,
            base_branch TEXT,
            filename TEXT NOT NULL,
            file_sha256 TEXT NOT NULL,
            total_units INTEGER DEFAULT 0,
            reused_units INTEGER DEFAULT 0,
            new_units INTEGER DEFAULT 0,
            deleted_units INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active',
            created_at BIGINT NOT NULL,
            UNIQUE(project_id, branch, doc_key, version)
        );
        CREATE TABLE document_units (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            doc_key TEXT NOT NULL,
            version TEXT NOT NULL,
            unit_index INTEGER NOT NULL,
            unit_type TEXT NOT NULL,
            unit_title TEXT,
            unit_sha256 TEXT NOT NULL,
            markdown_text TEXT NOT NULL,
            memory_ids_json TEXT DEFAULT '[]'
        );
        CREATE TABLE v3_rca_incidents (
            incident_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            signature_hash TEXT NOT NULL,
            fault_domain TEXT NOT NULL,
            normalized_signature TEXT NOT NULL,
            ticket_refs_json TEXT DEFAULT '[]',
            occurrence_count INTEGER DEFAULT 1,
            last_run_id TEXT,
            self_heal_hint TEXT,
            metadata_json TEXT DEFAULT '{}',
            first_seen_at BIGINT NOT NULL,
            last_seen_at BIGINT NOT NULL,
            UNIQUE(project_id, signature_hash)
        );
        """
    )
    seed.close()

    conn = tenant_manager._open_sqlite_tenant_conn(str(legacy_root), include_root=True)
    try:
        assert "approval_status" in _sqlite_cols(conn, "document_versions")
        assert "status" in _sqlite_cols(conn, "v3_rca_incidents")
        assert "severity" in _sqlite_cols(conn, "v3_rca_incidents")
        indexes = _sqlite_indexes(conn)
        assert "idx_doc_versions_scope_status" in indexes
        assert "idx_doc_units_version" in indexes
        assert "idx_v3_rca_proj_status" in indexes
    finally:
        conn.close()


# =====================================================================
# 3. UNIQUE(project_id, source_id, branch, doc_key, version) Isolation
# =====================================================================


def test_unique_5col_allows_default_and_shared_without_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db_to_tmp(tmp_path, monkeypatch, multi_db=True)
    db.connect()
    tenant_manager.ensure_project_database("acme/dms")

    now_ms = int(time.time() * 1000)
    with tenant_context("acme/dms", "main", source_id="__default__"):
        ensure_doc_versioning_tables()
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                status, created_at, source_id, scope, title, approval_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "dv_def_1",
                "acme/dms",
                "main",
                "architecture",
                "v1",
                "arch-default.md",
                "sha_def",
                "active",
                now_ms,
                "__default__",
                "source",
                "Default Arch",
                "auto_approved",
            ),
        )
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                status, created_at, source_id, scope, title, approval_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "dv_shr_1",
                "acme/dms",
                "main",
                "architecture",
                "v1",
                "arch-shared.md",
                "sha_shr",
                "active",
                now_ms + 1,
                "__shared__",
                "project_shared",
                "Shared Arch",
                "approved",
            ),
        )

        rows = db.fetchall(
            "SELECT id, source_id, scope, title, approval_status FROM document_versions "
            "WHERE project_id = ? AND doc_key = ? AND version = ? ORDER BY source_id ASC",
            ("acme/dms", "architecture", "v1"),
        )
        assert len(rows) == 2
        assert {r["source_id"] for r in rows} == {"__default__", "__shared__"}

        # Duplicate in same source_id MUST fail UNIQUE constraint
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """
                INSERT INTO document_versions (
                    id, project_id, branch, doc_key, version, filename, file_sha256,
                    status, created_at, source_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "dv_shr_dup",
                    "acme/dms",
                    "main",
                    "architecture",
                    "v1",
                    "arch-dup.md",
                    "sha_dup",
                    "draft",
                    now_ms + 2,
                    "__shared__",
                ),
            )


# =====================================================================
# 4. Quote-Aware translate_query()
# =====================================================================


def test_translate_query_quote_aware_preserves_literal_question_marks():
    pg_db = DB()
    pg_db.is_postgres = True

    sql = (
        "SELECT * FROM document_comments "
        "WHERE project_id = ? AND body = 'Why? Isn''t this ok?' "
        'AND "meta?col" = ? AND status = ?'
    )
    translated = pg_db.translate_query(sql)
    assert translated == (
        "SELECT * FROM document_comments "
        "WHERE project_id = %s AND body = 'Why? Isn''t this ok?' "
        'AND "meta?col" = %s AND status = %s'
    )

    # SQLite mode leaves SQL untouched
    sqlite_db = DB()
    sqlite_db.is_postgres = False
    assert sqlite_db.translate_query(sql) == sql


# =====================================================================
# 5. PostgreSQL Overlay View Column Ordering & source_id Guard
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


def test_pg_overlay_views_append_v2_cols_after_resolved_tier_and_match_source_id(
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

    mgr.ensure_project_database("acme/pgv2")
    mgr.ensure_branch_schema("acme/pgv2", "feat/dms-v2", base_branch="main")
    expected_schema = sanitize_branch_schema_for_project("feat/dms-v2", "main")

    # Locate v_resolved_document_versions DDL
    doc_view_ddls = [
        s
        for s in sql_log
        if f'CREATE OR REPLACE VIEW "{expected_schema}".v_resolved_document_versions' in s
    ]
    assert len(doc_view_ddls) == 1
    doc_view_sql = doc_view_ddls[0]

    # Verify original columns up to resolved_tier appear before v2 columns
    branch_select, root_select = doc_view_sql.split("UNION ALL", 1)
    idx_resolved_tier = branch_select.index("'branch' AS resolved_tier")
    for legacy_col in (
        "id",
        "project_id",
        "branch",
        "doc_key",
        "version",
        "status",
        "created_at",
    ):
        assert branch_select.index(legacy_col) < idx_resolved_tier
    for v2_col in (
        "source_id",
        "scope",
        "doc_role",
        "title",
        "approval_status",
        "raw_blob_path",
        "updated_at",
    ):
        assert branch_select.index(v2_col) > idx_resolved_tier, (
            f"Column {v2_col} must appear strictly AFTER resolved_tier"
        )

    assert "AND b.source_id = r.source_id" in root_select

    # Verify v_resolved_document_units also includes source_id guard & post-resolved_tier cols
    unit_view_ddls = [
        s
        for s in sql_log
        if f'CREATE OR REPLACE VIEW "{expected_schema}".v_resolved_document_units' in s
    ]
    assert len(unit_view_ddls) == 1
    assert "AND b.source_id = r.source_id" in unit_view_ddls[0]
    assert unit_view_ddls[0].index("u.source_id") > unit_view_ddls[0].index(
        "'branch' AS resolved_tier"
    )

    # Verify v3_rca_incidents is ONLY created during pb_root init, NOT in branch schema
    br_marker_idx = next(
        i
        for i, s in enumerate(sql_log)
        if f'CREATE SCHEMA IF NOT EXISTS "{expected_schema}"' in s
    )
    branch_phase_sql = sql_log[br_marker_idx:]
    assert not any(
        "CREATE TABLE IF NOT EXISTS v3_rca_incidents" in s for s in branch_phase_sql
    )


# =====================================================================
# 6. Multi-DB Routing: _MASTER_ONLY_TABLES, _PROJECT_ROOT_TABLES & Fanout
# =====================================================================


def test_multidb_routing_and_root_only_fanout_skips_branch_and_source_schemas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db_to_tmp(tmp_path, monkeypatch, multi_db=True)
    db.connect()

    # Check table classification constants
    for tbl in (
        "account_persona_profiles",
        "document_templates",
        "project_governance_policies",
    ):
        assert tbl in _MASTER_ONLY_TABLES
    assert "v3_rca_incidents" in _PROJECT_ROOT_TABLES
    assert "v3_rca_incidents" not in _PROJECT_NO_BRANCH_TABLES
    for tbl in EXPECTED_NEW_PROJECT_ROOT_TABLES:
        assert tbl in _PROJECT_ROOT_TABLES

    # Provision project + feature branch + sub-source
    tenant_manager.ensure_project_database("acme/route")
    tenant_manager.ensure_branch_schema("acme/route", "feat/ui-v2", base_branch="main")
    tenant_manager.register_project_source("acme/route", "backend-api")

    root_conn, _, _, _ = tenant_manager.get_tenant_connection("acme/route", "main")
    br_conn, _, _, _ = tenant_manager.get_tenant_connection("acme/route", "feat/ui-v2")
    src_conn, _, _, _ = tenant_manager.get_tenant_connection(
        "acme/route", "main", source_id="backend-api"
    )

    root_tables = _sqlite_tables(root_conn)
    br_tables = _sqlite_tables(br_conn)
    src_tables = _sqlite_tables(src_conn)

    # Root has all 15 new root tables + v3_rca_incidents
    assert EXPECTED_NEW_PROJECT_ROOT_TABLES.issubset(root_tables)
    assert "v3_rca_incidents" in root_tables

    # Non-root branch & sub-source schemas do NOT have project-root tables or v3_rca_incidents
    for tbl in ("v3_rca_incidents", "requirements", "document_reviews", "uat_cycles", "ai_feedback_records"):
        assert tbl not in br_tables
        assert tbl not in src_tables

    # Insert into project-root tables via db.execute (even while scoped to a feature branch!)
    now_ms = int(time.time() * 1000)
    with tenant_context("acme/route", "feat/ui-v2"):
        db.execute(
            """
            INSERT INTO requirements (
                id, project_id, branch, req_code, title, priority, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("req_1", "acme/route", "feat/ui-v2", "REQ-001", "Auth Login", "P0", "approved", now_ms, now_ms),
        )
        db.execute(
            """
            INSERT INTO v3_rca_incidents (
                incident_id, project_id, signature_hash, fault_domain, normalized_signature,
                severity, status, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("rca_1", "acme/route", "sig_abc", "auth", "401 token expired", "critical", "open", now_ms, now_ms),
        )

    # Verify rows landed physically in pb_root.sqlite
    assert (
        root_conn.execute("SELECT COUNT(*) FROM requirements WHERE id='req_1'").fetchone()[0]
        == 1
    )
    assert (
        root_conn.execute("SELECT COUNT(*) FROM v3_rca_incidents WHERE incident_id='rca_1'").fetchone()[0]
        == 1
    )

    # Unfiltered fanout query WITHOUT project_id must skip pb_br_* and pb_src_* without UndefinedTable/no such table!
    all_reqs = db.fetchall("SELECT id, req_code FROM requirements")
    assert any(r["id"] == "req_1" for r in all_reqs)

    all_rcas = db.fetchall("SELECT incident_id, severity, status FROM v3_rca_incidents")
    assert any(r["incident_id"] == "rca_1" and r["severity"] == "critical" for r in all_rcas)

    # Master-only table writes land in Master DB even under active tenant_context
    with tenant_context("acme/route", "main"):
        db.execute(
            """
            INSERT INTO project_governance_policies (
                project_id, require_doc_approval, updated_by, updated_at
            ) VALUES (?, ?, ?, ?)
            """,
            ("acme/route", 1, "admin", now_ms),
        )
    assert (
        db.conn.execute(
            "SELECT require_doc_approval FROM project_governance_policies WHERE project_id='acme/route'"
        ).fetchone()[0]
        == 1
    )


# =====================================================================
# 7. Extracted analyze_cross_source_impact()
# =====================================================================


def test_analyze_cross_source_impact_propagates_hops_drift_and_shared_bindings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_db_to_tmp(tmp_path, monkeypatch, multi_db=True)
    db.connect()

    tenant_manager.ensure_project_database("acme/shop")
    tenant_manager.register_project_source("acme/shop", "web-ui")
    tenant_manager.register_project_source("acme/shop", "api-gateway")
    tenant_manager.register_project_source("acme/shop", "billing-svc")

    tenant_manager.upsert_cross_source_relation(
        project_id="acme/shop",
        src_source_id="web-ui",
        dst_source_id="api-gateway",
        relation_type="calls_api",
        contract_key="POST /api/v1/orders",
        status="active",
    )
    tenant_manager.upsert_cross_source_relation(
        project_id="acme/shop",
        src_source_id="api-gateway",
        dst_source_id="billing-svc",
        relation_type="emits_event",
        contract_key="OrderCreatedEvent",
        status="drifted",
    )
    binding = tenant_manager.bind_shared_doc(
        project_id="acme/shop",
        doc_key="orders-openapi",
        target_source_id="*",
        pinned_version="v2",
        resolution_mode="pinned_version",
        baseline_tag="v3.1.0",
    )
    assert binding["resolution_mode"] == "pinned_version"
    assert binding["baseline_tag"] == "v3.1.0"

    impact = analyze_cross_source_impact(
        project_id="acme/shop",
        target="/api/v1/orders",
        source_id="web-ui",
        branch="main",
        relation_depth=2,
    )
    assert impact["status"] == "ok"
    assert impact["project_id"] == "acme/shop"
    assert impact["affected_sources"] == ["api-gateway", "billing-svc", "web-ui"]
    assert len(impact["direct_relations"]) == 1
    assert len(impact["propagated_relations"]) == 2
    assert len(impact["drifted_relations"]) == 1
    assert impact["drifted_relations"][0]["contract_key"] == "OrderCreatedEvent"
    assert any(b["doc_key"] == "orders-openapi" for b in impact["shared_doc_bindings"])
