# Final End-to-End Enterprise ODC Security Audit Report — Phase 4 (`ges-live-graph-and-workflows`)

- **Audit Task**: `P4-11` (`security-auditor`, Rule 1 Locked — AGY Carbon)
- **Model Engine**: `gemini-4-carbon` (`reasoning_effort: high`)
- **Program / Scope**: Final E2E Enterprise ODC Security Audit — `INV-WF-01` .. `INV-WF-12` + Phase 4 Governance, Encrypted Session Vault, Two-Person Approval Gate, CodeVista Local Confirm, MCP RBAC, M8 v2 Anti-Poisoning & Runbook/Secret Hygiene
- **Target Repository**: `/home/andrew/Documents/local-device/Project-Brain`
- **Audit Date (UTC)**: `2026-12-21`
- **Baseline Test Evidence**: [phase4_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/phase4_test_report.json) (`PASS` — Gate 1: `15/15` `test_wf_phase4_enterprise.py` + `projectbrain_ges` role seed sync; Gate 2: **`586/586`** full program regression; Gate 3: Live Chrome E2E on `http://192.168.80.70:8090/app/workflows?view=approvals` with `157` requests, `0` external non-LAN requests, `0` CSP violations, `0` console errors, `0` uncaught exceptions, full ephemeral cleanup, legacy `:8080` untouched)
- **Prior Audit Continuity**:
  - [phase1_security_audit.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/security/phase1_security_audit.md) (`APPROVED` — `0C / 0H / 2M / 8L / 8I`; both Medium items **`P1-SEC-01` & `P1-SEC-02` now VERIFIED FIXED**)
  - [phase2_security_audit.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/security/phase2_security_audit.md) (`APPROVED` — `0C / 0H / 3M / 6L / 4I`; all 3 Medium items **`M-01`, `M-02`, `M-03` now VERIFIED FIXED**)
  - [phase3_security_audit.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/security/phase3_security_audit.md) (`APPROVED` — `0C / 0H / 0M / 5L / 5I`)

---

## Executive Security Verdict

> **Final Enterprise Verdict: `APPROVED`** *(**0 CRITICAL**, **0 HIGH**, **0 MEDIUM**, **6** new Phase 4 **LOW**, **6** **INFO**; tracked prior-phase non-blocking LOW carry-overs documented below)*

All **12 formal invariants (`INV-WF-01` .. `INV-WF-12`)** and all **6 Phase 4 enterprise governance controls** pass security verification with **zero critical, high, or medium vulnerabilities**, **586/586** regression tests passing, **zero real secrets** across `git diff` / runbook / Phase 4 modules, and **all 5 prior-phase Medium findings remediated and empirically confirmed fixed**.

No application code was modified during this audit.

---

## 1. Audited Files (Phase 4 Primary Scope)

| Component | File | SHA-256 | Security Responsibility |
|---|---|---|---|
| Encrypted Session Vault | [session_vault.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/session_vault.py) | `55db6833a2048b1ee5073ea2647a6f750136ccff19135efa5b8dd8b5f93dde86` | Fail-closed `PB_WF_ENABLE_SESSION_VAULT`, `pbenc:v1:` encryption envelope check, metadata-only CRUD, RAM-only internal decrypt |
| CodeVista Capabilities | [codevista_capability.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/codevista_capability.py) | `20a6828622966bb5e2c3a0212353751b9ab201e65be742b7393266a43996a621` | Draft 2020-12 schemas for `codevista.ide_task` (`high`, `requires_approval=True`, `idempotent=False`) & `codevista.open_and_query` |
| CodeVista Client Adapter | [codevista_adapter.py](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/codevista_adapter.py) | `a6363a99f57f349259edc251c07d74881c222c04a19bca140aac8ee1d0da16a7` | Mandatory fail-closed `confirm_callback`, `shell=False` argv list, traversal/symlink/flag/wrapper blocking, `< 500ms` cancel |
| Approval Inbox UI | [workflow_approvals.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js) | `200ae0508af9826a1d2533e6391c97e03a48a0c3b1dfd60ca0ce6578a2bd5140` | Air-gap ES module, XSS-safe `esc()`/`textContent`, client-side DLP masking, mandatory reject note, `two_person_approval_required` UX |
| Workflow REST/SSE/WS | [workflows.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py) | `b829f9c2a66d78a7d4860fd5681784c4eb33942288d3e3d65950f09ebd453c7a` | RBAC-before-flag on `/session-secrets`, `Cache-Control: private, no-store`, `/approvals/{id}/decide`, run/WS/SSE auth |
| DAG Orchestrator | [dag_engine.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py) | `ab40fe4dcd2a1c6219ef2a205298ad30025cbc2aa6513921c87c83d81bbc77c4` | Global + per-node `require_two_person` enforcement, approval gates, Kill Switch, M8 v2 recurring failure hook |
| App Middleware & CSP | [api.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py) | `341dedee6937a5c3aab08a9a03c27db015926ef92e40cb17b0ac28915c2c5726` | Strict Zero-CDN CSP (`script-src 'self'`), `_McpAsgiMiddleware` `allowed_tools` & `_is_write_tool`, `portal:only` block |
| MCP Server Tools | [mcp.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py) | `78f086bc940f350a351e354650ca8d59e5283db0931d0dd0fcd8bd1142902bc4` | `projectbrain_trigger_workflow` (`readOnlyHint=False`), `projectbrain_get_workflow_run` (`readOnlyHint=True`), RBAC & DLP masking |
| Role Catalog | [role_catalog.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/role_catalog.py) | `1d6280e32518a3c90202ee9554dc4a5d7a62e17fa61be767dca11729b82b84c0` | `_SEED_CAPABILITY_UPGRADES`, `_SEED_MCP_TOOL_UPGRADES`, `auditor` locked to `__none__`, idempotent seed sync |
| Default Roles Seed | [default_roles_seed.json](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/default_roles_seed.json) | `cf6594018de34a74ce24b7b12b2a039537e9398d50a395cd743c9370abaa5117` | 10-role RBAC & MCP tool seed matrix (admin wildcard, pm/tech_lead/ba/qc trigger, dev* read-only, trainee excluded, auditor `__none__`) |
| M8 v2 Consolidator | [mistake_consolidator.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/mistake_consolidator.py) | `b6da1588a4eafdbc963204fa5d3a75ac20087d378c885dd6beab4c3a8438f690` | `ingest_workflow_mistake_report()`, `_sanitize_workflow_mistake_field()`, `visibility="internal"`, DLP + anti-poisoning |
| Operator Runbook | [ges-live-graph-and-workflows.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/runbooks/ges-live-graph-and-workflows.md) | `a6f0a734cb8e53652cb2b8b7d6c73a6bc1623346840ee6875b9265eb33579b3a` | Placeholder-only env guidance, Kill Switch SOP, TLS/VLAN policy, troubleshooting matrix |

**Cross-checked supporting files (read-only)**: [security_guards.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/security_guards.py), [store.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/store.py), [dlp.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/dlp.py), [schema.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py), [workspace_guard.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/workspace_guard.py), [client_registry.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/client_registry.py), [auth.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/auth.py), [019_dynamic_workflows.sql](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/migrations/019_dynamic_workflows.sql), [db.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/db.py), [config.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/config.py).

---

## 2. Full E2E Formal Invariant Compliance Matrix (`INV-WF-01` .. `INV-WF-12`)

| Invariant | Status | E2E Evidence & Phase 1–4 Continuity |
|---|---|---|
| **`INV-WF-01` — Fail-Closed Workspace Root** | **PASS** | Empty/system/home `PB_PROJECT_WORKSPACE_ROOT` yields `503 workspace_root_unconfigured` with zero OS host path disclosure (`phase1_security_audit.md` + `586/586` regression). |
| **`INV-WF-02` — Path Traversal & Control-Char Defense** | **PASS** | `workspace_guard.resolve_safe_dir()` and `pb_runner/codevista_adapter.resolve_workspace_rel_path()` both reject `..`, leading `/` or `\`, Windows drives (`^[A-Za-z]:`), `~`, `:`, control chars, shell metacharacters, and leading CLI flags. Empirically verified (`12/12` malicious CodeVista paths blocked). |
| **`INV-WF-03` — Symlink Escape Defense** | **PASS** | Segment-by-segment `is_symlink()` + `is_relative_to(root_path)` enforced across `workspace_guard.py`, `extractor.py`, `build_runner.py`, and `codevista_adapter.py` (empirically verified: symlink `escape` -> `workspace_path_traversal`). |
| **`INV-WF-04` — Sensitive File & Credential Exclusion** | **PASS** | Non-overridable denylist blocks `.env*`, keys, certs, tfstate, DBs. **Prior Medium `P1-SEC-01` VERIFIED FIXED**: direct `resolve_safe_dir("primary", ...)` now blocks **all 8** checked dotdirs (`.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`, `.secrets`, `.git`, `.projectbrain`) with `invalid_path`. |
| **`INV-WF-05` — Strict RBAC Matrix (REST, UI, MCP)** | **PASS** | `default_roles_seed.json` & `role_catalog.py` match exactly across all 10 roles: `workflow:design`/`workflow:run` and `projectbrain_trigger_workflow` restricted to `{admin, pm, tech_lead, ba, qc}`; `workflow:manage_clients`/`workflow:approve_high_risk` restricted to `{admin, pm}`; `developer`/`dev_fe`/`dev_be` have `projectbrain_get_workflow_run` read-only only; `trainee` excluded from both workflow MCP tools; `auditor` locked to `__none__` (`llm_enabled=false`); `client`/`portal:only` hard-blocked `403` across REST, UI, and MCP. |
| **`INV-WF-06` — Sub-Project (`project_id`) Isolation** | **PASS** | All 11 tables in `019_dynamic_workflows.sql` (incl. `workflow_session_secrets` in `_MASTER_ONLY_TABLES`, `core/db.py:73`) enforce `project_id` scoping; `is_project_allowed()` & `validate_pm_target_scope(strict_subset=True)` guard REST, WS, artifacts, session vault, and MCP (`__none__` and cross-project denied). |
| **`INV-WF-07` — Single-Use HMAC-SHA256 Scoped Task Lease** | **PASS** | `lease.py` enforces fail-closed `>= 32B` signing key, `hmac.compare_digest`, CAS single-use consumption (`1× 200` / `9× 403`), SHA-256 hashed enrollment/client tokens. |
| **`INV-WF-08` — URL Prefix Allowlist & Anti-SSRF** | **PASS** | Server `lease.py` & client `pb_runner/url_guard.py` parity blocks wildcards, userinfo, obfuscated IPv4, IMDS/link-local/IPv6-mapped, trailing-dot metadata hosts, sibling confusion, non-loopback CDP, and remote `$ref`/`$dynamicRef`/`$recursiveRef`. **Prior Medium `M-03` VERIFIED FIXED**: cyclic local `$ref` now raises `WorkflowSchemaError(code="invalid_schema")` instead of `RecursionError`, and `$recursiveRef` raises `remote_ref_forbidden`. |
| **`INV-WF-09` — Kill Switch `< 2s` Revocation** | **PASS** | Live Gate 3 Flow C (`12.2ms` `control.revoke`, `17.5ms` WS close, `<< 2000ms` SLA); `codevista_adapter.py` enforces fast SIGTERM/SIGKILL reap (`0.15s` + `0.15s` < `500ms`) and aborts during `confirm_callback` await on `abort_event`. |
| **`INV-WF-10` — Safe Non-`eval` Expression Engine** | **PASS** | Zero `eval`/`exec`/`ast.literal_eval`/`jinja2`/`shell=True` across `workflows/`, `routes/workflows.py`, and `pb_runner/` (`codevista_adapter.py` uses `asyncio.create_subprocess_exec` with `shell=False` argv list only). |
| **`INV-WF-11` — Bidirectional DLP, XSS, Anti-Poisoning, Artifacts & Audit** | **PASS** | **Prior Medium `M-01` VERIFIED FIXED**: `gateway/dlp.py:79,83-84,131` masks `pb_cli_`, `pb_enr_`, and `workflow-lease-token` (`pblease.v1.*`) and hard-blocks outbound lease tokens. **Prior Medium `M-02` VERIFIED FIXED**: `dag_engine.py:2710-2726` enforces `eff_two_person = bool(base_two_person or req_summary.get("require_two_person"))`. `workflow_approvals.js` escapes all dynamic HTML via `esc()`/`textContent`. `ingest_workflow_mistake_report()` enforces DLP + anti-poisoning + `visibility="internal"`. Append-only `workflow_audit_logs` has zero `UPDATE`/`DELETE`. |
| **`INV-WF-12` — Air-Gap Zero-CDN, Strict CSP & Header-Only Auth** | **PASS** | **Prior Medium `P1-SEC-02` VERIFIED FIXED**: `api.py:243-253` enforces `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data: blob:; connect-src 'self' ws: wss:; base-uri 'self'; object-src 'none'; frame-ancestors 'none'` in both `standard` and `dedicated_project` modes. Phase 3 (`262` reqs) & Phase 4 (`157` reqs) live Chrome E2E recorded `0` external non-LAN requests and `0` CSP violations. Zero `EventSource`, zero `?token=` on SSE/WS/runner POSTs, Nginx strips all 9 spoofable headers and logs `ges_no_query`. |

---

## 3. Phase 4 Deep-Dive Security Control Verification

### 3.1 Session Vault (`pbenc:v1:`) — **PASS**
- **Fail-Closed Feature Flag**: `core/config.py:818-819` and `deploy/ges/.env.ges.example:128` default `PB_WF_ENABLE_SESSION_VAULT=false`. `session_vault._require_vault_enabled()` (`L68-76`) accepts only `{"1", "true", "yes"}` and otherwise raises `SessionVaultError(code="feature_not_enabled", status_code=400)` (empirically confirmed).
- **RBAC Precedes Feature Flag (`403` before `400`)**: All 3 endpoints in `routes/workflows.py` (`GET /session-secrets` `L1185-1199`, `PUT /session-secrets/{secret_key}` `L1202-1224`, `DELETE /session-secrets/{secret_key}` `L1227-1247`) invoke `_require_wf_client_mgr(request, project_id)` **before** calling `list_session_secrets` / `put_session_secret` / `delete_session_secret`. Confirmed live in `phase4_test_report.json:92-98`: `qa_p4_qc` -> `403`, `qa_p4_pm` -> `400 feature_not_enabled`.
- **Zero Plaintext in DB / REST / Audit Logs**:
  - `put_session_secret()` (`L223-244`) calls `encrypt_secret()` (`pbenc:v1:fernet:...` or `pbenc:v1:hmac:...`) and fails closed (`503 encryption_failed`) if output lacks `pbenc:v1:` prefix, is empty after prefix, or equals plaintext.
  - `list_session_secrets()` & `put_session_secret()` select only `_METADATA_COLUMNS` plus boolean `has_value` — never `encrypted_value` or plaintext.
  - Audit events (`vault.secret_written`, `vault.secret_deleted`, `vault.secret_accessed`) log only `secret_key`, `label`, `run_id`, and `reason` (never secret values or ciphertext).
- **RAM-Only Internal Decrypt**: Repository-wide grep confirmed `decrypt_session_secret_ram_only()` (`session_vault.py:348`) is **NOT** imported or exposed by any REST route or module outside `session_vault.py`.
- **`Cache-Control: private, no-store`**: `_NO_STORE_HEADERS` (`routes/workflows.py:105`) is returned on all 3 session-secret endpoints (`L1198, L1223, L1246`).
- **Minor Hardening Note**: See **`P4-SEC-01` (LOW)** regarding `security_guards._get_master_secret_bytes()` ephemeral-key fallback and `Cache-Control` on error responses.

### 3.2 Two-Person Approval Gate & Approval Inbox (`workflow_approvals.js`) — **PASS**
- **Mandatory Reject Note**: Enforced on **both** backend (`store.py:1574-1579`, strips whitespace, raises `400 rejection_comment_required`) and frontend (`workflow_approvals.js:513, 555-558`).
- **Self-Approval Blocked (Global OR Per-Node)**:
  - `dag_engine.py:237-245` (`_get_effective_two_person_flag`) reads explicit node bool when creating `workflow_approvals.request_summary["require_two_person"]` (`L1803`), while `decide_approval()` (`L2710-2726`) evaluates `base_two_person = _get_effective_two_person_flag()` (with `node=None`, global env) OR `bool(req_summary.get("require_two_person"))`.
  - Empirically verified: global `true` + node `require_two_person=False` -> **`True`** (cannot downgrade global policy!). Global `false` + node `require_two_person=True` -> **`True`** (per-node enforced!).
  - `store.py:1622-1627, 1663-1678` checks case-insensitive `requested_by == decided_by` inside `atomic_txn()`, logs `approval.self_approval_denied`, and returns `403 two_person_approval_required`. Self-rejection remains permitted (with mandatory comment).
- **Atomic Race Protection**: `store.py:1629-1640` uses CAS `WHERE approval_id = ? AND status = 'pending'` requiring `rc == 1`, rejecting concurrent decisions or expired approvals with `409`.
- **XSS-Safe Air-Gap UI (`workflow_approvals.js`)**:
  - Zero CDN URLs, zero `EventSource`, zero `eval`/`new Function`, zero raw `navigator.clipboard.writeText`, zero `?token=`, `credentials: 'same-origin'` via `PBWorkbench.apiFetch`.
  - All `9` `innerHTML` assignments (`L498, 608, 613, 623, 630, 635, 683, 748, 782`) use static templates or escape every dynamic field (`workflowName`, `runId`, `step_run_id`, `capabilityId`, `requestedBy`, `decided_by`, `decision_note`, `summaryLines`, `tab.label`, `msg`, `title`, `approvalId`, `expires_at`) via `esc()`. `showDlgError()` (`L549`) uses `textContent`. Live Chrome E2E (`157` requests): `0` external requests, `0` CSP violations.
  - Client-side `maskDlpDeep()`/`maskDlpText()` masks bearer tokens, API keys, and credential pairs before display (see **`P4-SEC-03` (LOW)** to add `pb_*`/`pblease.v1.*` parity).

### 3.3 CodeVista Local Confirmation & Subprocess Safety — **PASS**
- **Fail-Closed Confirmation Gate**: `codevista_adapter.py:602-614, 646-668` raises `CodeVistaConfirmationDeniedError(code="local_dev_confirmation_denied")` whenever `confirm_callback` is `None` (headless), returns anything other than strict `True`, or raises an exception.
- **Cannot Bypass via Payload**: `execute_ide_task()` (`L853-873`) ignores `task_input.get("require_local_confirm")` completely and hardcodes `"require_local_confirm": True` and `mandatory=True`. Empirically verified: `confirm_callback=None` + `require_local_confirm=False` -> **`BLOCKED (local_dev_confirmation_denied)`**.
- **Read-Only Query Default**: `execute_open_and_query()` defaults to `require_confirm_for_query=True` (constructor-only, not payload-controllable) -> fails closed (`local_dev_confirmation_denied`).
- **Descriptor Validation**: `codevista_capability.py` validates cleanly against `validate_capability_descriptor(..., allow_server_prefix=False)`; `codevista.ide_task` is marked `risk_level="high"`, `requires_approval=True`, `idempotent=False`, `additionalProperties=False`.
- **`shell=False` Argv List Only**: `L694-700` invokes `asyncio.create_subprocess_exec(*argv, cwd=str(cwd), stdin=DEVNULL, stdout=PIPE, stderr=PIPE)` with zero shell wrapping; `validate_codevista_bin()` (`L304-308`) explicitly bans `.bat`, `.cmd`, `.sh`, `.ps1` wrappers.
- **Traversal, Symlink & Flag Injection Blocked**: Empirically verified: `12/12` malicious paths (`../outside`, `a/../../outside`, `/etc`, `C:\Windows`, `C:foo`, `~`, symlink `escape`, `-rf`, `--exec=foo`, `a;b`, `a\x00b`, `a\nb`), `9/9` malicious prompts (`--exec=id`, `-c id`, `;`, `&&`, `|`, `$(id)`, `` `id` ``, `\x00`, `\r`), and `6/6` unsafe binaries blocked with `CodeVistaSecurityError`.
- Minor hardening notes: **`P4-SEC-04` (LOW)** (`workspace_root=None` fallback to `cwd`, unbounded `proc.communicate()` buffering before `256 KiB` slice, optional dotdir exclusion).

### 3.4 MCP RBAC (`projectbrain_trigger_workflow`, `projectbrain_get_workflow_run`) — **PASS**
- **Role Seed & Upgrade Sync (`default_roles_seed.json`, `role_catalog.py`)**: Verified programmatically across all 10 roles AND live in `projectbrain_ges` (`phase4_test_report.json:23-44, 99-114`):
  - `admin`: wildcard `*`, all 4 `workflow:*` caps.
  - `pm`, `tech_lead`, `ba`, `qc`: `workflow:design`, `workflow:run`, `projectbrain_trigger_workflow`, `projectbrain_get_workflow_run`. (`workflow:manage_clients` and `workflow:approve_high_risk` reserved for `admin` & `pm` only.)
  - `developer`, `dev_fe`, `dev_be`: `projectbrain_get_workflow_run` **only** (no trigger tool, no `workflow:*` caps).
  - `trainee`: **neither** tool, no `workflow:*` caps.
  - `auditor`: locked to `allowed_tools="__none__"`, `llm_enabled=false`, zero MCP access.
  - `client` (`portal:only`): hard-blocked `403` in `_McpAsgiMiddleware` (`api.py:763-768`), `_check_mcp_auth_context` (`mcp.py:213-220`), and both tool RBAC helpers.
- **Defense-in-Depth Runtime Checks**:
  - `_McpAsgiMiddleware` (`api.py:770-841`) enforces `__none__` project rejection, `is_project_allowed()`, explicit `project_id` for scoped accounts, `allowed_tools` allowlist on `tools/list` & `tools/call`, and `_is_write_tool()` (verified empirically: `_is_write_tool('projectbrain_trigger_workflow') == True` via `ToolAnnotations(readOnlyHint=False)`, `_is_write_tool('projectbrain_get_workflow_run') == False`).
  - `_check_mcp_workflow_trigger_rbac()` (`mcp.py:6811-6850`) requires authenticated session, rejects `__none__`, `portal:only`, non-`collaborator`, missing `workflow:run`, and personas outside `{"admin", "pm", "tech_lead", "ba", "qc"}`.
  - `_check_mcp_workflow_view_rbac()` (`mcp.py:6853-6897`) requires authenticated session, rejects `auditor`/`client`/`trainee`, `portal:only`, `__none__`, and cross-project requests.
- **Zero Approval-Gate Bypass**: `projectbrain_trigger_workflow` (`mcp.py:6993-7016`) requires `wf_status == "active"`, sets `trigger_type="mcp"`, passes caller `actor_username`/`actor_role`/`actor_persona`/`actor_capabilities` into `engine.start_run()`, and `start_run()` (`dag_engine.py:785-900`) applies **identical** approval gates regardless of `trigger_type`.
- **DLP Masking**: Both tools wrap responses and errors in `mask_object()` / `mask_text()`.
- Minor hardening note: **`P4-SEC-02` (LOW)** (remote-mode URL path quoting for `clean_wf_id` / `clean_run_id`).

### 3.5 M8 v2 Anti-Poisoning (`ingest_workflow_mistake_report`) — **PASS**
- **Sanitization of ALL Fields**: `_sanitize_workflow_mistake_field()` (`mistake_consolidator.py:999-1014`) applies `mask_text()` -> `strip_memory_echo_blocks()` -> `strip_prompt_injection_delimiters()` -> `strip_external_markdown_images()` -> `mask_text()` (post-strip second pass) on `workflow_id`, `workflow_name`, `node_id`, `capability_id`, `error_code`, `error_summary`, `actor_username`, `run_ids`, `composed_summary`, `subject`, `facet`, `doc_key`, and `final_evidence`.
- **Empirically Verified** against adversarial input containing `<pb_learned_rules>`, `<pb_pitfalls>`, `<hindsight_memory>`, `![img](https://evil.example/t.png)`, `<img src='https://evil.example/t2.png'>`, `<|im_start|>system...<|im_end|>`, `pb_cli_*`, `sk-*`, and `pblease.v1.*`: all echo blocks, external images, ChatML delimiters, and secret tokens stripped/masked cleanly. *(Minor coverage note: **`P4-SEC-05` (LOW)**.)*
- **Forced Provenance & Internal Visibility**: Hardcodes `source_surface="workflow_engine"`, `signal_source="workflow_engine"`, `report_kind="workflow_failure"`, `claim_type="verified_fact"`, `visibility="internal"` (`mistake_consolidator.py:1208-1222`) — prevents poisoned records from leaking to client portal views.
- **`cancelled` / `killed` Runs Strictly Ignored**: `dag_engine.py:420, 450-454, 480` ignores any `status != "failed"`, excludes `error_code.lower() in {"cancelled", "killed", "step_cancelled"}`, counts strictly `s.status = 'failed'` in a 24h window, triggers on multiples of `_RECURRING_FAILURE_THRESHOLD`, and swallows errors gracefully (`try/except`) so consolidation never interrupts workflow runs.

### 3.6 Secret, Runbook & Supply-Chain Hygiene — **PASS**
- **`git diff -U0` (all added lines across modified files)**: **`0`** regex hits, **`0`** DLP hits.
- **Tracked Sensitive Files (`git ls-files`)**: Only `.env.prod.example` and `deploy/ges/.env.ges.example` (templates with `<CHANGE_ME_...>` placeholders; zero committed `.env`, `.pem`, `.key`, `.p12`, `.pfx`, `.jks`, `credentials.json`, or `secrets.*`).
- **`docs/runbooks/ges-live-graph-and-workflows.md`**: **`0` real secrets/API keys/passwords** (2 scanner hits confirmed benign: L201 explicit placeholder `pb_enr_REPLACE_WITH_ONE_TIME_TOKEN`, L215 prose mention `pb_cli_...`). *(Minor documentation accuracy note: **`P4-SEC-06` (LOW)**.)*
- **Phase 4 Source Scan**: Across all 12 primary audited files, `0` real secrets (`api.py:538,1002` are pre-existing variable-name false positives `self.inject_token` and `proj_ctx_token`).

---

## 4. Prior Phase 1–3 Findings Closure & Carry-Over Tracker

| Prior ID | Original Severity | Current Status | Verification Evidence |
|---|---|---|---|
| **`P1-SEC-01`** (direct dotdir `rel_path` in `workspace_guard.py`) | MEDIUM | **`FIXED`** | All 8 tested dotdirs (`.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`, `.secrets`, `.git`, `.projectbrain`) return `BLOCKED(invalid_path)`. |
| **`P1-SEC-02`** (external CDNs & `script-src 'unsafe-inline'`) | MEDIUM | **`FIXED`** | Zero CDNs, `script-src 'self'` across both modes; Phase 3 (`262` reqs) & Phase 4 (`157` reqs) Chrome E2E had `0` external reqs & `0` CSP violations. |
| **`P2 M-01`** (`dlp.py` workflow tokens) | MEDIUM | **`FIXED`** | `dlp.py:79,83-84,131` masks `pb_cli_`, `pb_enr_`, `pblease.v1.*` and hard-blocks `workflow-lease-token`. |
| **`P2 M-02`** (per-node `require_two_person`) | MEDIUM | **`FIXED`** | `dag_engine.py:2710-2726` enforces `global OR persisted req_summary["require_two_person"]`. |
| **`P2 M-03`** (cyclic `$ref` & `$recursiveRef`) | MEDIUM | **`FIXED`** | Cyclic `$ref` raises `WorkflowSchemaError(invalid_schema)`; `$recursiveRef` raises `remote_ref_forbidden`. |
| **`P1-SEC-08` / `P2 L-02` / `P3 L-03`** (non-SSE `/workflows/*` query-token fallback) | LOW | `OPEN (LOW)` | SSE streams, WS, and runner POSTs strictly reject `?token=`/`?access_token=`/`?api_key=`; non-stream GETs (incl. `/session-secrets`, `/artifacts`) still inherit `auth.extract_bearer_token()` query fallback. Mitigated by Nginx `ges_no_query` & header-only UI. |
| **`P2 L-01`** (`revoke_client` `actor_allowed_projects=None`) | LOW | `OPEN (LOW)` | Safe via HTTP routes (`_actor_allowed_project_set` returns `set()`); harden direct internal callers by treating `None` as empty set for non-admins. |
| **`P2 L-04` / `P1-SEC-10` / `P3 I-04`** (pilot plaintext HTTP/WS) | LOW | `OPEN (LOW)` | Closed PoC VLAN `192.168.80.0/24` only; enable Nginx TLS 1.2/1.3 + Internal CA before broad production GA. |
| **`P2 L-05`** (`hard_delete=true` open to `workflow:design`) | LOW | `OPEN (LOW)` | Restrict `hard_delete=true` on `DELETE /workflows/{id}` to `admin` and reject `409` if referenced by historical runs. |
| **`P3 L-01`** (`esc(availability)` in `workflow_studio.js`) | LOW | `OPEN (LOW)` | Server emits only `"online"\|"paused"\|"offline"`; wrap with allowlist + `esc()` for defense-in-depth. |
| **`P3 L-02` / `L-04` / `L-05`** (Blob dedup, frontend `role_preset` parity, `PB_CORS_ALLOW_ORIGINS` pin, `onboarding_hub.js` clipboard) | LOW | `OPEN (LOW)` | Non-blocking defense-in-depth backlog items; backend enforces RBAC strictly. |

---

## 5. OWASP Top 10 (2021) & OWASP LLM Top 10 (2025) Checklist

| Category | Risk | Status | Audit Evidence |
|---|---|---|---|
| **A01:2021 — Broken Access Control** | Critical | **PASS** | RBAC precedes feature flag on Vault; `admin/pm` approver & client-mgr gates; MCP trigger/view/auditor/trainee/client/cross-project verified; `P1-SEC-01` & `M-02` fixed. |
| **A02:2021 — Cryptographic Failures** | Critical | **PASS** | `pbenc:v1:` Fernet/HMAC-SHA256 authenticated encryption verified fail-closed on prefix; HMAC-SHA256 `>= 32B` task leases; SHA-256 hashed tokens; 0 hardcoded secrets (`P4-SEC-01`, TLS enablement for GA). |
| **A03:2021 — Injection (SQL / Cmd / Code / XSS)** | Critical | **PASS** | 100% `?` parameterized dual-dialect SQL; `shell=False` argv lists with metachar/flag/wrapper blocks; zero `eval`/`exec`; strict `esc()`/`textContent` across `workflow_approvals.js` & Phase 3 UI. |
| **A04:2021 — Insecure Design** | High | **PASS** | Fail-closed vault default, mandatory CodeVista local confirmation (non-overridable by payload), two-person separation of duties, mandatory reject comment, zero MCP approval-gate bypass. |
| **A05:2021 — Security Misconfiguration** | Medium | **PASS** | Zero-CDN CSP (`script-src 'self'`), `nosniff`, `DENY`, `Referrer-Policy`, `Cache-Control: private, no-store` on Vault & artifacts, `ConfigDict(extra="forbid")`, Nginx spoofable header strips. |
| **A06:2021 — Vulnerable/Outdated Components** | Medium | **PASS** | Zero external CDN dependencies; offline vendored assets only; no new runtime external dependencies added in Phase 4. |
| **A07:2021 — Auth & Session Failures** | High | **PASS** | Fail-closed `401` across all workflow routes; `HttpOnly`/`SameSite=Lax` cookie; 5s WS auth timeout; single-use enrollment tokens; non-SSE query-token carry-over tracked as LOW. |
| **A08:2021 — Software & Data Integrity** | High | **PASS** | Immutable `workflow_versions`, atomic CAS approvals/leases, verified `pbenc:v1:` ciphertext envelope before DB write & decrypt, zero remote CDN JS execution. |
| **A09:2021 — Logging & Monitoring** | Medium | **PASS** | Append-only `workflow_audit_logs` records Vault writes/deletes/accesses & self-approval denials with zero plaintext/ciphertext; `M-01` fixed in `dlp.py`; Nginx `ges_no_query`. |
| **A10:2021 — SSRF** | Critical | **PASS** | Dual server+client anti-SSRF parity, `M-03` (`$recursiveRef`/cyclic `$ref`) fixed, zero external requests in Chrome E2E (`P4-SEC-02` covers remote MCP path quoting). |
| **LLM01 / LLM02 / LLM06 / LLM08 (AI/MCP)** | High | **PASS** | M8 v2 strips echo/delimiters/external image beacons + masks secrets + forces `visibility="internal"`; MCP enforces least-privilege tool allowlists & zero approval bypass (`P4-SEC-05`). |

---

## 6. Findings Register (Phase 4)

### CRITICAL (0) / HIGH (0) / MEDIUM (0)
None identified.

### LOW (6 — Non-Blocking Defense-in-Depth)

| ID | Location | Finding | Recommended Remediation |
|---|---|---|---|
| **`P4-SEC-01`** | [security_guards.py:607-612](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/security_guards.py#L607-L612), [session_vault.py:223](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/session_vault.py#L223), [routes/workflows.py:1185-1247](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L1185-L1247) | **Session Vault key hygiene & error cache headers**: (a) `_get_master_secret_bytes()` falls back to `PB_AUTH_TOKEN` and then an ephemeral per-process CSPRNG key (`_EPHEMERAL_SECRET_KEY`) when `PB_SECRET_KEY` is unset (empirically confirmed — ciphertext stays encrypted, not plaintext, but becomes undecryptable across restarts if an operator enables the vault without `PB_SECRET_KEY`). (b) `_NO_STORE_HEADERS` is set on success `JSONResponse`s, not on `4xx`/`5xx` error responses from `/session-secrets*`. | Require explicit `PB_SECRET_KEY` (`>= 32` bytes) inside `session_vault.py` before encrypting/decrypting when `PB_WF_ENABLE_SESSION_VAULT=true` (fail closed `503`), and set `Cache-Control: private, no-store` via middleware for all `/workflows/session-secrets*` responses regardless of status code. |
| **`P4-SEC-02`** | [mcp.py:6969-6971, 7064](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py#L6969-L6971) | **Remote-mode MCP path interpolation**: In `is_pb_remote_mode()`, `clean_wf_id` (`f"/workflows/{clean_wf_id}/runs"`) and `clean_run_id` (`f"/workflows/runs/{clean_run_id}"`) are interpolated without `urllib.parse.quote(..., safe="")` or strict ID regex validation. (Unused in dedicated/local GES mode where `is_pb_remote_mode()` is `False`; remote server still enforces Bearer auth & RBAC.) | Validate `workflow_id`/`run_id` against `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$` and URL-encode path segments with `urllib.parse.quote(..., safe="")`. |
| **`P4-SEC-03`** | [workflow_approvals.js:82-89](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js#L82-L89) | **Client-side DLP pattern parity gap**: `DLP_PATTERNS` masks Bearer tokens, `sk-`/`ghp_`/etc., and `key=value` pairs, but omits `pb_cli_`, `pb_enr_`, `pb_tok_`, and `pblease.v1.*`. Server-side `gateway/dlp.py` already masks all workflow tokens before persistence/REST responses. | Add `pb_(?:tok|pat|sess|gw|cli|enr|pbrt|pbac|pbdc)_[A-Za-z0-9_-]{12,}` and `pblease\.v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+` to `DLP_PATTERNS` for belt-and-suspenders parity. |
| **`P4-SEC-04`** | [codevista_adapter.py:460-468, 520, 707](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/codevista_adapter.py#L520) | **CodeVista adapter hardening**: (a) `workspace_root=None` defaults to `Path.cwd().resolve()` if a caller omits it. (b) `proc.communicate()` buffers full stdout/stderr in RAM before `_decode_bounded()` slices to `256 KiB`. (c) `resolve_workspace_rel_path()` does not explicitly block `.git`/`.ssh`/`.aws`/`.secrets` subdirectories under `workspace_root`. | Require explicit `workspace_root` (when `mock_mode=False`), read stdout/stderr incrementally up to `MAX_OUTPUT_BYTES + 1`, and optionally block credential dotdirs (`.ssh`, `.aws`, `.gnupg`, `.secrets`, `.git`) in `resolve_workspace_rel_path()`. |
| **`P4-SEC-05`** | [security_guards.py:765-860](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/security_guards.py#L765-L860), [mistake_consolidator.py:1007-1010](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/mistake_consolidator.py#L1007-L1010) | **Echo/delimiter tag coverage gap**: `_sanitize_workflow_mistake_field()` strips `<pb_learned_rules>`, `<pb_pitfalls>`, `<hindsight_memory>`, `<|im_start|>`, Markdown/HTML external images, and DLP tokens, but leaves `<pb_wf_untrusted_*>` wrapper tags (`builtin_nodes.py` strips them separately) and generic `<pb_memory_echo>` tags intact. | Extend `_PB_DELIMITER_RE` / `_ECHO_TOKEN_RE` in `security_guards.py` to strip `<pb_wf_untrusted_[a-zA-Z0-9_-]*>` and `<pb_memory_echo>` tags as well. |
| **`P4-SEC-06`** | [ges-live-graph-and-workflows.md:193](file:///home/andrew/Documents/local-device/Project-Brain/docs/runbooks/ges-live-graph-and-workflows.md#L193) | **Runbook documentation drift (CodeVista local confirm)**: L193 describes CodeVista local confirmation as OAuth 2.0 PKCE / RFC 8628 Device Flow (`PB_OAUTH_*`), whereas the implemented Phase 4 adapter (`pb_runner/codevista_adapter.py`) uses a fail-closed workstation `confirm_callback` gate (`local_dev_confirmation_denied`). | Update §5.2 of the runbook to accurately document `CodeVistaAdapter` `confirm_callback` local developer confirmation and clarify how `PB_OAUTH_*` applies separately to server OAuth device flows. |

### Informational Notes (6)

1. **`P4-INFO-01` — `workflow_approvals.js` dialog cleanup**: `closeDialog()` (`L478-481`) closes `<dialog>` without clearing `dlg.innerHTML = ''` (low risk since no one-time secrets are rendered there; clearing keeps DOM tidy).
2. **`P4-INFO-02` — `workflow_approvals.js` `canApproveRole` UI check**: `L241-257` is UI visibility only (mirrors `admin`/`pm` + `workflow:approve_high_risk`); backend `_require_wf_approver()` strictly enforces `403` regardless of UI state.
3. **`P4-INFO-03` — `PUT /workflows/session-secrets/{secret_key}` metadata `has_value`**: Returns only metadata + `has_value: true` (no plaintext, no ciphertext, no hash/length oracle).
4. **`P4-INFO-04` — `mcp.py:6999-7004` remote mode actor propagation**: Remote mode sends `trigger_type="mcp"` using the configured server Bearer key; ensure remote deployments avoid sharing an overly privileged key across users.
5. **`P4-INFO-05` — Pre-existing DLP scanner false positives**: `api.py:538` (`self.inject_token`), `api.py:1002` (`proj_ctx_token`), and runbook `L201`/`L215` (placeholder & prose) manually verified benign.
6. **`P4-INFO-06` — Production GA TLS Reminder**: Consistent with Phases 1–3, pilot `http://192.168.80.70:8090` runs on closed LAN CIDR `192.168.80.0/24`; enable the documented Nginx TLS 1.2/1.3 block with internal CA cert prior to broad ODC production rollout.

---

## 7. Independent Verification Executed

- **Static & Secret Scans**: `git diff -U0` added lines (`0` hits); `git ls-files` sensitive file scan (`0` real secrets; only `.env*.example` templates); DLP `mask_text()` + high-confidence secret regex scan across all 12 primary Phase 4 files + `.env.ges.example` + `nginx-ges.conf` (`0` real secrets); `workflow_approvals.js` sink scan (`9` `innerHTML` hits all escaped/`textContent`, `0` `eval`/`new Function`/`EventSource`/`navigator.clipboard.writeText`/external URLs).
- **Read-Only Dynamic Checks (`.venv/bin/python`)**:
  - CodeVista descriptors validated against Draft 2020-12 `validate_capability_descriptor(..., allow_server_prefix=False)`; `codevista.ide_task` verified `high` + `requires_approval=True` + `idempotent=False`.
  - `CodeVistaAdapter`: `confirm_callback=None` + `require_local_confirm=False` -> `local_dev_confirmation_denied`; `confirm_callback=False` -> `local_dev_confirmation_denied`; `open_and_query` default -> `local_dev_confirmation_denied`; `12/12` malicious paths, `9/9` malicious prompts, and `6/6` wrapper/unsafe binaries -> `CodeVistaSecurityError`.
  - `session_vault.list_session_secrets()` with `PB_WF_ENABLE_SESSION_VAULT` unset -> `400 feature_not_enabled`; `decrypt_session_secret_ram_only` confirmed unreferenced outside `session_vault.py`.
  - `mistake_consolidator._sanitize_workflow_mistake_field()` verified echo/delimiter/image stripping + `projectbrain-token`, `provider-sk-key`, `workflow-lease-token` redaction.
  - `default_roles_seed.json` verified across all 10 roles for exact capability & MCP tool parity (`admin`/`pm`/`tech_lead`/`ba`/`qc`/`developer`/`dev_fe`/`dev_be`/`trainee`/`auditor`).
  - `_is_write_tool('projectbrain_trigger_workflow') == True`, `_is_write_tool('projectbrain_get_workflow_run') == False`.
  - Prior Medium fixes re-verified live: `P1-SEC-01` (all 8 dotdirs blocked), `P1-SEC-02` (CSP + live E2E `0` external reqs), `M-01` (`dlp.py` workflow tokens), `M-02` (global `true` + node `false` -> `True`), `M-03` (cyclic `$ref` -> `WorkflowSchemaError`, `$recursiveRef` -> `remote_ref_forbidden`).

---

## 8. Final Enterprise Sign-Off Signature

- **Audit Bundle SHA-256**: `21d1319ef75efd4b3a5cb04b55c1cad7fd0f144f64e53032d2a5ffca840d59f0`
  *(SHA-256 over the `sha256sum` output of the 12 primary audited files in Section 1)*
- **Regression Evidence**: `586/586` PASS (`phase4_test_report.json`)
- **Findings Summary**: `0 Critical` | `0 High` | `0 Medium` | `6 Phase 4 Low` | `6 Informational`
- **Final Enterprise Verdict**: **`APPROVED`**
- **Release Approved**: **`YES`** *(Enable TLS + Internal CA per `P4-INFO-06` and schedule Low hardening backlog `P4-SEC-01`..`06` & prior Low carry-overs for post-launch maintenance.)*
- **Auditor**: `P4-11` (`security-auditor` — AGY Carbon, `gemini-4-carbon`, effort `high`)
