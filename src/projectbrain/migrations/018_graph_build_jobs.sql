-- ============================================================================
-- Migration 018: Async Graph Build Jobs (Master DB, SQLite 3 & PostgreSQL 16)
-- Supports Dedicated Per-Project Server UI Source Picker & Live Build SSE
-- Registered in core/db.py _MASTER_ONLY_TABLES
-- ============================================================================

CREATE TABLE IF NOT EXISTS graph_build_jobs (
    job_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    root_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'full',          -- 'full' | 'delta' | 'git_dirty'
    auto_split_docs INTEGER NOT NULL DEFAULT 1, -- 1 = true, 0 = false
    auto_link_sources INTEGER NOT NULL DEFAULT 1,
    cluster_communities INTEGER NOT NULL DEFAULT 0,
    batch_group_id TEXT,                        -- nullable; groups multi-repo batch queue
    status TEXT NOT NULL DEFAULT 'queued',      -- 'queued' | 'running' | 'cancelling' | 'cancelled' | 'done' | 'failed'
    phase TEXT NOT NULL DEFAULT 'queued',       -- 'queued' | 'scanning' | 'extracting_ast' | 'splitting_docs' | 'auto_linking' | 'persisting' | 'done' | 'failed' | 'cancelled'
    progress_pct INTEGER NOT NULL DEFAULT 0,    -- 0..100
    total_files INTEGER NOT NULL DEFAULT 0,
    processed_files INTEGER NOT NULL DEFAULT 0,
    current_file TEXT,
    nodes_count INTEGER NOT NULL DEFAULT 0,
    edges_count INTEGER NOT NULL DEFAULT 0,
    docs_split_count INTEGER NOT NULL DEFAULT 0,
    docs_ingested_count INTEGER NOT NULL DEFAULT 0,
    cross_links_count INTEGER NOT NULL DEFAULT 0,
    skipped_symlinks INTEGER NOT NULL DEFAULT 0,
    skipped_sensitive INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    error_detail TEXT,                          -- DLP-masked sanitized message
    logs_tail_json TEXT NOT NULL DEFAULT '[]',  -- bounded ring buffer (last 200 masked entries)
    preview_snapshot_json TEXT,                 -- latest bounded top-N preview snapshot for SSE reconnect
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

CREATE INDEX IF NOT EXISTS idx_gbj_project_created
    ON graph_build_jobs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_gbj_status_created
    ON graph_build_jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_gbj_lock_lookup
    ON graph_build_jobs(project_id, source_id, branch, status);
CREATE INDEX IF NOT EXISTS idx_gbj_batch_group
    ON graph_build_jobs(batch_group_id);