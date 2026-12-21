# GES ODC Local AI Gateway — Option A Parallel Deployment & Smoke Verification Report

- **Task**: `GES-48` (Wave 4 — Live Option A Parallel Deployment & Smoke Verification)
- **Date**: `2026-12-20`
- **Target Endpoint**: `http://192.168.80.70:8090` (Gateway Base: `http://192.168.80.70:8090/v1`)
- **Workspace**: `/home/andrew/Documents/local-device/Project-Brain`
- **Service Unit**: `~/.config/systemd/user/projectbrain-ges.service` (`enabled`, `active (running)`)
- **Result**: **PASS** (all HTTP, security header, PostgreSQL schema, and isolation checks green)

---

## 1. Infrastructure & Isolation Summary

| Component | Configuration / Status | Verification |
| :--- | :--- | :---: |
| **Parallel Service (`:8090`)** | `systemd --user` unit `projectbrain-ges.service`, `uvicorn projectbrain.server.api:create_app --factory --host 0.0.0.0 --port 8090 --workers 1 --no-access-log --timeout-keep-alive 300` | PASS (`active`, `enabled`, listening on `0.0.0.0:8090`) |
| **Environment File** | `/home/andrew/Documents/local-device/Project-Brain/.env.ges` (mode `0600`, `git check-ignore` exit `0`, secrets masked/never logged) | PASS |
| **Master Database** | Dedicated PostgreSQL 16 DB `projectbrain_ges` inside `projectbrain-postgres` (`127.0.0.1:5432`) | PASS |
| **PostgreSQL Extensions** | `vector` (`0.8.5`), `pg_trgm` (`1.6`) enabled in `projectbrain_ges` | PASS |
| **Tenant DB Prefix** | `PB_PROJECT_DB_PREFIX=pb_ges_proj_` (isolated from legacy `pb_proj_*`) | PASS |
| **Document Blobs Dir** | `/home/andrew/Documents/local-device/Project-Brain/data/ges_doc_blobs` | PASS |
| **AI Baseline** | `PB_AI_PROVIDER=local_rag`, `PB_EMBED_KIND=synthetic`, `OM_EMBED_KIND=synthetic` (safe air-gapped baseline until Mac Mini LM Studio upstream is registered via Admin UI) | PASS |
| **ODC Lockdown Flags** | `PB_ODC_LOCAL_ONLY=true`, `PB_ALLOW_REGISTRATION=false`, `PB_REQUIRE_REST_AUTH=true`, `PB_GATEWAY_BLOCK_SECRETS=true`, `PB_GATEWAY_AUDIT_MODE=metadata_only`, `PB_AUDIT_RETENTION_DAYS=30` | PASS |
| **Legacy Instance (`:8080`)** | Existing `uvicorn` (PID unchanged) and `projectbrain` / `pb_proj_*` databases | UNTOUCHED (`GET http://127.0.0.1:8080/health` → `200`, `0` `gateway_*` tables in `projectbrain`) |

---

## 2. Live HTTP Smoke Verification (`http://192.168.80.70:8090`)

| # | Check | Request | Expected | Actual | Status |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 1 | Health probe | `GET /health` | `200` | `200` (`{"status":"ok","service":"projectbrain-py"}`) | PASS |
| 2 | Auth config lockdown | `GET /auth/config` | `200`, `allow_registration: false`, `require_rest_auth: true` | `200`, `allow_registration: false`, `require_rest_auth: true` | PASS |
| 3 | Self-registration blocked | `POST /auth/register` | `403` | `403` (`"Self-registration is disabled by ODC local-only policy."`) | PASS |
| 4 | Gateway Bearer auth required | `GET /v1/models` (no auth) | `401` OpenAI JSON envelope (`invalid_token`) | `401` (`{"error":{"message":"Missing or invalid Authorization Bearer token.","type":"authentication_error","code":"invalid_token"}}`) | PASS |
| 5 | Query-string token rejected | `GET /v1/models?token=<REDACTED>` | `401` (`invalid_token`) | `401` (`{"error":{"message":"Query parameter authentication is not allowed; use Authorization: Bearer header.","type":"authentication_error","code":"invalid_token"}}`) | PASS |
| 6 | Device approval page & security headers | `GET /device` | `200`, `CSP` has `default-src 'none'` & `nonce-`, `Cache-Control: no-store`, `X-Frame-Options: DENY` | `200`, `CSP: default-src 'none'; script-src 'nonce-<REDACTED>'...`, `Cache-Control: no-store`, `X-Frame-Options: DENY` | PASS |
| 7 | Dashboard v3.3.0 & Gateway UI bundle | `GET /dashboard/` | `200`, contains `3.3.0` and `admin_gateway_console.js` | `200` (183,334 bytes; `3.3.0`: `true`, `admin_gateway_console.js`: `true`) | PASS |
| 8 | Legacy instance untouched | `GET http://127.0.0.1:8080/health` | `200` | `200` (`{"status":"ok","service":"projectbrain-py"}`) | PASS |

---

## 3. PostgreSQL Schema Verification (`projectbrain_ges`)

Migration `016_ges_odc_gateway_ecosystem.sql` executed automatically on startup (recorded in `_migrations`; 65 total tables in `public`).

### 3.1 Gateway & OAuth Tables (`11 / 11` verified)

1. `gateway_audit_logs`
2. `gateway_keys`
3. `gateway_models`
4. `gateway_upstreams`
5. `gateway_usage_daily`
6. `oauth_codes`
7. `oauth_csrf_tokens`
8. `oauth_device_codes`
9. `oauth_refresh_tokens`
10. `project_policies`
11. `user_llm_policies`

### 3.2 `mcp_accounts` Hierarchical IAM & Offboarding Columns (`6 / 6` verified)

1. `managed_by`
2. `role_preset`
3. `primary_project_id`
4. `disabled_at`
5. `disabled_by`
6. `disabled_reason`

### 3.3 Legacy `projectbrain` Database Isolation

- `gateway_*` tables in `projectbrain`: `0` (untouched)
- `mcp_accounts` rows in `projectbrain`: `3` (untouched)
- Existing `pb_proj_*` tenant databases: untouched

---

## 4. Next Operator Steps (Day-0 Post-Deploy)

1. Log in as `admin` on `http://192.168.80.70:8090/dashboard/`, rotate the default admin password and seed token (`/auth/accounts/admin/rotate-token`).
2. Configure Mac Mini LM Studio (`Serve on Local Network`, port `1234`, CORS disabled) and apply `deploy/ges/pf-lmstudio.anchor`.
3. Register the Mac Mini upstream in **Admin → AI Gateway → Upstreams**, run **Test** & **Sync Models**, and bind approved model aliases (`ges-coder-fast`, etc.).
4. Optionally enable user lingering (`loginctl enable-linger "$USER"`) if the user systemd service must survive full SSH session logout without an active desktop login.

---

## 5. Live Mac Mini M5 Pro Upstream & Anti-Spam E2E Verification (`GES-S6-DEPLOY`)

- **Task**: `GES-S6-DEPLOY`
- **Date**: `2026-12-20`
- **Gateway Endpoint**: `http://192.168.80.70:8090/v1` (`projectbrain-ges.service` = `active`)
- **Upstream Registered**: `macmini-m5` (`Mac Mini M5 Pro LM Server`, `provider_type=lmstudio`, `base_url=http://192.168.80.241:8082/v1`, API key stored encrypted in `api_key_enc` via `PB_SECRET_KEY`, `is_enabled=1`, `health_status=healthy`)
- **Upstream Fair-Queue & Anti-Spam Policy**: `max_concurrent_requests=2`, `max_queue_size=20`, `queue_timeout_seconds=60`, `request_timeout_seconds=180`, `max_concurrent_per_user=1`, `max_queued_per_user=3`, `min_request_interval_ms=300`
- **Model Alias Registered**: `ges-coder-fast` (`GES Coder Fast (Qwen4 Coding)` → `macmini-m5` / `qwen4-coding`, `model_type=chat`, `supports_tools=1`, `min_role_tier=trainee`, `is_enabled=1`)
- **Result**: **PASS** (all schema, live streaming inference, model-alias rewriting, anti-spam cooldown, metadata-only auditing, cleanup, and `:8080` isolation checks green)

### 5.1 PostgreSQL `projectbrain_ges` Anti-Spam & Fair-Queue Columns

| Table | Verified Columns | Status |
| :--- | :--- | :---: |
| `gateway_upstreams` | `max_concurrent_per_user`, `max_queued_per_user`, `min_request_interval_ms` | PASS |
| `project_policies` | `max_concurrent_per_user`, `max_queued_per_user`, `min_request_interval_ms` | PASS |
| `user_llm_policies` | `max_concurrent_requests`, `max_queued_requests`, `min_request_interval_ms` | PASS |

### 5.2 Live End-to-End Proxy Verification (`http://192.168.80.70:8090/v1/*`)

Executed using a short-lived temporary smoke-test account (`_ges_live_smoke`, role preset `developer`, project `ges-pilot`, ephemeral `pb_gw_*` key `<REDACTED>`) and fully purged after verification.

| # | Check | Request | Expected | Actual | Status |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 1 | Service restart & health | `GET http://192.168.80.70:8090/health` | `200`, service `active` | `200` (`{"status":"ok","service":"projectbrain-py"}`), `active` | PASS |
| 2 | Alias-only model listing | `GET /v1/models` (`Authorization: Bearer <REDACTED>`) | `200`, `["ges-coder-fast"]`, no raw `qwen4-coding` | `200`, `["ges-coder-fast"]`, raw upstream name absent | PASS |
| 3 | Live SSE streaming from Mac Mini | `POST /v1/chat/completions` (`model: "ges-coder-fast"`, `stream: true`, `max_tokens: 16`) | `200`, `text/event-stream`, real chunks, all chunk `model == "ges-coder-fast"` | `200`, `text/event-stream; charset=utf-8`, `19` SSE chunks + `[DONE]`, all chunks rewritten to `"ges-coder-fast"`, **TTFT `347.7 ms`**, **Total `607.6 ms`** (`30` prompt / `16` completion / `46` total tokens) | PASS |
| 4 | Anti-spam cooldown enforcement | Rapid 2nd `POST /v1/chat/completions` (`~60 ms` after req #1, `< 300 ms`) | `429`, `error.code == "request_cooldown_exceeded"`, `Retry-After` header | `429`, `error.code == "request_cooldown_exceeded"`, `Retry-After: 1` (`16.8 ms` client / `5 ms` server) | PASS |
| 5 | Metadata-only audit logging | `SELECT ... FROM gateway_audit_logs` | `ok` (`200`, `input_json IS NULL`, `output_json IS NULL`) + `rate_limited` (`429`) | Verified both rows (`status='ok'`, `http_status=200`, `latency_ms=598`, `input_null=True`, `output_null=True`; `status='rate_limited'`, `http_status=429`, `latency_ms=5`, `input_null=True`, `output_null=True`) | PASS |
| 6 | Smoke fixture cleanup | Purge `_ges_live_smoke` user/keys/audit/usage & `ges-pilot` policy | `0` temporary rows; `macmini-m5` & `ges-coder-fast` active | `0` temporary rows remaining; `macmini-m5` (`1`) & `ges-coder-fast` (`1`) enabled and active | PASS |
| 7 | Legacy `:8080` untouched | `GET http://127.0.0.1:8080/health` | `200` | `200` (`{"status":"ok","service":"projectbrain-py"}`) | PASS |
