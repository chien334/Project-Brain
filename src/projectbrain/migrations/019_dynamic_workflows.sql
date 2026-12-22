-- ============================================================================
-- Migration 019: Dynamic Client-Delegated Workflow Platform (Master DB)
-- Dual-compatible ANSI DDL for SQLite 3 and PostgreSQL 16
-- Registered in core/db.py _MASTER_ONLY_TABLES
-- ============================================================================

-- 1. Registered Client Runners (Windows-First, Outbound-Only)
CREATE TABLE IF NOT EXISTS workflow_clients (
    client_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    hostname TEXT NOT NULL DEFAULT '',
    os_name TEXT NOT NULL DEFAULT 'windows',     -- 'windows' | 'linux' | 'macos'
    runner_version TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL,                   -- SHA-256 of pb_cli_* token (never plaintext)
    token_prefix TEXT NOT NULL DEFAULT '',      -- first 10 chars for display
    status TEXT NOT NULL DEFAULT 'pending_approval', -- 'pending_approval' | 'approved' | 'disabled' | 'revoked'
    connection_state TEXT NOT NULL DEFAULT 'offline', -- 'online' | 'offline' | 'paused'
    transport TEXT NOT NULL DEFAULT 'ws',       -- 'ws' | 'long_poll'
    allowed_projects_json TEXT NOT NULL DEFAULT '[]', -- explicit list of sub-project IDs
    allowed_url_prefixes_json TEXT NOT NULL DEFAULT '[]', -- e.g. ["https://ae.internal/"]
    owner_username TEXT,
    approved_by TEXT,
    approved_at BIGINT,
    revoked_by TEXT,
    revoked_at BIGINT,
    revoked_reason TEXT,
    last_ip TEXT,
    last_heartbeat_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_clients_status
    ON workflow_clients(status, connection_state);

-- 2. Dynamic Client Capabilities (JSON Schema Driven)
CREATE TABLE IF NOT EXISTS workflow_client_capabilities (
    id TEXT PRIMARY KEY,                        -- "<client_id>::<capability_id>"
    client_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '1.0.0',
    display_name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'custom',
    platform_tags_json TEXT NOT NULL DEFAULT '[]',
    risk_level TEXT NOT NULL DEFAULT 'medium',  -- 'low' | 'medium' | 'high'
    admin_risk_override TEXT,                   -- if set by Admin/PM, client cannot downgrade
    requires_approval_default INTEGER NOT NULL DEFAULT 0,
    max_duration_sec INTEGER NOT NULL DEFAULT 180,
    input_schema_json TEXT NOT NULL,
    output_schema_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at BIGINT NOT NULL,
    UNIQUE(client_id, capability_id)
);
CREATE INDEX IF NOT EXISTS idx_wf_cap_lookup
    ON workflow_client_capabilities(capability_id, enabled);

-- 3. Workflow Definitions (Scoped to Sub-Project)
CREATE TABLE IF NOT EXISTS workflow_definitions (
    workflow_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_template INTEGER NOT NULL DEFAULT 0,
    cloned_from_workflow_id TEXT,
    latest_version INTEGER NOT NULL DEFAULT 1,
    active_version INTEGER,
    status TEXT NOT NULL DEFAULT 'draft',       -- 'draft' | 'active' | 'archived'
    created_by TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_wf_def_proj
    ON workflow_definitions(project_id, status, updated_at);

-- 4. Immutable Workflow Versions (DAG JSON)
CREATE TABLE IF NOT EXISTS workflow_versions (
    version_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    version_num INTEGER NOT NULL,
    dag_json TEXT NOT NULL,                     -- validated nodes, edges, trigger schema
    input_schema_json TEXT NOT NULL DEFAULT '{}',
    dag_sha256 TEXT NOT NULL,
    change_note TEXT NOT NULL DEFAULT '',
    published_by TEXT NOT NULL,
    published_at BIGINT NOT NULL,
    UNIQUE(workflow_id, version_num)
);
CREATE INDEX IF NOT EXISTS idx_wf_ver_proj
    ON workflow_versions(project_id, workflow_id, version_num);

-- 5. Workflow Runs
CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    version_num INTEGER NOT NULL,
    project_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',      -- 'queued' | 'running' | 'waiting_approval' | 'done' | 'failed' | 'cancelled' | 'killed'
    trigger_type TEXT NOT NULL DEFAULT 'manual', -- 'manual' | 'mcp' | 'schedule' | 'api'
    trigger_input_json TEXT NOT NULL DEFAULT '{}', -- DLP-masked
    output_summary_json TEXT,                   -- DLP-masked
    triggered_by TEXT NOT NULL,
    triggered_role TEXT NOT NULL,
    error_code TEXT,
    error_detail TEXT,
    kill_requested_at BIGINT,
    kill_requested_by TEXT,
    started_at BIGINT,
    finished_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_runs_proj_ts
    ON workflow_runs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_wf_runs_status
    ON workflow_runs(status, created_at);

-- 6. Step Executions (Per DAG Node)
CREATE TABLE IF NOT EXISTS workflow_step_runs (
    step_run_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    node_type TEXT NOT NULL,                    -- built-in or capability_id
    assigned_client_id TEXT,
    attempt INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',     -- 'pending' | 'waiting_approval' | 'leased' | 'running' | 'done' | 'failed' | 'skipped' | 'cancelled' | 'killed'
    resolved_input_json TEXT,                   -- DLP-masked
    output_json TEXT,                           -- DLP-masked & prompt-injection sanitized
    logs_tail_json TEXT NOT NULL DEFAULT '[]',
    artifacts_json TEXT NOT NULL DEFAULT '[]',  -- artifact IDs & metadata
    error_code TEXT,
    error_detail TEXT,
    started_at BIGINT,
    finished_at BIGINT,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_steps_run
    ON workflow_step_runs(run_id, node_id, attempt);
CREATE INDEX IF NOT EXISTS idx_wf_steps_client
    ON workflow_step_runs(assigned_client_id, status);

-- 7. Single-Use HMAC-SHA256 Scoped Task Leases
CREATE TABLE IF NOT EXISTS workflow_task_leases (
    jti TEXT PRIMARY KEY,
    nonce TEXT NOT NULL,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    allowed_url_prefixes_json TEXT NOT NULL,
    max_duration_sec INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'issued',      -- 'issued' | 'consumed' | 'completed' | 'expired' | 'revoked'
    issued_at BIGINT NOT NULL,
    exp_at BIGINT NOT NULL,
    consumed_at BIGINT,
    completed_at BIGINT,
    revoked_at BIGINT
);
CREATE INDEX IF NOT EXISTS idx_wf_leases_client_status
    ON workflow_task_leases(client_id, status, exp_at);
CREATE INDEX IF NOT EXISTS idx_wf_leases_run
    ON workflow_task_leases(run_id, status);

-- 8. Human-in-the-Loop Approval Gates
CREATE TABLE IF NOT EXISTS workflow_approvals (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    risk_level TEXT NOT NULL DEFAULT 'high',
    requested_by TEXT NOT NULL,
    request_summary_json TEXT NOT NULL,         -- DLP-masked preview of target URL & actions
    status TEXT NOT NULL DEFAULT 'pending',     -- 'pending' | 'approved' | 'rejected' | 'expired'
    decided_by TEXT,
    decision_note TEXT,
    decided_at BIGINT,
    expires_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_approvals_proj_status
    ON workflow_approvals(project_id, status, created_at);

-- 9. Append-Only Immutable Audit Log (INV-WF-11)
CREATE TABLE IF NOT EXISTS workflow_audit_logs (
    audit_id TEXT PRIMARY KEY,
    project_id TEXT,                            -- nullable only for global client registration
    event_type TEXT NOT NULL,
    outcome TEXT NOT NULL,                      -- 'ok' | 'denied' | 'blocked' | 'failed'
    actor_username TEXT,
    actor_role TEXT,
    client_id TEXT,
    workflow_id TEXT,
    run_id TEXT,
    step_run_id TEXT,
    lease_jti TEXT,
    payload_sha256 TEXT,
    details_json TEXT NOT NULL DEFAULT '{}',    -- DLP-masked metadata only
    ip_address TEXT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_audit_proj_ts
    ON workflow_audit_logs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_wf_audit_type_ts
    ON workflow_audit_logs(event_type, created_at);

-- 10. Single-Use Enrollment Tokens (locked decision, Plan 2.2: enrollment
-- survives restarts; unique token_hash index keeps consumption atomic)
CREATE TABLE IF NOT EXISTS workflow_enrollment_tokens (
    token_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL,
    project_id TEXT NOT NULL,
    created_by TEXT NOT NULL,
    used_by_client_id TEXT,
    expires_at BIGINT NOT NULL,
    used_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_enroll_proj_expiry
    ON workflow_enrollment_tokens(project_id, expires_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_wf_enroll_token_hash
    ON workflow_enrollment_tokens(token_hash);

-- 11. Project Session Vault Secrets (locked decision, Plan 2.2: included in
-- 019 so no surprise migration 020 is needed; values are pbenc:v1: encrypted)
CREATE TABLE IF NOT EXISTS workflow_session_secrets (
    secret_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    secret_key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    encrypted_value TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, secret_key)
);