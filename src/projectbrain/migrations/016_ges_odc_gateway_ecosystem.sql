-- ============================================================================
-- Migration 016: GES ODC Local AI Gateway & Hierarchical IAM Ecosystem
-- Master DB ONLY (SQLite 3 & PostgreSQL 16 dual-compatible)
-- ============================================================================

-- 1. Extensions to existing `mcp_accounts` (applied idempotently in Python
--    via gateway.schema.ensure_gateway_schema() because SQLite 3 does not
--    support ALTER TABLE ... ADD COLUMN IF NOT EXISTS):
--   managed_by          TEXT
--   role_preset         TEXT
--   primary_project_id  TEXT
--   disabled_at         BIGINT
--   disabled_by         TEXT
--   disabled_reason     TEXT

-- 2. Project-Level AI, Quota, Key TTL & DLP Ceilings (Admin-managed)
CREATE TABLE IF NOT EXISTS project_policies (
    project_id TEXT PRIMARY KEY,
    display_name TEXT,
    allow_all_models INTEGER NOT NULL DEFAULT 0,
    allowed_models_json TEXT NOT NULL DEFAULT '[]',
    max_rpm_limit INTEGER,
    max_tpm_limit INTEGER,
    max_daily_token_limit BIGINT,
    project_daily_token_limit BIGINT,
    max_concurrent_requests INTEGER NOT NULL DEFAULT 2,
    max_key_ttl_days INTEGER NOT NULL DEFAULT 30,
    block_secrets INTEGER NOT NULL DEFAULT 1,
    block_db_passwords INTEGER NOT NULL DEFAULT 0,
    block_jwt_tokens INTEGER NOT NULL DEFAULT 0,
    custom_dlp_patterns_json TEXT NOT NULL DEFAULT '[]',
    updated_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

-- 3. Per-User LLM Policies (strictly <= project_policies ceiling for PM-managed users)
CREATE TABLE IF NOT EXISTS user_llm_policies (
    username TEXT PRIMARY KEY,
    llm_enabled INTEGER NOT NULL DEFAULT 1,
    allowed_models_json TEXT,
    rpm_limit INTEGER,
    tpm_limit INTEGER,
    daily_token_limit BIGINT,
    max_concurrent_requests INTEGER,
    notes TEXT,
    updated_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

-- 4. OAuth CSRF Double-Submit Nonce Challenges (hashed only)
CREATE TABLE IF NOT EXISTS oauth_csrf_tokens (
    token_hash TEXT PRIMARY KEY,
    nonce_hash TEXT NOT NULL,
    flow TEXT NOT NULL,
    context_hash TEXT,
    expires_at BIGINT NOT NULL,
    used_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_csrf_expires ON oauth_csrf_tokens(expires_at);

-- 5. OAuth 2.0 Authorization Codes (PKCE S256, single-use, hashed only)
CREATE TABLE IF NOT EXISTS oauth_codes (
    code_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT NOT NULL,
    device_id TEXT,
    client_type TEXT,
    project_id TEXT,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_codes_username ON oauth_codes(username);
CREATE INDEX IF NOT EXISTS idx_oauth_codes_expires ON oauth_codes(expires_at);

-- 6. RFC 8628 Device Authorization Codes
CREATE TABLE IF NOT EXISTS oauth_device_codes (
    id TEXT PRIMARY KEY,
    device_code_hash TEXT UNIQUE NOT NULL,
    user_code TEXT UNIQUE NOT NULL,
    client_id TEXT NOT NULL,
    username TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    device_id TEXT,
    client_type TEXT,
    interval_seconds INTEGER NOT NULL DEFAULT 5,
    slow_down_count INTEGER NOT NULL DEFAULT 0,
    last_polled_at BIGINT,
    decided_at BIGINT,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_device_user_code ON oauth_device_codes(user_code);
CREATE INDEX IF NOT EXISTS idx_oauth_device_username ON oauth_device_codes(username);
CREATE INDEX IF NOT EXISTS idx_oauth_device_expires ON oauth_device_codes(expires_at);

-- 7. OAuth Refresh Token Families (Rotation + Reuse Detection)
CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
    token_id TEXT PRIMARY KEY,
    token_hash TEXT UNIQUE NOT NULL,
    family_id TEXT NOT NULL,
    parent_id TEXT,
    username TEXT NOT NULL,
    project_id TEXT,
    device_id TEXT,
    client_type TEXT,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT,
    revoked_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_rt_family ON oauth_refresh_tokens(family_id);
CREATE INDEX IF NOT EXISTS idx_oauth_rt_username ON oauth_refresh_tokens(username);
CREATE INDEX IF NOT EXISTS idx_oauth_rt_expires ON oauth_refresh_tokens(expires_at);

-- 8. Issued Gateway Access Keys (`pb_gw_*`, hashed only)
CREATE TABLE IF NOT EXISTS gateway_keys (
    key_id TEXT PRIMARY KEY,
    key_alias TEXT UNIQUE NOT NULL,
    key_prefix TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    username TEXT NOT NULL,
    project_id TEXT,
    family_id TEXT,
    refresh_token_id TEXT,
    device_id TEXT,
    client_type TEXT,
    issued_by TEXT,
    expires_at BIGINT NOT NULL,
    last_used_at BIGINT,
    revoked_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gateway_keys_username ON gateway_keys(username);
CREATE INDEX IF NOT EXISTS idx_gateway_keys_family ON gateway_keys(family_id);
CREATE INDEX IF NOT EXISTS idx_gateway_keys_project ON gateway_keys(project_id);
CREATE INDEX IF NOT EXISTS idx_gateway_keys_expires ON gateway_keys(expires_at);

-- 9. Local LLM Upstream Registry (e.g., Mac Mini M5 Pro LM Studio Server)
CREATE TABLE IF NOT EXISTS gateway_upstreams (
    upstream_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    provider_type TEXT NOT NULL DEFAULT 'lmstudio',
    base_url TEXT NOT NULL,
    api_key_enc TEXT,
    max_concurrent_requests INTEGER NOT NULL DEFAULT 2,
    max_queue_size INTEGER NOT NULL DEFAULT 20,
    queue_timeout_seconds INTEGER NOT NULL DEFAULT 60,
    request_timeout_seconds INTEGER NOT NULL DEFAULT 180,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 100,
    health_status TEXT NOT NULL DEFAULT 'unknown',
    last_probe_at BIGINT,
    last_probe_error TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

-- 10. Public Model Aliases -> Upstream Models (Zero Raw Upstream Leakage)
CREATE TABLE IF NOT EXISTS gateway_models (
    alias_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    family TEXT,
    upstream_id TEXT NOT NULL,
    upstream_model_name TEXT NOT NULL,
    model_type TEXT NOT NULL DEFAULT 'chat',
    context_length INTEGER,
    max_input_tokens INTEGER,
    supports_tools INTEGER NOT NULL DEFAULT 1,
    supports_vision INTEGER NOT NULL DEFAULT 0,
    min_role_tier TEXT NOT NULL DEFAULT 'trainee',
    is_enabled INTEGER NOT NULL DEFAULT 1,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gateway_models_upstream ON gateway_models(upstream_id);
CREATE INDEX IF NOT EXISTS idx_gateway_models_enabled ON gateway_models(is_enabled);

-- 11. Atomic Daily Token Usage Counters (UTC Day Bucket)
CREATE TABLE IF NOT EXISTS gateway_usage_daily (
    usage_date TEXT NOT NULL,
    username TEXT NOT NULL,
    project_id TEXT NOT NULL,
    model_alias TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    blocked_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    prompt_tokens BIGINT NOT NULL DEFAULT 0,
    completion_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT NOT NULL DEFAULT 0,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY (usage_date, username, project_id, model_alias)
);
CREATE INDEX IF NOT EXISTS idx_gw_usage_proj_date ON gateway_usage_daily(project_id, usage_date);
CREATE INDEX IF NOT EXISTS idx_gw_usage_user_date ON gateway_usage_daily(username, usage_date);

-- 12. Gateway Inference & DLP Audit Logs (`metadata_only` default)
CREATE TABLE IF NOT EXISTS gateway_audit_logs (
    id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    actor_username TEXT,
    role_preset TEXT,
    project_id TEXT,
    key_alias TEXT,
    session_id TEXT,
    client_type TEXT,
    client_ip TEXT,
    endpoint TEXT NOT NULL,
    model_alias TEXT,
    upstream_id TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    queue_wait_ms INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    http_status INTEGER,
    dlp_findings_count INTEGER NOT NULL DEFAULT 0,
    dlp_rules_json TEXT NOT NULL DEFAULT '[]',
    input_json TEXT,
    output_json TEXT,
    error_message TEXT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gw_audit_created ON gateway_audit_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_gw_audit_proj_created ON gateway_audit_logs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_gw_audit_user_created ON gateway_audit_logs(actor_username, created_at);
CREATE INDEX IF NOT EXISTS idx_gw_audit_status_created ON gateway_audit_logs(status, created_at);
