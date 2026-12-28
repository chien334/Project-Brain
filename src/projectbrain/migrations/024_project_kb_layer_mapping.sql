-- ============================================================================
-- Migration 024: Flexible Multi-Layer KB & Document Layout Mapping
-- Dual-dialect ANSI DDL for SQLite 3 and PostgreSQL 16.
--
-- Idempotent column extension on Master DB `master_projects` (applied in
-- Python via core/db.py _ensure_kb_layout_column_on_conn() because SQLite 3
-- lacks ALTER TABLE ... ADD COLUMN IF NOT EXISTS):
--   master_projects:
--     kb_layout_json  TEXT DEFAULT '{}'
-- ============================================================================

SELECT 1;
