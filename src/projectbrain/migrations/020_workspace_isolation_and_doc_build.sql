-- ============================================================================
-- Migration 020: Per-Project Workspace Isolation, Scoped Memberships &
--                Unified Document Build (Master DB, SQLite 3 & PostgreSQL 16)
--
-- Dual-compatible ANSI DDL for SQLite 3 and PostgreSQL 16.
-- Mirrored in tenant_manager._MASTER_CATALOG_STATEMENTS and registered in
-- core/db.py _MASTER_ONLY_TABLES:
--   - project_memberships
--   - project_doc_build_targets
--   - doc_build_jobs
--
-- Idempotent column extensions to existing Master catalog tables (applied in
-- Python via tenant_manager._ensure_workspace_and_build_columns_on_conn()
-- because SQLite 3 lacks ALTER TABLE ... ADD COLUMN IF NOT EXISTS):
--   master_projects:
--     parent_program            TEXT
--     workspace_root_id         TEXT DEFAULT 'primary'
--     workspace_rel_path        TEXT
--     source_rel_path           TEXT
--     docs_rel_path             TEXT
--     strict_fixed_doc_folders  INTEGER NOT NULL DEFAULT 1
--     sync_uploads_to_disk      INTEGER NOT NULL DEFAULT 1
--   master_project_sources:
--     workspace_root_id         TEXT DEFAULT 'primary'
--     workspace_rel_path        TEXT
--     default_mode              TEXT DEFAULT 'delta'
--     auto_split_docs           INTEGER NOT NULL DEFAULT 1
--     auto_link_sources         INTEGER NOT NULL DEFAULT 1
--     last_job_id               TEXT
--     last_built_at             BIGINT
-- ============================================================================

-- 1. Multi-Project Scoped Memberships ('lead' | 'member' | 'kb_reader' | 'doc_reader')
CREATE TABLE IF NOT EXISTS project_memberships (
    username TEXT NOT NULL,
    project_id TEXT NOT NULL,
    membership_role TEXT NOT NULL DEFAULT 'member', -- 'lead' | 'member' | 'kb_reader' | 'doc_reader'
    granted_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY (username, project_id)
);

CREATE INDEX IF NOT EXISTS idx_proj_memberships_project
    ON project_memberships(project_id, membership_role);
CREATE INDEX IF NOT EXISTS idx_proj_memberships_user
    ON project_memberships(username);

-- 2. Saved Reusable Document Build / Sync Targets
CREATE TABLE IF NOT EXISTS project_doc_build_targets (
    target_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    workspace_root_id TEXT NOT NULL DEFAULT 'primary',
    workspace_rel_path TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    folder_mode TEXT NOT NULL DEFAULT 'taxonomy',   -- 'taxonomy' | 'preserve' | 'flat'
    selected_groups_json TEXT NOT NULL DEFAULT '[]',
    last_synced_at BIGINT,
    last_file_count INTEGER NOT NULL DEFAULT 0,
    last_summary_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pdbt_project_updated
    ON project_doc_build_targets(project_id, updated_at);

-- 3. Async 5-Phase Live SSE Document Build Jobs
CREATE TABLE IF NOT EXISTS doc_build_jobs (
    job_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    target_id TEXT,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    root_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    folder_mode TEXT NOT NULL DEFAULT 'taxonomy',
    selected_groups_json TEXT NOT NULL DEFAULT '[]',
    initial_status TEXT,
    status TEXT NOT NULL DEFAULT 'queued',          -- 'queued' | 'running' | 'cancelling' | 'cancelled' | 'done' | 'failed'
    phase TEXT NOT NULL DEFAULT 'queued',           -- 'queued' | 'scanning' | 'classifying' | 'parsing' | 'indexing' | 'done' | 'failed' | 'cancelled'
    progress_pct INTEGER NOT NULL DEFAULT 0,
    total_files INTEGER NOT NULL DEFAULT 0,
    processed_files INTEGER NOT NULL DEFAULT 0,
    current_file TEXT,
    imported_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    skipped_unchanged_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    skipped_symlinks INTEGER NOT NULL DEFAULT 0,
    skipped_sensitive INTEGER NOT NULL DEFAULT 0,
    folders_created_json TEXT NOT NULL DEFAULT '[]',
    group_summary_json TEXT NOT NULL DEFAULT '{}',
    error_code TEXT,
    error_detail TEXT,
    logs_tail_json TEXT NOT NULL DEFAULT '[]',
    requested_by TEXT NOT NULL,
    requested_role TEXT NOT NULL,
    requested_persona TEXT NOT NULL,
    cancel_requested_at BIGINT,
    cancel_requested_by TEXT,
    started_at BIGINT,
    finished_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dbj_project_created
    ON doc_build_jobs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_dbj_status_created
    ON doc_build_jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_dbj_lock_lookup
    ON doc_build_jobs(project_id, branch, status);
