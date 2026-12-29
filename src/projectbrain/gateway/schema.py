# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Idempotent Master DB schema bootstrapping for GES ODC Gateway tables."""

from __future__ import annotations

import threading
from typing import Any, Dict, Optional, Tuple

from ..core.config import env
from ..core.db import db

GATEWAY_MASTER_TABLES: Tuple[str, ...] = (
    "project_policies",
    "user_llm_policies",
    "oauth_csrf_tokens",
    "oauth_codes",
    "oauth_device_codes",
    "oauth_refresh_tokens",
    "gateway_keys",
    "gateway_upstreams",
    "gateway_models",
    "gateway_usage_daily",
    "gateway_audit_logs",
    "role_definitions",
)

MCP_ACCOUNT_GES_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("managed_by", "TEXT"),
    ("role_preset", "TEXT"),
    ("primary_project_id", "TEXT"),
    ("disabled_at", "BIGINT"),
    ("disabled_by", "TEXT"),
    ("disabled_reason", "TEXT"),
)

GATEWAY_EXTRA_COLUMNS: Tuple[Tuple[str, str, str], ...] = (
    ("gateway_upstreams", "max_concurrent_per_user", "INTEGER DEFAULT 2"),
    ("gateway_upstreams", "max_queued_per_user", "INTEGER DEFAULT 5"),
    ("gateway_upstreams", "min_request_interval_ms", "INTEGER DEFAULT 0"),
    ("project_policies", "max_concurrent_per_user", "INTEGER"),
    ("project_policies", "max_queued_per_user", "INTEGER"),
    ("project_policies", "min_request_interval_ms", "INTEGER"),
    ("user_llm_policies", "max_concurrent_requests", "INTEGER"),
    ("user_llm_policies", "max_queued_requests", "INTEGER"),
    ("user_llm_policies", "min_request_interval_ms", "INTEGER"),
    ("gateway_audit_logs", "context_profile", "TEXT"),
    ("gateway_audit_logs", "context_tokens_before", "INTEGER"),
    ("gateway_audit_logs", "context_tokens_after", "INTEGER"),
    ("gateway_audit_logs", "context_deduped_tools", "INTEGER DEFAULT 0"),
    ("gateway_audit_logs", "context_enriched", "INTEGER DEFAULT 0"),
    ("gateway_audit_logs", "cached_tokens", "INTEGER DEFAULT 0"),
)

_schema_lock = threading.Lock()
_ensured_conn: Any = None
_ensured_db_url: Optional[str] = None

_GATEWAY_DDL_STATEMENTS: Tuple[str, ...] = (
    """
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
        max_concurrent_per_user INTEGER,
        max_queued_per_user INTEGER,
        min_request_interval_ms INTEGER,
        max_key_ttl_days INTEGER NOT NULL DEFAULT 30,
        block_secrets INTEGER NOT NULL DEFAULT 1,
        block_db_passwords INTEGER NOT NULL DEFAULT 0,
        block_jwt_tokens INTEGER NOT NULL DEFAULT 0,
        custom_dlp_patterns_json TEXT NOT NULL DEFAULT '[]',
        updated_by TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_llm_policies (
        username TEXT PRIMARY KEY,
        llm_enabled INTEGER NOT NULL DEFAULT 1,
        allowed_models_json TEXT,
        rpm_limit INTEGER,
        tpm_limit INTEGER,
        daily_token_limit BIGINT,
        max_concurrent_requests INTEGER,
        max_queued_requests INTEGER,
        min_request_interval_ms INTEGER,
        notes TEXT,
        updated_by TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS oauth_csrf_tokens (
        token_hash TEXT PRIMARY KEY,
        nonce_hash TEXT NOT NULL,
        flow TEXT NOT NULL,
        context_hash TEXT,
        expires_at BIGINT NOT NULL,
        used_at BIGINT,
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_oauth_csrf_expires ON oauth_csrf_tokens(expires_at)",
    """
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
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_oauth_codes_username ON oauth_codes(username)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_codes_expires ON oauth_codes(expires_at)",
    """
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
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_oauth_device_user_code ON oauth_device_codes(user_code)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_device_username ON oauth_device_codes(username)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_device_expires ON oauth_device_codes(expires_at)",
    """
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
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_oauth_rt_family ON oauth_refresh_tokens(family_id)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_rt_username ON oauth_refresh_tokens(username)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_rt_expires ON oauth_refresh_tokens(expires_at)",
    """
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
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_gateway_keys_username ON gateway_keys(username)",
    "CREATE INDEX IF NOT EXISTS idx_gateway_keys_family ON gateway_keys(family_id)",
    "CREATE INDEX IF NOT EXISTS idx_gateway_keys_project ON gateway_keys(project_id)",
    "CREATE INDEX IF NOT EXISTS idx_gateway_keys_expires ON gateway_keys(expires_at)",
    """
    CREATE TABLE IF NOT EXISTS gateway_upstreams (
        upstream_id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        provider_type TEXT NOT NULL DEFAULT 'lmstudio',
        base_url TEXT NOT NULL,
        api_key_enc TEXT,
        max_concurrent_requests INTEGER NOT NULL DEFAULT 2,
        max_concurrent_per_user INTEGER DEFAULT 2,
        max_queued_per_user INTEGER DEFAULT 5,
        min_request_interval_ms INTEGER DEFAULT 0,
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
    )
    """,
    """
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
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_gateway_models_upstream ON gateway_models(upstream_id)",
    "CREATE INDEX IF NOT EXISTS idx_gateway_models_enabled ON gateway_models(is_enabled)",
    """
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
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_gw_usage_proj_date ON gateway_usage_daily(project_id, usage_date)",
    "CREATE INDEX IF NOT EXISTS idx_gw_usage_user_date ON gateway_usage_daily(username, usage_date)",
    """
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
        context_profile TEXT,
        context_tokens_before INTEGER,
        context_tokens_after INTEGER,
        context_deduped_tools INTEGER DEFAULT 0,
        context_enriched INTEGER DEFAULT 0,
        cached_tokens INTEGER DEFAULT 0,
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_gw_audit_created ON gateway_audit_logs(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_gw_audit_proj_created ON gateway_audit_logs(project_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_gw_audit_user_created ON gateway_audit_logs(actor_username, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_gw_audit_status_created ON gateway_audit_logs(status, created_at)",
    """
    CREATE TABLE IF NOT EXISTS role_definitions (
        role_id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        description TEXT DEFAULT '',
        base_role TEXT NOT NULL,
        is_system INTEGER NOT NULL DEFAULT 0,
        creatable_by_pm INTEGER NOT NULL DEFAULT 0,
        capabilities_json TEXT NOT NULL,
        default_route TEXT NOT NULL,
        allowed_tools TEXT NOT NULL DEFAULT '*',
        llm_enabled INTEGER NOT NULL DEFAULT 1,
        default_rpm_limit INTEGER,
        default_tpm_limit INTEGER,
        default_daily_token_limit INTEGER,
        default_max_concurrent INTEGER,
        default_max_queued INTEGER,
        default_min_interval_ms INTEGER,
        sort_order INTEGER NOT NULL DEFAULT 100,
        updated_by TEXT,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_role_definitions_sort ON role_definitions(sort_order, role_id)",
)


def ensure_gateway_schema() -> None:
    """Idempotently create the 12 Gateway Master tables and 6 mcp_accounts columns."""
    global _ensured_conn, _ensured_db_url
    db.connect()
    current_url = getattr(env, "database_url", None)
    if db.conn is _ensured_conn and current_url == _ensured_db_url:
        return

    with _schema_lock:
        db.connect()
        current_url = getattr(env, "database_url", None)
        if db.conn is _ensured_conn and current_url == _ensured_db_url:
            return

        for stmt in _GATEWAY_DDL_STATEMENTS:
            db.execute(stmt)

        if db.is_postgres:
            for col_name, col_def in MCP_ACCOUNT_GES_COLUMNS:
                db.execute(
                    f"ALTER TABLE mcp_accounts ADD COLUMN IF NOT EXISTS {col_name} {col_def}"
                )
            for table_name, col_name, col_def in GATEWAY_EXTRA_COLUMNS:
                db.execute(
                    f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {col_name} {col_def}"
                )
        else:
            cols_rows = db.fetchall("PRAGMA table_info(mcp_accounts)")
            existing_cols = {r.get("name") for r in cols_rows if r.get("name")}
            for col_name, col_def in MCP_ACCOUNT_GES_COLUMNS:
                if col_name not in existing_cols:
                    db.execute(f"ALTER TABLE mcp_accounts ADD COLUMN {col_name} {col_def}")
            table_cols_cache: Dict[str, set[str]] = {}
            for table_name, col_name, col_def in GATEWAY_EXTRA_COLUMNS:
                tbl_cols = table_cols_cache.get(table_name)
                if tbl_cols is None:
                    t_rows = db.fetchall(f"PRAGMA table_info({table_name})")
                    tbl_cols = {r.get("name") for r in t_rows if r.get("name")}
                    table_cols_cache[table_name] = tbl_cols
                if col_name not in tbl_cols:
                    db.execute(
                        f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"
                    )
                    tbl_cols.add(col_name)

        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_mcp_accounts_managed_by ON mcp_accounts(managed_by)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_mcp_accounts_role_preset ON mcp_accounts(role_preset)"
        )

        db.commit()
        from .role_catalog import seed_default_roles

        seed_default_roles(_skip_schema_ensure=True)
        _ensured_conn = db.conn
        _ensured_db_url = current_url


def gateway_tables_present() -> Dict[str, bool]:
    """Check which of the 12 Gateway Master tables exist on the Master DB."""
    db.connect()
    if db.is_postgres:
        sql = (
            "SELECT table_name "
            "FROM information_schema.tables "
            "WHERE table_schema = current_schema() "
            "AND (table_name LIKE 'gateway_%' "
            "OR table_name LIKE 'oauth_%' "
            "OR table_name IN ('project_policies', 'user_llm_policies', 'role_definitions'))"
        )
        with db.conn.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall()
        present = {str(r[0]).lower() for r in rows if r and r[0]}
    else:
        sql = (
            "SELECT name "
            "FROM sqlite_master "
            "WHERE type = 'table' "
            "AND (name LIKE 'gateway_%' "
            "OR name LIKE 'oauth_%' "
            "OR name IN ('project_policies', 'user_llm_policies', 'role_definitions'))"
        )
        rows = db.conn.execute(sql).fetchall()
        present = {str(r[0]).lower() for r in rows if r and r[0]}
    return {tbl: (tbl in present) for tbl in GATEWAY_MASTER_TABLES}
