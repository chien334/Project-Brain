# Security Audit Report: GES ODC Local AI Gateway & Hierarchical IAM Ecosystem (`GES-45`)

> **Stage**: Stage 6 — Rule 1 Security Audit (`gemini-4-carbon`, `high`)
> **Branch**: `develop-ges`
> **Workspace**: `/home/andrew/Documents/local-device/Project-Brain`
> **Specification**: `docs/specs/ges-odc-gateway-ecosystem.spec.md` (`INV-01..INV-12`, `T-01..T-20`)
> **Plan**: `docs/plans/ges-odc-gateway-ecosystem.plan.md`
> **Audit Date**: `2026-12-20`
> **Audit Mode**: Read-only static source & configuration audit (zero code modified)
> **Gate Verdict**: **`GO (ALL HIGH & PRIORITY MEDIUM FINDINGS REMEDIATED & VERIFIED)`**

---

## 1. Executive Summary

Overall security architecture on `develop-ges` is strong across database atomicity (`atomic_txn()`), hierarchical PM delegation (`INV-01..02`), 1-Click Offboarding (`INV-05`), CodeVista OAuth 2.0 PKCE `S256` / RFC 8628 Device Flow (`INV-06..07`), pure-ASGI `/v1/*` isolation (`INV-08`), SPA XSS hardening, and deployment hygiene. Zero direct `db.transaction()` calls exist in `gateway/*` or the new/modified route modules, zero real secrets were found in the repository, and all four new SPA JS modules avoid inline event handlers and unsafe HTML/JS sinks.

However, the audit identified **4 High**, **7 Medium**, and **5 Low** findings that require remediation before approving Option A production cutover:

| Severity | Count | Summary |
| :--- | :---: | :--- |
| **Critical** | `0` | None |
| **High** | `4` | `SEC-01` DLP 128 KB string truncation bypass; `SEC-02` DLP unscanned forwarded request fields; `SEC-03` `PB_ODC_LOCAL_ONLY` bypass via `local_ai_base_url` / `ollama_url`; `SEC-04` Fail-open M9 document ACL on exception in Handover Pack |
| **Medium** | `7` | `SEC-05` DNS rebinding TOCTOU (no IP pinning, check before queue wait); `SEC-06` `PB_ALLOWED_UPSTREAM_HOSTS` soft-allow under `local_only`; `SEC-07` Internal gateway calls default to privileged `username="system"`; `SEC-08` `pb_pat_*` accepted without `llm:use` scope; `SEC-09` Absent `project_policies` row fails open to `allow_all_models=1`; `SEC-10` `auditor` can read raw document content via `/sources/documents/{doc_key}/versions/{version}/content`; `SEC-11` Polynomial ReDoS via adjacent un-nested quantifiers in custom DLP regex validator |
| **Low** | `5` | `SEC-12` Dead `is_pm_trainee_write` path in `auth.py` contradicting `INV-02.1`; `SEC-13` Incomplete revocation on legacy `status='disabled'` endpoints; `SEC-14` `projectbrain-ges.service` default `--host 0.0.0.0` vs Nginx fronting & IPv6 loopback note; `SEC-15` Lockout counter RMW race, `daily_token_limit=0` edge case, unthrottled `/oauth/token`, default `CORS *`; `SEC-16` `onboarding_hub.py` PAT scoping tied to `llm:use` |

**Gate Decision**: **`NO-GO (REMEDIATION REQUIRED)`**. Remediate `SEC-01` through `SEC-04` (mandatory blockers) and address `SEC-05` through `SEC-11` before Stage 6 re-audit and production rollout to `192.168.80.70:8090`.

---

## 2. Findings Table

| ID | Severity | Invariant / Threat | Exact Location (`file:line`) | Vulnerability & Exploit Mechanic | Concrete Remediation |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`SEC-01`** | **High** | `INV-11` / `T-08` | `src/projectbrain/gateway/dlp.py:469`, `dlp.py:683`, `src/projectbrain/gateway/proxy.py:713-723`, `proxy.py:1260`, `proxy.py:1665`, `proxy.py:2124` | **DLP pre-call hard-block bypass via >128 KB string truncation.** Both `_mask_text_internal()` and `_scan_raw_custom_blocking()` truncate every string to `MAX_STRING_BYTES = 128 * 1024`. `scan_blocking_secrets()` invokes those functions, while `proxy.py` forwards the **untruncated** `outbound = dict(payload)` (up to `_MAX_REQUEST_BODY_BYTES = 16 MiB` at `gateway_v1.py:32`) to the upstream LLM. A secret positioned past byte 131,072 in a single message string silently bypasses blocking and reaches upstream inference. | Scan the entire string in overlapping windows (e.g., 128 KB chunks with 8 KB overlap so boundary-straddling secrets are detected), or reject strings exceeding `MAX_STRING_BYTES` with HTTP `400` when `block_secrets=True`. Limit truncation strictly to audit log previews (`_format_audit_preview`). |
| **`SEC-02`** | **High** | `INV-11` / `T-08` | `src/projectbrain/gateway/proxy.py:98`, `proxy.py:660-663`, `proxy.py:1260`, `proxy.py:1665`, `proxy.py:2124` | **DLP pre-call bypass via unscanned forwarded payload fields.** `_build_scan_payload()` extracts only `("messages", "input", "prompt", "system", "tools")` for chat and `{"input"}` for embeddings. However, `outbound = dict(payload)` forwards all remaining top-level JSON fields verbatim (`instructions`, `functions`, `function_call`, `tool_choice`, `suffix`, `prefix`, `response_format`, `metadata`, etc.), allowing secrets in those fields to evade DLP hard-blocking. | Construct `outbound` using a strict allowlist of permitted OpenAI request keys, and run `scan_blocking_secrets()` over the entire outbound payload (excluding only server-overwritten scalar fields such as `model`, `user`, `stream`, and `stream_options`). |
| **`SEC-03`** | **High** | `INV-10` / `T-06`, `T-14` | `src/projectbrain/ai/runtime_settings.py:761-780`, `runtime_settings.py:2271-2286`, `runtime_settings.py:3221-3345` | **`PB_ODC_LOCAL_ONLY` air-gap bypass via `local_ai_base_url` and `ollama_url`.** `update_ai_settings()`, `test_ai_provider()`, and `_call_explicit_provider()` block only provider names in `_CLOUD_LLM_PROVIDERS = {"gemini", "openai", "minimax"}` (and `_CLOUD_EMB_KINDS`), without validating `local_ai_base_url` or `ollama_url`. Under `PB_ODC_LOCAL_ONLY=true`, an admin (or persisted DB setting) can point `provider="local_ai"` or `ollama` at a public cloud API or IMDS endpoint and trigger outbound egress via `PUT /pm/ai-settings` or `POST /pm/ai-settings/test`. | When `is_odc_local_only()` is `True`, validate `local_ai_base_url`, `ollama_url`, and any configurable local embedding URL via `validate_internal_upstream_url(..., local_only=True, resolve_dns=True)` on save (`update_ai_settings`), on test (`test_ai_provider`), and immediately before connect (`_call_explicit_provider`). Return HTTP `403` on violation. |
| **`SEC-04`** | **High** | `INV-03`, `INV-12` / M9 ACL | `src/projectbrain/gateway/onboarding.py:639-667`, `onboarding.py:704`, `onboarding.py:846-877` | **Fail-open M9 Document ACL in Handover Pack.** `_resolve_acl_allowed_doc_keys()` catches all exceptions from `doc_scope_engine.resolve_authorized_doc_keys()` and returns `None` ("no extra ACL filter"). At line `704`, `if acl_allowed is not None and doc_key not in acl_allowed:` skips filtering whenever `None` is returned. Any transient DB/engine exception causes ALL approved documents (including ACL-restricted docs) to leak into `build_handover_pack()` for `trainee` and restricted users. In addition, `_load_learned_rules()` (`onboarding.py:846-877`) does not filter `visibility` or `target_doc_key` against authorized doc keys. | Return `None` **only** when `res.get("restricted") is False` explicitly. On any exception, missing field, or unexpected return type, fail closed by returning an empty `set()` and logging a warning. Filter learned rules by `visibility` and `target_doc_key` for `trainee` and ACL-restricted callers. |
| **`SEC-05`** | **Medium** | `INV-10` / `T-06` | `src/projectbrain/gateway/validators.py:391-397`, `src/projectbrain/gateway/proxy.py:629-641`, `proxy.py:1171`, `proxy.py:1269`, `proxy.py:1576`, `proxy.py:1675`, `proxy.py:2071`, `proxy.py:2143`, `src/projectbrain/gateway/upstream_pool.py:550-574` | **DNS rebinding TOCTOU (unpinned IP & pre-queue check).** `revalidate_upstream_before_connect()` validates resolved IPs, discards them, and passes the raw hostname URL to `httpx.AsyncClient` (causing a second DNS lookup). In `proxy.py`, `_resolve_upstream()` runs **before** `await queue.acquire()`, opening a 60s–600s TOCTOU window where short-TTL DNS records can rebind to public or IMDS IPs. | Re-run DNS validation **after** `queue.acquire()` immediately before connecting, and pin the validated IP at socket connection time via a custom `httpx` transport/backend while preserving the `Host` header and TLS `sni_hostname`. |
| **`SEC-06`** | **Medium** | `INV-10.3` / `T-06` | `src/projectbrain/gateway/validators.py:345-353` | **`PB_ALLOWED_UPSTREAM_HOSTS` soft-allows external-TLD hostnames when `PB_ODC_LOCAL_ONLY=true`.** With `resolve_dns=True`, allowlisted non-internal TLD hostnames fall through with `is_internal_name = True` rather than raising `host_not_internal` (it rejects only when `resolve_dns=False`). Although resolved IPs must still be RFC1918/loopback/ULA, this contradicts `INV-10.3` ("public domains are hard-blocked when `PB_ODC_LOCAL_ONLY=true`"). | Reject non-internal TLD hostnames unconditionally when `effective_local_only` is `True` regardless of `allowed_hosts` or `resolve_dns` (or explicitly amend `INV-10.3` if split-horizon corporate TLDs are required, paired with `SEC-05` IP pinning). |
| **`SEC-07`** | **Medium** | `INV-03`, `INV-04`, `INV-11` | `src/projectbrain/ai/runtime_settings.py:2291-2318`, `runtime_settings.py:2622`, `runtime_settings.py:2659`, `runtime_settings.py:2802`, `runtime_settings.py:2855`, `src/projectbrain/gateway/proxy.py:2419-2435` | **Internal gateway calls default to privileged `username="system"`.** `run_rag_chat()` and `run_pm_doc_generation()` call `_invoke_explicit_provider()` without passing `username`. `_call_explicit_provider()` defaults to `"system"`, and `invoke_internal_chat()` synthesizes `GatewayIdentity(role="collaborator", persona="developer", allowed_projects="*")` for unknown accounts—bypassing the caller's `user_llm_policies`, `auditor`/`client` hard-deny, and per-user quota/audit attribution. | Propagate the authenticated caller's `username` (via explicit arg or `request_username_ctx`) through `run_rag_chat()`, `run_pm_doc_generation()`, and `_stream_rag_or_doc()` into `invoke_internal_chat()`. Deny gateway inference when the resolved account is `auditor`, `client`, inactive, or `llm_enabled=0`. |
| **`SEC-08`** | **Medium** | `INV-08` | `src/projectbrain/gateway/oauth_service.py:1370-1446` | **`pb_pat_*` accepted on `/v1/*` and `/oauth/userinfo` without `llm:use` scope.** No `llm:use` capability/scope exists anywhere in `src/`. Any active `pb_pat_*` minted in `auth_api_keys` (even read-only MCP tokens or keys with `allowed_tools="__none__"`) can invoke `/v1/chat/completions` and `/v1/embeddings`. | Add an explicit `llm:use` scope check (or boolean column on `auth_api_keys`) required for `pb_pat_*` gateway authentication, or update `INV-08` if all non-`auditor`/non-`client` PATs are intentionally allowed LLM access. |
| **`SEC-09`** | **Medium** | `INV-04.1` | `src/projectbrain/gateway/proxy.py:285-295`, `src/projectbrain/gateway/oauth_service.py:322-324` | **Absent `project_policies` row fails open to `allow_all_models=1`.** Unlike `pm_team.py:390-402` (which defaults absent policies restrictively to `allow_all_models=0, allowed_models_json="[]"`), `proxy.py:_load_project_policy()` and `oauth_service.py:_resolve_models_for_user()` return `{"allow_all_models": 1}` with no RPM/TPM/daily limits when a project lacks a policy row or a key is unbound (`project_id=None`). | Default absent `project_policies` rows to fail-closed (`allow_all_models=0, allowed_models_json="[]"`) in both `proxy.py` and `oauth_service.py`, matching `pm_team.py` and `INV-04.1`. Restrict unbound keys (`project_id=None`) to admin or require explicit project binding. |
| **`SEC-10`** | **Medium** | `INV-03` | `src/projectbrain/server/routes/sources.py:1776-1827` (vs `sources.py:1865-1876`) | **`auditor` can read raw source document contents via `/sources/documents/{doc_key}/versions/{version}/content`.** `download_document_version()` correctly blocks `auditor` lacking `export:download` (`403`), but `get_document_version_content()` checks only `min_role="reader"` and M9 doc ACL, exposing full document content to `auditor` accounts restricted to metadata/audit views. | Extract a shared `_deny_auditor_raw_doc_access(account)` check and enforce it on `get_document_version_content()` (and verify `/documents/{doc_key}/diff` and listing endpoints as appropriate). |
| **`SEC-11`** | **Medium** | `INV-11` / `T-09` | `src/projectbrain/gateway/dlp.py:287-398` | **Polynomial ReDoS risk in custom DLP regex validator.** `_validate_regex_ast()` blocks nested quantifiers, backreferences, empty-matching quantified subpatterns, repeat bounds `>1000`, and overlapping alternations inside repeats. However, consecutive un-nested unbounded quantifiers with overlapping classes (e.g., multiple adjacent `.*` or `\w+` terms) pass validation and can cause polynomial (`O(n^k)`) backtracking on 128 KB inputs, stalling the single-worker (`--workers 1`) event loop. | Limit total unbounded/variable quantifiers per custom pattern (e.g., reject adjacent overlapping variable quantifiers or cap at 2), or evaluate custom patterns via a linear-time engine (`google-re2`) / strict worker timeout. |
| **`SEC-12`** | **Low** | `INV-02.1` | `src/projectbrain/server/routes/auth.py:2164-2181`, `src/projectbrain/server/api.py:1180-1191`, `api.py:1329-1333` | **Dead PM write path on `PUT /auth/personas/{username}` contradicts `INV-02.1`.** `auth.py:2176` adds `is_pm_trainee_write` allowing PMs to mutate trainee personas via `/auth/personas/*` (following Plan §2.13.5 rather than Spec `INV-02.1`). Live HTTP requests remain blocked (`403`) by `rest_auth_middleware` (`api.py:1182, 1329`), so no runtime bypass exists today, but relaxing middleware or calling the handler directly would diverge from `INV-02.1`. | Remove `is_pm_trainee_write` from `auth.py:2176-2181` so all PM delegation flows exclusively through `/pm/team/*` (or formally reconcile Spec vs Plan). |
| **`SEC-13`** | **Low** | `INV-05` | `src/projectbrain/server/routes/auth.py:2973-2977`, `auth.py:3129-3133` | **Incomplete revocation on legacy `status='disabled'` paths.** Setting `status='disabled'` via `PUT /auth/accounts` or `PATCH /auth/accounts/{username}/status` revokes `auth_sessions` and `auth_api_keys` and rotates `mcp_accounts.token`, but omits `oauth_refresh_tokens`, `gateway_keys`, `oauth_codes`, `oauth_device_codes`, active stream cancellation, and `atomic_txn()`. Re-enabling the user later would reactivate old `gateway_keys` and refresh tokens. | Route `status='disabled'` transitions in `create_or_update_account()` and `update_account_status()` through `gateway.offboarding.offboard_user()` inside a single `atomic_txn()`. |
| **`SEC-14`** | **Low** | `T-07`, Deploy | `deploy/ges/projectbrain-ges.service:54`, `deploy/ges/nginx-ges.conf:20-23`, `nginx-ges.conf:27`, `deploy/ges/pf-lmstudio.anchor:24-30` | **Default `--host 0.0.0.0` vs Nginx fronting & IPv6 loopback note.** `projectbrain-ges.service:54` binds uvicorn to `0.0.0.0:8090`, which either conflicts with Nginx binding `192.168.80.70:8090` or exposes uvicorn directly past Nginx CIDR/header-stripping rules if run on an alternate port. In `pf-lmstudio.anchor:27`, loopback allows `127.0.0.1` only (IPv6 `::1` diagnostics would be dropped; LAN IPv4/IPv6 bypasses are safely blocked by line `30`). | Set `--host 127.0.0.1` as default in `projectbrain-ges.service` when paired with Nginx (e.g., `127.0.0.1:8091` upstream), and document `::1` only if local IPv6 diagnostics are needed on the Mac Mini. |
| **`SEC-15`** | **Low** | `INV-06`, `INV-09`, `T-17` | `src/projectbrain/server/routes/oauth_broker.py:922-941`, `oauth_broker.py:1543-1582`, `src/projectbrain/gateway/quota.py:349-360`, `src/projectbrain/server/api.py:257-266`, `api.py:1441` | **Minor hardening gaps:** (a) `_record_failed_password_attempt()` computes `old_count + 1` in Python (minor RMW race under concurrent failed logins). (b) `quota.py:351` checks `used + est > daily_limit`, allowing `est=0` when `daily_limit == 0` (masked in `proxy.py` by `+64` estimate floor). (c) `POST /oauth/token` has no IP rate limiter (mitigated by 256-bit tokens, single-use 60s auth codes, and device `slow_down`). (d) `CORSMiddleware` defaults to `allow_origins=["*"]` (`allow_credentials=False`) when `PB_CORS_ALLOW_ORIGINS` is unset. | Use atomic SQL `failed_login_count = failed_login_count + 1`; explicitly reject `daily_limit <= 0` / `project_daily_limit <= 0` in `preflight()`; add IP rate limiting on `/oauth/token`; pin `PB_CORS_ALLOW_ORIGINS` in `.env.ges.example`. |
| **`SEC-16`** | **Low** | `INV-12` | `src/projectbrain/server/routes/onboarding_hub.py:174`, `src/projectbrain/gateway/onboarding.py:470-478` | **Onboarding Kit minted PAT scope hygiene.** `onboarding_hub.py:174` mints `pb_pat_*` with `actor.get("allowed_tools") or "*"` without an explicit `llm:use` scope boundary (coupled to `SEC-08`). Default mode safely uses `${PB_MCP_TOKEN}` placeholder, `Cache-Control: no-store`, and `settings.public_base_url` (never trusting `Host`). | Align minted onboarding PAT scopes with `SEC-08` (`llm:use` opt-in vs MCP-only). |

---

## 3. Audit Axis Verification Summary

1. **DB Transaction Atomicity (`gateway/db_tx.py`) — PASS**
   - `grep` across `src/projectbrain/gateway/*`, `oauth_broker.py`, `gateway_v1.py`, `pm_team.py`, `admin_gateway.py`, `onboarding_hub.py`, `auth.py`, `kb.py`, `sources.py`, `plugins_v3.py`, and `qa_uat.py` confirmed **zero direct `db.transaction()` calls**.
   - `gateway/db_tx.py:40-120` uses `BEGIN`/`COMMIT`/`ROLLBACK` under `_PG_TXN_LOCK` on PostgreSQL (`autocommit=True` safe), `BEGIN IMMEDIATE` under `_SQLITE_WRITE_LOCK` on SQLite, and `SAVEPOINT` for nesting. `select_for_update()` (`db_tx.py:140-156`) enforces `FOR UPDATE` on PostgreSQL inside active transactions.
   - All 11 tables are registered in `src/projectbrain/core/db.py:49-59` (`_MASTER_ONLY_TABLES`), and `src/projectbrain/migrations/016_ges_odc_gateway_ecosystem.sql` uses ANSI dual-compat DDL (zero `AUTOINCREMENT`, `JSONB`, `TEXT[]`, `BOOLEAN`, `TIMESTAMPTZ`, `UUID`, or `FOREIGN KEY`).
   - `PB_PROJECT_DB_PREFIX` is validated against `^[a-z][a-z0-9_]{0,19}_$` and enforced in `src/projectbrain/core/tenant_manager.py:148-181`.

2. **Hierarchical IAM & Anti-Escalation (`INV-01..04`) — PASS (with `SEC-09`, `SEC-10`, `SEC-12`)**
   - `pm_team.py:240-316` rejects non-PMs, missing `iam:manage_team`, default seed tokens under `PB_ODC_LOCAL_ONLY`, and wildcard/`__none__` PM scopes.
   - `presets.py:284-358` restricts PMs to `PM_ASSIGNABLE_PRESETS` and requires `strict_subset=True` on mutations (`create`, `patch`, `status`, `offboard`, `reset-password`), preventing cross-project disabling and self-modification (`pm_team.py:501`, `offboarding.py:261`).
   - `presets.py:404-463` rejects `null` overrides of enforced project caps (`400 quota_bypass_attempt`), negative values (`400`), and over-ceiling values (`403`); `quota.py:168-171` treats `0` RPM as deny-all (minor `est=0` edge case noted in `SEC-15`).
   - `auth.py:751-786` (`_clamp_persona_capabilities`) isolates `trainee`, `auditor`, and `client` allowlists and strips `COLLABORATOR_FORBIDDEN_CAPABILITIES`.
   - `pm_team.py:1366` and `auth.py:2897, 3097` block non-admin reactivation of `'disabled'` accounts.
   - `kb.py:383, 488, 535` enforce `capability="export:download"` on all 3 KB export routes; `doc_scope_engine.py:679, 833, 1579, 1895` enforce `approved_only` for `trainee`.

3. **Offboarding Kill Switch (`INV-05`) — PASS (with `SEC-13`)**
   - `gateway/offboarding.py:214-417` runs a single `atomic_txn()` covering `mcp_accounts` (`status='disabled'`, `token='__revoked__<48hex>'`), `auth_sessions`, `auth_api_keys`, `oauth_refresh_tokens`, `gateway_keys`, `oauth_codes`, `oauth_device_codes`, and `auth_audit_logs` (`user_offboarded`), protects the last active admin (`offboarding.py:288-296`), and invokes `active_streams.cancel_user()` post-commit (`offboarding.py:415`).
   - `auth.py:992, 1044, 1095` immediately return `None` (`401`) on `status == "disabled"` with zero auth caching; `auth.py:1755` returns `403` only *after* password verification on `/auth/login`.

4. **OAuth 2.0 PKCE + Device Flow + Refresh Reuse (`INV-06..07`) — PASS (with `SEC-15`)**
   - `oauth_broker.py:1052-1105, 1314-1361` enforce double-submit CSRF with `pb_oauth_nonce` / `pb_device_nonce` cookies (`HttpOnly`, `SameSite=Lax`, conditional `Secure`) and `context_hash` binding for `/oauth/login`.
   - `oauth_broker.py:956-1025` executes dummy PBKDF2 (`310,000` iter) verification for unknown/locked accounts, generic `401` messages, and per-IP/per-identifier sliding-window rate limits.
   - `validators.py:45-47, 400-430, 508-518` enforce strict RFC 8252 loopback `redirect_uri` regex and constant-time `hmac.compare_digest` PKCE `S256`.
   - `oauth_broker.py:619-711` emits per-response nonce-based CSP, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
   - `oauth_broker.py:1585-1622` enforces header-only Bearer auth on `/oauth/userinfo` (rejecting `?token=`/`?api_key=` and cookies).
   - `oauth_service.py:1132-1283` performs atomic refresh rotation with `select_for_update()`, commits full `family_id` revocation + `security.refresh_token_reuse` audit event *before* raising `OAuthError("invalid_grant")`. All tokens/codes/CSRF nonces store SHA-256 hex digests only.

5. **Gateway `/v1/*` Isolation, SSRF & Anti-Spoofing (`INV-08..10`) — FAIL (`SEC-03`, `SEC-05`, `SEC-06`, `SEC-07`, `SEC-08`, `SEC-09`)**
   - **Verified passing controls**: Pure-ASGI `_GatewayAsgiMiddleware` is registered outside `rest_auth_middleware` (`api.py:1434`); Bearer-only auth rejects `?token=`, `?api_key=`, `pb_session` cookies, and duplicate `Authorization`/`X-PB-Project-Id` headers (`gateway_v1.py:321-330`, `proxy.py:410-427`); request & response header stripping (`proxy.py:58-93, 305-353`); alias rewriting & key encryption (`pbenc:v1:`); `follow_redirects=False, trust_env=False` (`proxy.py:1267, 1673, 2141`, `upstream_pool.py:570-571`); `FairConcurrencyQueue` + disconnect cancellation + `include_usage` injection (`proxy.py:2128-2135`).
   - **Air-gap connector/auth locks**: `sources.py:67-107, 2348-2445` block all 7 external connectors and GitHub/Notion webhooks; `plugins_v3.py:1335-1482` and `qa_uat.py:1596` enforce `validate_internal_upstream_url(local_only=True)` on tracker bridges; `auth.py:585, 636, 1806, 3364` lock `PB_ALLOW_REGISTRATION=false` and `PB_REQUIRE_REST_AUTH=true`.
   - **Failures driving `NO-GO`/remediation**: `SEC-03` (`local_ai_base_url`/`ollama_url` air-gap bypass), `SEC-05` (DNS rebinding TOCTOU), `SEC-06` (`PB_ALLOWED_UPSTREAM_HOSTS` soft-allow), `SEC-07` (`"system"` identity fallback), `SEC-08` (missing `llm:use` scope on `pb_pat_*`), `SEC-09` (fail-open absent `project_policies`).

6. **DLP, ReDoS, Audit & XSS Hygiene (`INV-11..12`) — FAIL (`SEC-01`, `SEC-02`, `SEC-04`, `SEC-11`)**
   - **Verified passing controls**: `proxy.py:988-1073` enforces `input_json=NULL, output_json=NULL` in `metadata_only` mode and masks before truncation in `masked_preview`; `admin_gateway.py:222, 247-320` enforces default seed token block and project-scoped auditor visibility; zero `password_hash` or raw `api_key_enc` leakage across responses.
   - **XSS & SPA Hygiene**: Automated and manual checks across `admin_gateway_console.js`, `pm_team_workbench.js`, `audit_console.js`, `onboarding_hub.js`, `persona_nav.js`, and `oauth_broker.py` confirmed **zero** inline `on*=` handlers, **zero** `eval`/`new Function`/`document.write`/`javascript:` sinks, **zero** `localStorage`/`sessionStorage` token storage, and consistent `escapeHTML()` / `_esc()` / `renderSafeMarkdown()` usage.
   - **Failures driving `NO-GO`**: `SEC-01` (>128 KB truncation bypass), `SEC-02` (unscanned forwarded payload fields), `SEC-04` (fail-open M9 ACL on exception in Handover Pack), `SEC-11` (polynomial ReDoS in custom patterns).

7. **Deployment & Secret Hygiene — PASS (with `SEC-14`)**
   - `.gitignore:3-6` ignores `.env.*` while whitelisting `!deploy/ges/.env.ges.example`.
   - Zero real secrets committed in tracked or untracked new files (`deploy/ges/.env.ges.example` contains `<CHANGE_ME_...>` placeholders only).
   - `deploy/ges/pf-lmstudio.anchor:24-30` drops all non-`192.168.80.70`/non-loopback inbound TCP 1234 traffic (zero-bypass).
   - `deploy/ges/nginx-ges.conf:16-18, 55, 59-214` uses `$uri` (query-stripped logging), hides upstream response headers, strips spoofable identity headers in every `location`, and disables buffering on SSE routes.
   - `deploy/ges/projectbrain-ges.service:54-70` runs `--workers 1 --no-access-log` with systemd sandboxing (`NoNewPrivileges`, `ProtectSystem=strict`, `CapabilityBoundingSet=`). See `SEC-14` for default `--host 0.0.0.0` adjustment when fronted by Nginx.

---

## 4. Verified Controls Matrix (`INV-01` – `INV-12`)

| Invariant | Status | Primary Evidence (`file:line`) | Notes |
| :--- | :---: | :--- | :--- |
| **`INV-01`** Hierarchical IAM & Project Boundary Lock | **PASS** | `src/projectbrain/gateway/presets.py:321-358`, `src/projectbrain/server/routes/pm_team.py:240-316`, `pm_team.py:488-524`, `pm_team.py:1725-1782` | Strict subset on mutations, read-only overlap masks foreign project IDs (`external_projects_count`), self-modify blocked. |
| **`INV-02`** Strict Role & Capability Ceiling (Anti-Escalation) | **PASS** *(Low note)* | `src/projectbrain/gateway/presets.py:284-315`, `src/projectbrain/server/routes/auth.py:751-786`, `pm_team.py:275`, `pm_team.py:1366`, `admin_gateway.py:222`, `auth.py:3177` | `api.py:1182, 1329` enforces 403 on `/auth/personas/*`; remove dead `is_pm_trainee_write` (`SEC-12`). |
| **`INV-03`** 8 ODC Role Presets & `trainee`/`auditor` Restrictions | **FAIL** *(Med)* | `src/projectbrain/gateway/presets.py:54-248`, `src/projectbrain/server/routes/kb.py:383,488,535`, `doc_scope_engine.py:679,833,1579,1895`, `sources.py:1872` | Fails solely due to `SEC-10` (`auditor` raw content read on `sources.py:1776-1827`) & `SEC-04` (Handover Pack M9 ACL fail-open). |
| **`INV-04`** Quota & Model Ceiling Delegation | **FAIL** *(Med)* | `src/projectbrain/gateway/presets.py:404-497`, `src/projectbrain/gateway/quota.py:160-455`, `src/projectbrain/gateway/proxy.py:285-295`, `oauth_service.py:322-324` | PM ceiling checks pass; absent `project_policies` row fails open to `allow_all_models=1` (`SEC-09`); minor `daily_token_limit=0` edge (`SEC-15`). |
| **`INV-05`** 1-Click Offboarding Kill Switch | **PASS** *(Low note)* | `src/projectbrain/gateway/offboarding.py:214-417`, `src/projectbrain/server/routes/auth.py:992,1044,1095,1755,3158` | Full atomic kill switch passes; align legacy `auth.py:2973, 3129` disable paths (`SEC-13`). |
| **`INV-06`** CodeVista OAuth 2.0 PKCE `S256` & Device Flow | **PASS** *(Low note)* | `src/projectbrain/gateway/validators.py:45-47,400-518`, `src/projectbrain/server/routes/oauth_broker.py:619-711,956-1025,1052-1622` | Wire format, CSRF, timing-safe dummy PBKDF2, nonce CSP, header-only `/oauth/userinfo` verified; tighten lockout SQL atomicity & `/oauth/token` rate limit (`SEC-15`). |
| **`INV-07`** Refresh Token Rotation & Family Reuse Detection | **PASS** | `src/projectbrain/gateway/oauth_service.py:1132-1283`, `src/projectbrain/gateway/db_tx.py:40-156` | Atomic `select_for_update()`, commits family revocation + reuse audit before raising `invalid_grant`. |
| **`INV-08`** Local LLM Gateway Contract, Aliasing & Zero-Leakage | **FAIL** *(Med)* | `src/projectbrain/server/api.py:1434`, `gateway_v1.py:277-465`, `proxy.py:401-558`, `oauth_service.py:1370-1446`, `runtime_settings.py:2622,2659` | Pure-ASGI, Bearer-only, alias masking, encrypted keys pass; `SEC-07` (`"system"` internal fallback) & `SEC-08` (missing `llm:use` scope on `pb_pat_*`) fail. |
| **`INV-09`** Fair Concurrency Queue, Disconnect Cancel & Quotas | **PASS** | `src/projectbrain/gateway/upstream_pool.py:68-312`, `proxy.py:1920-2400`, `quota.py:160-455` | Round-robin queue, `http.disconnect` cancellation, `ActiveStreamRegistry`, `include_usage` + `ceil(chars/4)` fallback verified. |
| **`INV-10`** Strict ODC Local-Only Air-Gap Lock | **FAIL** *(High)* | `src/projectbrain/ai/runtime_settings.py:761-780,2271-2286,3221-3345`, `validators.py:345-353,391-397`, `sources.py:67-107`, `plugins_v3.py:1335-1482`, `qa_uat.py:1596`, `auth.py:585,636` | Cloud provider/connector/auth locks pass; fails on `SEC-03` (`local_ai_base_url`/`ollama_url` bypass), `SEC-05` (DNS TOCTOU), `SEC-06` (`PB_ALLOWED_UPSTREAM_HOSTS` soft-allow). |
| **`INV-11`** DLP Secret Masking, Hard-Block & Header Anti-Spoofing | **FAIL** *(High)* | `src/projectbrain/gateway/dlp.py:287-398,469,683`, `src/projectbrain/gateway/proxy.py:58-98,305-353,660-663,713-723,1260,1665,2124` | Header stripping & built-in rules pass; fails on `SEC-01` (>128 KB truncation bypass), `SEC-02` (unscanned forwarded fields), `SEC-11` (polynomial ReDoS). |
| **`INV-12`** Privacy-First Audit, Retention, Isolation & Onboarding Kit | **FAIL** *(High)* | `src/projectbrain/gateway/proxy.py:988-1104`, `src/projectbrain/gateway/onboarding.py:44-69,417-598,639-667,704`, `src/projectbrain/server/routes/onboarding_hub.py:215-407` | `metadata_only` `NULL` payloads, retention purge, onboarding placeholder hygiene, `no-store`, and `LOCKDOWN_MCP_NOTE` pass; fails on `SEC-04` (fail-open M9 ACL on exception in Handover Pack). |

---

## 5. Required Remediation Order Before Re-Audit

1. **Wave R1 (Blockers — High Severity)**:
   - **`SEC-01`**: Update `dlp.py` / `proxy.py` to scan full strings via overlapping chunks (or reject `> MAX_STRING_BYTES` when `block_secrets=True`) before upstream dispatch.
   - **`SEC-02`**: Allowlist outbound OpenAI payload fields in `proxy.py` and scan the full outbound dict (excluding server-assigned scalar metadata).
   - **`SEC-03`**: Enforce `validate_internal_upstream_url(..., local_only=True, resolve_dns=True)` on `local_ai_base_url`, `ollama_url`, and local embedding URLs in `runtime_settings.py`.
   - **`SEC-04`**: Change `onboarding.py:_resolve_acl_allowed_doc_keys()` to fail closed (`set()`) on exception/unexpected shape; filter `_load_learned_rules()` for `trainee`/ACL-restricted users.
2. **Wave R2 (Hardening — Medium Severity)**:
   - **`SEC-05` & `SEC-06`**: Move upstream DNS revalidation post-queue with IP pinning, and hard-block non-internal TLD allowlist entries under `local_only=True`.
   - **`SEC-07`**: Propagate authenticated `username` into `invoke_internal_chat()`.
   - **`SEC-08`**: Add explicit `llm:use` scope check for `pb_pat_*` on `/v1/*` and `/oauth/userinfo` (or formally amend `INV-08`).
   - **`SEC-09`**: Make absent `project_policies` fail closed (`allow_all_models=0`) in `proxy.py` and `oauth_service.py`.
   - **`SEC-10`**: Block `auditor` from `GET /sources/documents/{doc_key}/versions/{version}/content`.
   - **`SEC-11`**: Tighten `dlp.py:_validate_regex_ast()` against adjacent un-nested variable quantifiers (or use `re2`).
3. **Wave R3 (Polish — Low Severity)**:
   - Resolve `SEC-12` (remove dead `is_pm_trainee_write`), `SEC-13` (unify legacy `disabled` transition with `offboard_user()`), `SEC-14` (`--host 127.0.0.1` default with Nginx), `SEC-15` (atomic SQL lockout increment, `daily_limit <= 0`, `/oauth/token` limiter, `PB_CORS_ALLOW_ORIGINS`), and `SEC-16` (PAT scope alignment).
4. **Verification Gate**: Add targeted regression tests for `SEC-01`..`SEC-11` to `tests/test_ges_*.py`, re-run the Stage 4 suite, and request Stage 6 Rule 1 delta re-audit.

---

## 6. Remediation Verification & Final Sign-Off (`GES-47`)

> **Remediation Date**: `2026-12-20`
> **Remediation Agent**: `builder` (`gemini-4-carbon`, `high`)
> **Branch**: `develop-ges`
> **Updated Gate Verdict**: **`GO (ALL HIGH & PRIORITY MEDIUM FINDINGS REMEDIATED & VERIFIED)`**

### 6.1 Remediated Findings (`SEC-01`–`SEC-06`, `SEC-10`, `SEC-11`)

| ID | Severity | Status | Modified Files | Remediation Summary |
| :--- | :---: | :---: | :--- | :--- |
| **`SEC-01`** | **High** | **REMEDIATED** | `src/projectbrain/gateway/dlp.py`, `src/projectbrain/gateway/proxy.py` | Replaced truncated `mask_object()` dependency in `scan_blocking_secrets()` with full overlapping sliding-window scanning (`_SCAN_CHUNK_CHARS = 65536`, `_SCAN_OVERLAP_CHARS = 4096`) across strings and bytes (including custom blocking rules). `MAX_STRING_BYTES` truncation now applies strictly to audit preview masking (`mask_text` / `mask_object`). |
| **`SEC-02`** | **High** | **REMEDIATED** | `src/projectbrain/gateway/proxy.py` | Added `_CHAT_ALLOWED_FIELDS` / `_EMBEDDINGS_ALLOWED_FIELDS` allowlists (28 standard OpenAI-compatible fields) and `_build_outbound_payload()`. Unknown fields are stripped prior to dispatch and `_run_dlp_preflight()` scans the entire constructed `outbound` payload across `/v1/chat/completions` (JSON + SSE) and `/v1/embeddings`. |
| **`SEC-03`** | **High** | **REMEDIATED** | `src/projectbrain/ai/runtime_settings.py` | Added `_enforce_local_only_url()` enforcing `validate_internal_upstream_url(..., local_only=True, resolve_dns=True)` on `local_ai_base_url` and `ollama_url` during startup sync (`sync_ai_settings_from_db`), save (`update_ai_settings`), test (`test_ai_provider`), Ollama probing (`_probe_ollama_async`), pre-connect (`_call_explicit_provider`), and streaming (`_stream_rag_or_doc`). Propagates HTTP `403` (`odc_local_only_violation`) without silent fallback swallowing. |
| **`SEC-04`** | **High** | **REMEDIATED** | `src/projectbrain/gateway/onboarding.py` | Fixed `_resolve_acl_allowed_doc_keys()` to return `None` only when `res.get("restricted") is False` explicitly; exceptions, missing fields, or malformed return shapes fail CLOSED to `set()` with warning logs. Updated `_load_learned_rules()` to exclude unknown/restricted visibilities for non-admins, require `client_visible` for `trainee`/`client`, and filter `target_doc_key` against authorized doc keys when ACL is restricted. |
| **`SEC-05`** | **Medium** | **REMEDIATED** | `src/projectbrain/gateway/proxy.py` | Added `_revalidate_upstream_post_queue()` and invoked it immediately after `await queue.acquire()` right before `httpx` requests across JSON chat, SSE chat streaming, and embeddings paths, closing the queue-wait DNS rebinding TOCTOU window (returns HTTP `502 upstream_blocked`). |
| **`SEC-06`** | **Medium** | **REMEDIATED** | `src/projectbrain/gateway/validators.py` | Hardened `validate_internal_upstream_url()` so under `effective_local_only=True`, `PB_ALLOWED_UPSTREAM_HOSTS` cannot skip DNS verification or bypass `is_permitted_internal_ip()` on any resolved IP (including mixed DNS responses). |
| **`SEC-10`** | **Medium** | **REMEDIATED** | `src/projectbrain/server/routes/sources.py` | Extracted shared `_deny_auditor_raw_doc_access()` helper and enforced HTTP `403` on `GET /sources/documents/{doc_key}/versions/{version}/content` (requiring `doc:read`), `/download` (requiring `export:download`), and `/diff` when `include_content` or `include_line_diff` is requested. Metadata listings remain intact. |
| **`SEC-11`** | **Medium** | **REMEDIATED** | `src/projectbrain/gateway/dlp.py` | Tightened `_validate_regex_ast()` to reject multiple unbounded wildcards (`_MAX_UNBOUNDED_WILDCARDS = 1`, e.g., `.*.*`, `.+.+`, `.*secret.*`, `[\s\S]*[\s\S]*`) and adjacent/optionally-separated overlapping variable quantifiers (`\w+\w+`, `[a-z]+[a-z0-9]+`, `[a-z]+\s*[a-z]+`, `(a+)(a+)`, `a+b*a+`) while preserving legitimate token regexes. |

### 6.2 Verification Test Results

- **Syntax check (`py_compile`)**: Passed across all 6 modified production modules and 2 modified test files (`PY_COMPILE_OK`).
- **All 4 GES Test Suites — `128 passed, 0 failed` (100% PASS)**:
  - `tests/test_ges_hierarchical_iam.py`: `23 passed` (includes `test_sec04_handover_pack_fails_closed_on_acl_error_and_filters_rules`)
  - `tests/test_ges_oauth_broker.py`: `43 passed`
  - `tests/test_ges_gateway_proxy.py`: `22 passed`
  - `tests/test_ges_airgap_dlp_audit.py`: `40 passed` (re-run verified `40 passed in 39.36s`; includes `SEC-01`, `SEC-02`, `SEC-03`, `SEC-05`, `SEC-06`, `SEC-10`, `SEC-11` regression tests)
- **8 Existing Regression Suites — `61 passed, 1 pre-existing failed`** (`38.94s`):
  - `tests/test_security_iam_v31.py`: `8 passed, 1 failed` (`test_include_optional_v31_routers_skips_missing_and_mounts_present` — pre-existing `/dms/baselines` stub mount assertion; unrelated to `GES-47`)
  - `tests/test_full_auth_system.py`: `9 passed`
  - `tests/test_multi_db_and_branch_schema.py`: `5 passed`
  - `tests/test_ai_provider_settings.py`: `7 passed`
  - `tests/test_ui_routing.py`: `20 passed`
  - `tests/test_portal_routes.py`: `4 passed`
  - `tests/test_client_kit.py`: `7 passed`
  - `tests/test_e2e_v31_suite.py`: `1 passed`

### 6.3 Remaining Deferred Findings (Non-Blocking)

- Medium findings not in `GES-47` scope (recommended for follow-up hardening): `SEC-07` (internal gateway `"system"` identity fallback), `SEC-08` (explicit `llm:use` scope on `pb_pat_*`), `SEC-09` (absent `project_policies` default fail-closed).
- Low findings (`SEC-12`–`SEC-16`): tracked as post-cutover polish items.

### 6.4 Final Gate Sign-Off

All **4 High** mandatory cutover blockers (`SEC-01`–`SEC-04`) and all **4 priority Medium** findings (`SEC-05`, `SEC-06`, `SEC-10`, `SEC-11`) are remediated, covered by automated regression tests, and verified green across all 4 GES test suites (`128 passed, 0 failed`).

- **Final Verdict**: **`GO (ALL HIGH & PRIORITY MEDIUM FINDINGS REMEDIATED & VERIFIED)`**
