-- ============================================================================
-- Migration 021: QC Multi-Member Compare, Translation Studio & Template Hub
-- Dual-dialect ANSI DDL for SQLite 3 and PostgreSQL 16.
--
-- Note: 13 additive columns on Master DB `document_templates` are applied
-- idempotently via tenant_manager._ensure_template_hub_columns_on_conn()
-- because SQLite 3 lacks ALTER TABLE ... ADD COLUMN IF NOT EXISTS:
--   format_type       TEXT NOT NULL DEFAULT 'markdown'
--   category          TEXT NOT NULL DEFAULT 'general'
--   original_filename TEXT DEFAULT ''
--   file_storage_key  TEXT DEFAULT ''
--   file_sha256       TEXT DEFAULT ''
--   file_size_bytes   BIGINT NOT NULL DEFAULT 0
--   schema_json       TEXT NOT NULL DEFAULT '{}'
--   sample_preview_md TEXT NOT NULL DEFAULT ''
--   is_default        INTEGER NOT NULL DEFAULT 0
--   is_active         INTEGER NOT NULL DEFAULT 1
--   version           INTEGER NOT NULL DEFAULT 1
--   tags_json         TEXT NOT NULL DEFAULT '[]'
--   updated_by        TEXT NOT NULL DEFAULT 'system'
--
-- Project-root tables (registered in core/db.py _PROJECT_ROOT_TABLES and
-- core/tenant_manager.py _V2_PROJECT_ROOT_STATEMENTS):
--   - qc_testcase_sets
--   - qc_testcase_comparisons
--   - translation_glossary
--   - translation_jobs
-- ============================================================================

CREATE TABLE IF NOT EXISTS qc_testcase_sets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    source_id TEXT NOT NULL DEFAULT '__default__',
    title TEXT NOT NULL,
    author_member TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'upload',        -- upload | ai_generated | uat_cycle | merged_golden
    source_filename TEXT DEFAULT '',
    source_ref TEXT DEFAULT '',
    template_id TEXT,
    testcases_json TEXT NOT NULL DEFAULT '[]',
    testcase_count INTEGER NOT NULL DEFAULT 0,
    header_mapping_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qc_tc_sets_proj_branch
    ON qc_testcase_sets(project_id, branch, created_at);
CREATE INDEX IF NOT EXISTS idx_qc_tc_sets_member
    ON qc_testcase_sets(project_id, author_member);

CREATE TABLE IF NOT EXISTS qc_testcase_comparisons (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    source_id TEXT NOT NULL DEFAULT '__default__',
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed',          -- completed | resolving | merged | pushed_uat
    similarity_threshold REAL NOT NULL DEFAULT 0.65,
    match_strategy TEXT NOT NULL DEFAULT 'hybrid_deterministic',
    members_json TEXT NOT NULL DEFAULT '[]',
    summary_metrics_json TEXT NOT NULL DEFAULT '{}',
    clusters_json TEXT NOT NULL DEFAULT '[]',
    resolutions_json TEXT NOT NULL DEFAULT '{}',
    merged_set_id TEXT,
    target_cycle_id TEXT,
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qc_cmp_proj_branch
    ON qc_testcase_comparisons(project_id, branch, created_at);
CREATE INDEX IF NOT EXISTS idx_qc_cmp_status
    ON qc_testcase_comparisons(project_id, status);

CREATE TABLE IF NOT EXISTS translation_glossary (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_term TEXT NOT NULL,
    target_term TEXT NOT NULL DEFAULT '',
    source_lang TEXT NOT NULL DEFAULT 'auto',
    target_lang TEXT NOT NULL DEFAULT 'vi',
    do_not_translate INTEGER NOT NULL DEFAULT 0,
    context_note TEXT NOT NULL DEFAULT '',
    domain_role TEXT NOT NULL DEFAULT 'general',       -- technical_spec | business_pm | qa_testcase | general
    case_sensitive INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL DEFAULT 'system',
    updated_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, source_lang, target_lang, source_term, domain_role)
);
CREATE INDEX IF NOT EXISTS idx_trans_glossary_lookup
    ON translation_glossary(project_id, source_lang, target_lang, is_active);

CREATE TABLE IF NOT EXISTS translation_jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    source_id TEXT NOT NULL DEFAULT '__default__',
    input_type TEXT NOT NULL,                          -- text | file | dms_doc
    source_lang TEXT NOT NULL DEFAULT 'auto',
    detected_source_lang TEXT,
    target_lang TEXT NOT NULL,
    tone_preset TEXT NOT NULL DEFAULT 'technical_spec',
    glossary_terms_applied INTEGER NOT NULL DEFAULT 0,
    source_filename TEXT DEFAULT '',
    source_doc_key TEXT,
    source_doc_version TEXT,
    saved_doc_key TEXT,
    saved_doc_version TEXT,
    output_mode TEXT NOT NULL DEFAULT 'replace',       -- replace | bilingual_side_by_side | markdown
    output_format TEXT NOT NULL DEFAULT 'md',          -- md | txt | csv | docx | xlsx | pptx
    output_artifact_key TEXT DEFAULT '',
    output_sha256 TEXT DEFAULT '',
    output_size_bytes BIGINT NOT NULL DEFAULT 0,
    source_char_count INTEGER NOT NULL DEFAULT 0,
    translated_char_count INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 1,
    continuations_used INTEGER NOT NULL DEFAULT 0,
    provider_used TEXT NOT NULL DEFAULT '',
    model_used TEXT NOT NULL DEFAULT '',
    fallback_reason TEXT,
    is_partial_offline INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'completed',          -- queued | running | completed | partial | failed
    error_detail TEXT,
    source_preview TEXT NOT NULL DEFAULT '',
    translated_preview TEXT NOT NULL DEFAULT '',
    warnings_json TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trans_jobs_proj_created
    ON translation_jobs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_trans_jobs_doc
    ON translation_jobs(project_id, source_doc_key, source_doc_version);
