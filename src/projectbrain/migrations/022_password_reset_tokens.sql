-- ============================================================================
-- Migration 022: Password Recovery Reset Tokens (OWASP / CWE-640 Air-Gapped)
-- Dual-dialect ANSI DDL for SQLite 3 and PostgreSQL 16 (no $$ blocks).
--
-- Master DB auth table (stores SHA-256 hashes of one-time recovery codes;
-- plaintext recovery codes are never persisted).
-- Recommended follow-up: register 'auth_password_reset_tokens' in
-- core/db.py _MASTER_ONLY_TABLES.
-- ============================================================================

CREATE TABLE IF NOT EXISTS auth_password_reset_tokens (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    code_hash TEXT NOT NULL UNIQUE,
    created_by TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    used_at BIGINT,
    revoked_at BIGINT,
    attempts INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_pw_reset_tokens_user_exp
    ON auth_password_reset_tokens(username, expires_at);
