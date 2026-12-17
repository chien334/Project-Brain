-- 015_doc_acl_and_working_sets.sql
-- Module M9: Document-Level ACL, Fast Discovery Triage & Scoped Working Sets.
-- Cross-dialect SQLite & PostgreSQL ANSI DDL (pure ANSI SQL statements).
-- Project Root tables (also mirrored in tenant_manager._V2_PROJECT_ROOT_STATEMENTS -> _ROOT_ONLY_STATEMENTS):
--   document_access_rules, document_working_sets, document_working_set_items.
-- Note: project_governance_policies.enforce_doc_acl (INTEGER NOT NULL DEFAULT 0) is ensured
-- idempotently on Master DB via tenant_manager._ensure_doc_v2_columns_on_conn().

CREATE TABLE IF NOT EXISTS document_access_rules (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_value TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_value TEXT NOT NULL,
    effect TEXT NOT NULL DEFAULT 'allow',
    access_level TEXT NOT NULL DEFAULT 'read',
    granted_by_username TEXT NOT NULL DEFAULT 'system',
    notes TEXT DEFAULT '',
    expires_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, subject_type, subject_value, target_type, target_value, effect)
);
CREATE INDEX IF NOT EXISTS idx_doc_acl_proj_subj
    ON document_access_rules(project_id, subject_type, subject_value, effect);
CREATE INDEX IF NOT EXISTS idx_doc_acl_proj_target
    ON document_access_rules(project_id, target_type, target_value);

CREATE TABLE IF NOT EXISTS document_working_sets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    owner_username TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    source_id TEXT,
    branch TEXT NOT NULL DEFAULT 'main',
    is_active INTEGER NOT NULL DEFAULT 0,
    is_shared INTEGER NOT NULL DEFAULT 0,
    max_docs_limit INTEGER NOT NULL DEFAULT 50,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, owner_username, name)
);
CREATE INDEX IF NOT EXISTS idx_working_sets_owner
    ON document_working_sets(project_id, owner_username, is_active);

CREATE TABLE IF NOT EXISTS document_working_set_items (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    working_set_id TEXT NOT NULL,
    doc_key TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    pinned_version TEXT,
    relevance_score DOUBLE PRECISION DEFAULT 0.0,
    added_reason TEXT DEFAULT '',
    added_at BIGINT NOT NULL,
    UNIQUE(working_set_id, source_id, doc_key)
);
CREATE INDEX IF NOT EXISTS idx_ws_items_set
    ON document_working_set_items(project_id, working_set_id);
