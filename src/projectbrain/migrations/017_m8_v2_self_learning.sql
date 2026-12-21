-- ============================================================================
-- Migration 017: M8 v2 Hindsight-Inspired Self-Learning Engine
-- Project Root Tables (SQLite 3 & PostgreSQL 16 dual-compatible ANSI DDL)
-- Mirrored in tenant_manager._V2_PROJECT_ROOT_STATEMENTS -> _ROOT_ONLY_STATEMENTS
-- and registered in core/db.py _PROJECT_ROOT_TABLES.
--
-- Extensions to existing `learned_rule_applications` (applied idempotently in
-- Python via tenant_manager._ensure_m8v2_columns_on_conn() between table and
-- index creation because SQLite 3 lacks ALTER TABLE ... ADD COLUMN IF NOT EXISTS):
--   episode_id  TEXT   (nullable; joins ai_episodes.episode_id)
--   score       REAL   (nullable; normalized retrieval match score)
-- Index `idx_rule_apps_episode` on learned_rule_applications(project_id, episode_id)
-- is created in tenant_manager._V2_PROJECT_ROOT_STATEMENTS after the column upgrade.
-- ============================================================================

-- 1. Metadata-Only AI Execution Ledger (Phase 1)
CREATE TABLE IF NOT EXISTS ai_episodes (
    episode_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    query_hash TEXT NOT NULL,
    retrieved_memory_ids TEXT NOT NULL DEFAULT '[]',
    applied_rule_ids TEXT NOT NULL DEFAULT '[]',
    provider_used TEXT NOT NULL DEFAULT 'local_rag',
    model_used TEXT NOT NULL DEFAULT '',
    fallback_reason TEXT,
    outcome TEXT NOT NULL DEFAULT 'ok',
    source_surface TEXT NOT NULL DEFAULT 'rag',
    actor_username TEXT,
    visibility TEXT NOT NULL DEFAULT 'internal',
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_episodes_proj_ts
    ON ai_episodes(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_episodes_query_hash
    ON ai_episodes(project_id, query_hash);
CREATE INDEX IF NOT EXISTS idx_ai_episodes_outcome
    ON ai_episodes(project_id, outcome, created_at);

-- 2. Structured Failure / Correction Signals (Phase 2)
CREATE TABLE IF NOT EXISTS mistake_episodes (
    mistake_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    episode_id TEXT,
    signal_source TEXT NOT NULL,
    claim_type TEXT NOT NULL DEFAULT 'agent_claim',
    source_surface TEXT NOT NULL DEFAULT 'mcp_tool',
    doc_key TEXT,
    subject TEXT NOT NULL,
    facet TEXT NOT NULL,
    summary TEXT NOT NULL,
    method_and_evidence TEXT DEFAULT '',
    rejected_alternative TEXT DEFAULT '',
    source_memory_ids TEXT NOT NULL DEFAULT '[]',
    severity TEXT NOT NULL DEFAULT 'medium',
    visibility TEXT NOT NULL DEFAULT 'internal',
    status TEXT NOT NULL DEFAULT 'open',
    actor_username TEXT,
    dedup_hash TEXT,
    occurred_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mistake_ep_proj_status
    ON mistake_episodes(project_id, status, occurred_at);
CREATE INDEX IF NOT EXISTS idx_mistake_ep_subject_facet
    ON mistake_episodes(project_id, subject, facet);
CREATE INDEX IF NOT EXISTS idx_mistake_ep_dedup
    ON mistake_episodes(project_id, dedup_hash);

-- 3. Consolidated Atomic Mistake Beliefs (Phase 3)
CREATE TABLE IF NOT EXISTS mistake_observations (
    observation_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__shared__',
    branch TEXT NOT NULL DEFAULT 'main',
    subject TEXT NOT NULL,
    facet TEXT NOT NULL,
    statement TEXT NOT NULL,
    proof_count INTEGER NOT NULL DEFAULT 1,
    source_episode_ids TEXT NOT NULL DEFAULT '[]',
    source_memory_ids TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active',
    visibility TEXT NOT NULL DEFAULT 'internal',
    severity TEXT NOT NULL DEFAULT 'medium',
    proposed_rule_id TEXT,
    simhash TEXT,
    occurred_start BIGINT NOT NULL,
    occurred_end BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mistake_obs_proj_status
    ON mistake_observations(project_id, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_mistake_obs_subj_facet
    ON mistake_observations(project_id, subject, facet, status);

-- 4. Observation Evolution & Backfill Audit Trail (Phase 3)
CREATE TABLE IF NOT EXISTS mistake_observation_history (
    history_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    previous_statement TEXT,
    new_statement TEXT NOT NULL,
    relation TEXT NOT NULL,
    trigger_mistake_id TEXT NOT NULL,
    recorded_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mistake_obs_hist_obs
    ON mistake_observation_history(project_id, observation_id, recorded_at);

-- 5. Living Project Pitfalls & Patterns Page (Phase 4)
CREATE TABLE IF NOT EXISTS project_living_pages (
    page_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__shared__',
    branch TEXT NOT NULL DEFAULT 'main',
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    content_md TEXT NOT NULL DEFAULT '',
    blocks_json TEXT NOT NULL DEFAULT '[]',
    based_on_observation_ids TEXT NOT NULL DEFAULT '[]',
    version INTEGER NOT NULL DEFAULT 1,
    visibility TEXT NOT NULL DEFAULT 'internal',
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, source_id, branch, slug)
);
CREATE INDEX IF NOT EXISTS idx_living_pages_proj_slug
    ON project_living_pages(project_id, slug, updated_at);
