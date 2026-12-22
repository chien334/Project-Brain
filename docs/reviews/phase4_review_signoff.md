# Gate 4 Code Review Sign-Off — Phase 4 (`ges-live-graph-and-workflows`)

- **Task ID**: `P4-10` (`code-reviewer`, AGY Neon)
- **Scope**: Enterprise ODC Governance, Approvals Inbox (`workflow_approvals.js` + `workflow_studio.js` mount), Encrypted Session Vault (`session_vault.py`), CodeVista Adapter (`codevista_capability.py` + `pb_runner/codevista_adapter.py`), MCP Workflow Tools & Role Catalog (`role_catalog.py`, `default_roles_seed.json`, `mcp.py`), M8 v2 Failure Loop (`mistake_consolidator.py`, `dag_engine.py`), Workflow Routes & Artifact Purge (`routes/workflows.py`, `api.py`), and Operator Runbook (`docs/runbooks/ges-live-graph-and-workflows.md`)
- **Review Date**: `2026-12-21`
- **Spec Baseline**: [ges-live-graph-and-workflows.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-live-graph-and-workflows.spec.md) (§3.4, §4.4, `INV-WF-05..12`)
- **Plan Baseline**: [ges-live-graph-and-workflows.plan.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-live-graph-and-workflows.plan.md) (`P4-01`..`P4-12`)
- **Test Evidence**: [phase4_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/phase4_test_report.json) (`15/15` Phase 4 enterprise suite PASS in `20.06s`, **`586/586`** full-program regression PASS in `400.46s`, live `:8090` Chrome E2E on `http://192.168.80.70:8090/app/workflows?view=approvals`: `157` requests / `0` external non-LAN / `0` CSP violations / `0` console errors / `0` uncaught exceptions / `0` horizontal overflow at `1440x900`, Approvals Inbox modal flow + `qa_p4_pm` approve -> `done`, Session Vault fail-closed `400 feature_not_enabled` / `403`, MCP RBAC live `POST /mcp-http` verified for `qc` & `developer`, clean DB/account teardown, legacy `:8080` untouched)
- **Reviewer Static & Syntax Verification**:
  - `node --check src/projectbrain/server/static/modules/workflow_approvals.js src/projectbrain/server/static/modules/workflow_studio.js` -> `SYNTAX_ALL_OK`
  - `.venv/bin/python -m py_compile` on all 10 Python files in scope (`session_vault.py`, `codevista_capability.py`, `dag_engine.py`, `codevista_adapter.py`, `role_catalog.py`, `mcp.py`, `mistake_consolidator.py`, `workflows.py`, `api.py`, `test_wf_phase4_enterprise.py`) -> `SYNTAX_ALL_OK`
  - CodeVista capability descriptor validation via `.venv/bin/python` (`validate_capability_descriptor(..., allow_server_prefix=False)`) -> `codevista.ide_task VALID: True`, `codevista.open_and_query VALID: True`
  - CSS parity check (`workflow_approvals.js` `wf-*` classes vs all `src/projectbrain/server/static/**/*.{css,html}`) -> **28 missing classes** (see `P1-3`)
  - Cross-check runbook references (`pb_runner/README-windows.md`, `deploy/ges/.env.ges.example`, `PB_OAUTH_*`, `/learning/pitfalls-page`, `/workflows/session-secrets`) -> see `P2-1`
- **Reviewed Size** (`28,312` total lines across 14 files in scope):
  - New: `workflow_approvals.js` (`790` LOC), `session_vault.py` (`454` LOC), `codevista_capability.py` (`204` LOC), `pb_runner/codevista_adapter.py` (`1,231` LOC), `docs/runbooks/ges-live-graph-and-workflows.md` (`269` LOC), `tests/test_wf_phase4_enterprise.py` (`1,838` LOC)
  - Modified / Integrated: `workflow_studio.js` (`3,882` LOC), `dag_engine.py` (`3,152` LOC), `role_catalog.py` (`2,736` LOC), `default_roles_seed.json` (`345` LOC), `mcp.py` (`7,104` LOC), `mistake_consolidator.py` (`2,852` LOC), `routes/workflows.py` (`1,822` LOC), `api.py` (`1,633` LOC)
- **Git HEAD**: `19dd94b275bc21adc1f0c95057594c1d0f46a8ae`

---

## Executive Verdict: `CHANGES_REQUESTED` *(0 P0 Blockers · 3 Surgical P1 Fixes · 7 P2 Follow-Ups)*

Phase 4 delivers strong enterprise governance engineering: `session_vault.py` fails closed behind `PB_WF_ENABLE_SESSION_VAULT` with strict `pbenc:v1:` ciphertext verification, RAM-only decrypt helper isolation, metadata-only REST projections, and `Cache-Control: private, no-store`; `codevista_adapter.py` enforces mandatory fail-closed local developer confirmation (`confirm_callback`), `shell=False` argv execution, and strict relative path/symlink containment; `role_catalog.py` & `default_roles_seed.json` upgrade only untouched `system_seed` rows idempotently while keeping `trainee`, `auditor` (`__none__`), and `client` excluded; `api.py` runs `workflow_artifact_purge_loop()` cleanly inside lifespan shutdown cancellation; and `tests/test_wf_phase4_enterprise.py` + `phase4_test_report.json` (`15/15` + `586/586` + live `:8090` E2E) pass green with zero CSP/air-gap violations and legacy `:8080` untouched. There are **zero `P0` critical/data-loss blockers**.

However, **three concrete, surgical `P1` defects** were caught during line-by-line review (none covered by the Phase 4 test suite):

1. **`P1-1`** ([mistake_consolidator.py:106,898,960-965](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/mistake_consolidator.py#L106), [mcp.py:6307](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py#L6307), [learning.py:130-132,151-153](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/learning.py#L130-L132)): **M8 v2 provenance spoofing** — adding `"workflow_failure"` to the shared `ALLOWED_REPORT_KINDS` tuple allows any local/embedded MCP caller of `projectbrain_report_mistake` to submit `report_kind="workflow_failure"` and forge `signal_source="workflow_engine"` + `claim_type="verified_fact"`, bypassing the REST `Literal[...]` allowlist and the `mcp_agent` evidence sanitization check.
2. **`P1-2`** ([mcp.py:6970,7064,3971-3993](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py#L6970)): **Unescaped path interpolation in remote-mode MCP workflow tools** — `projectbrain_trigger_workflow` and `projectbrain_get_workflow_run` interpolate unvalidated `workflow_id` / `run_id` straight into `POST /workflows/{clean_wf_id}/runs` and `GET /workflows/runs/{clean_run_id}` inside `_pb_remote_v3_request()`, enabling path traversal on `server_url` using the MCP server's bearer `api_key` when `is_pb_remote_mode()` is enabled.
3. **`P1-3`** ([workflow_approvals.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js), [workflow_studio.css](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.css)): **28 `wf-*` CSS classes referenced by `workflow_approvals.js` are completely absent from `workflow_studio.css` (and all other static stylesheets)** — leaving active filter tabs (`.wf-tab--active`), high-risk badge variant (`.wf-risk-badge--high`), status badges (`.wf-badge--warning/success/danger/neutral`), two-person warning & danger alerts (`.wf-alert--warning/danger`), rejection error text (`.wf-error-text`), and card layout rules unstyled.

All three fixes are small and surgical (`< 100` LOC combined). Note also **`P2-1`** flags two factual inaccuracies in `docs/runbooks/ges-live-graph-and-workflows.md` (CodeVista local confirm description and missing `?project_id=` query parameter in the Kill Switch Vault SOP) for **`P4-12`** to correct.

---

## Summary Table

| Severity | Count | Status | Blocking Sign-Off? |
|---|---:|---|---|
| **P0 (Critical)** | 0 | Clean | — |
| **P1 (Required)** | 3 | Surgical fixes required (`P1-1`..`P1-3`) | Yes (before final `APPROVED`) |
| **P2 (Follow-Up / Nit)** | 7 | Non-blocking polish, concurrency edge case, `P4-12` runbook fixes | No |

---

## 5-Axis Evaluation

| Axis | Assessment | Evidence & Notes |
|---|---|---|
| **1. Correctness** | Good (watch `P1-3`, `P2-1`, `P2-3`) | Approvals Inbox REST contracts (`GET /workflows/approvals`, `POST /workflows/approvals/{approval_id}/decide` with enriched `workflow_name` & `pending_count`), atomic two-person gate (`store.py:1622-1678`, `dag_engine.py:2710-2726`), Session Vault `pbenc:v1:` upsert/list/delete/RAM-decrypt isolation, CodeVista descriptors (both validate cleanly via Draft 2020-12 validator), MCP tool RBAC (`projectbrain_trigger_workflow` / `projectbrain_get_workflow_run`), idempotent `role_catalog.py` upgrades, and M8 v2 `>= 3` failure trigger (excluding `cancelled`/`killed`/`step_cancelled`) all match spec. Real gaps: 28 missing CSS classes impair visual status/alert clarity (`P1-3`), Runbook line 193 & 245–246 inaccuracies (`P2-1`), and modulo `% 3` race on concurrent failures (`P2-3`). |
| **2. Readability & Simplicity** | Good (watch file sizes) | Clean docstrings, explicit validation helpers (`_validate_secret_key`, `_validate_workspace_rel_path`, `_sanitize_workflow_mistake_field`), clear module responsibilities. `pb_runner/codevista_adapter.py` (`1,231` LOC) exceeds the ~1,000-line inspection threshold (alongside pre-existing large modules `mcp.py`, `workflow_studio.js`, `dag_engine.py`, `mistake_consolidator.py`, `role_catalog.py`, `workflows.py`, `api.py`), and includes a 137-line duplicated fallback copy of capability schemas (`P2-4`). |
| **3. Architecture** | Good (`P1-1`, `P2-4`, `P2-7`) | Dual-dialect SQLite/PostgreSQL conventions strictly respected (`atomic_txn()`, `?` placeholders, `ON CONFLICT ... DO UPDATE ... EXCLUDED.*`, `CASE WHEN ... THEN 1 ELSE 0 END`). `workflow_studio.js` lazy mount hook resolves Phase 3's `P2-2` 404 cleanly. `decrypt_session_secret_ram_only` is properly never imported in `routes/workflows.py`. Drift: `ALLOWED_REPORT_KINDS` couples internal `"workflow_failure"` into the public MCP allowlist (`P1-1`), and `codevista_adapter.py` duplicates schema dicts from `codevista_capability.py` (`P2-4`). |
| **4. Security & Air-Gap (`INV-WF-05..12`)** | Strong — fix `P1-1` & `P1-2` | Excellent defense-in-depth overall: zero external CDNs, strict `script-src 'self'`, strict `esc()` / `textContent` across `workflow_approvals.js`, `pbenc:v1:` fail-closed envelope & `from None` exception redaction in `session_vault.py`, `_NO_STORE_HEADERS` on session-secret routes, `_require_wf_client_mgr` / `_require_wf_approver` / project scope enforced server-side, mandatory fail-closed `confirm_callback` (`decision is not True` -> denied) + `shell=False` + symlink escape checks in `codevista_adapter.py`, double `mask_text` + echo/injection/external-image stripping in `ingest_workflow_mistake_report()`, and `auditor`/`trainee`/`client` denied in MCP & `role_catalog.py`. Two real security bugs remain: M8 v2 provenance spoofing via `projectbrain_report_mistake` (`P1-1`) and unescaped remote-mode MCP URL path interpolation (`P1-2`). |
| **5. Performance & Verification** | Strong (`P2-2`, `P2-6`) | `_enrich_approval_rows()` batches run/workflow name lookups in chunks of 200 (no N+1). `test_wf_phase4_enterprise.py` covers 15 targeted scenarios (`15/15` PASS), regression hits `586/586` PASS, and live `:8090` Chrome E2E passes cleanly with `157` reqs / `0` external / `0` CSP errors. Minor inefficiencies: `workflow_approvals.js` fires redundant `GET /workflows/approvals` calls on mount (`2x`) and decide (`3x`) plus lacks a request-generation token (`P2-2`); `workflow_artifact_purge_loop` waits 6h before first run (`P2-6`). |

---

## Detailed Findings

### P1 — Required Fixes (Before Final `APPROVED` Sign-Off)

#### `P1-1` — M8 v2 Provenance Spoofing via `projectbrain_report_mistake(report_kind="workflow_failure")`
- **Locations**:
  - [mistake_consolidator.py:106,898,960-965](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/mistake_consolidator.py#L106) (`ALLOWED_REPORT_KINDS`, `ingest_mistake_report`)
  - [mcp.py:6307-6311](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py#L6307) (`projectbrain_report_mistake`)
  - [learning.py:130-132,151-153](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/learning.py#L130-L132) (`MistakeReportItem`, `MistakeReportIngestRequest`)
- **Axis**: Security / Anti-Poisoning & Local-vs-Remote Contract Drift
- **Issue**: Phase 4 appended `"workflow_failure"` to the shared `ALLOWED_REPORT_KINDS` tuple. While the REST endpoint (`routes/learning.py:130-132,151-153`) strictly restricts `report_kind` to `Literal["pb_test", "pb_review", "pb_security", "mcp_agent", "contradiction"]`, the MCP tool `projectbrain_report_mistake` validates dynamically against `ALLOWED_REPORT_KINDS`. In local/embedded MCP mode, **any** caller with `projectbrain_report_mistake` (`pm`, `tech_lead`, `qc`, `developer`, `dev_fe`, `dev_be`) can pass `report_kind="workflow_failure"` and non-empty `method_and_evidence`. Inside `ingest_mistake_report()`:
  1. Line `898` promotes `claim_type` to `"verified_fact"` checking only raw `evidence.strip()` (bypassing the sanitized-evidence check applied only to `item_kind == "mcp_agent"` at lines `903-908`).
  2. Lines `960-965` rewrite `signal_source` to `"workflow_engine"`, forging a trusted engine observation in M8 v2 Living Pitfalls.
  3. Remote mode rejects the exact same payload with HTTP `422` (local/remote behavioral drift).
- **Remedy**: Define `PUBLIC_REPORT_KINDS` (excluding `"workflow_failure"`) for `projectbrain_report_mistake` and/or reject `item_kind == "workflow_failure"` in `ingest_mistake_report()` when `source_surface != "workflow_engine"` (since `ingest_workflow_mistake_report()` already calls `observer.record_mistake_signal(...)` directly and never goes through `ingest_mistake_report()`). Add a regression test asserting `projectbrain_report_mistake(report_kind="workflow_failure", ...)` is rejected.

#### `P1-2` — Unescaped Path Interpolation in Remote-Mode MCP Workflow Tools (`workflow_id` / `run_id`)
- **Locations**:
  - [mcp.py:6927-6932,6970](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py#L6970) (`projectbrain_trigger_workflow`)
  - [mcp.py:7050-7054,7064](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py#L7064) (`projectbrain_get_workflow_run`)
  - [mcp.py:3971-3993](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py#L3971-L3993) (`_pb_remote_v3_request`)
- **Axis**: Security (Path Traversal in `is_pb_remote_mode()`)
- **Issue**: `clean_wf_id` and `clean_run_id` are only `.strip()`ped before interpolation into `POST /workflows/{clean_wf_id}/runs` and `GET /workflows/runs/{clean_run_id}`. `_pb_remote_v3_request()` passes `f"{server_url}{path}"` verbatim to `httpx.AsyncClient.request(...)` with the MCP process's bearer `api_key`. Crafted `../`, `?`, `#`, or `/` characters (e.g., `workflow_id="../clients/cli_1/revoke#"` or `run_id="../approvals?project_id=other#"`) traverse to unintended endpoints on `server_url` under the remote client's credential.
- **Remedy**: Validate both IDs against a strict safe-identifier pattern (e.g. `^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z`, disallowing `..`) and encode with `urllib.parse.quote(..., safe="")` before passing to `_pb_remote_v3_request()`. Add a unit test covering traversal attempts (`../`, `?`, `#`, `%2f`) in remote mode.

#### `P1-3` — 28 Missing CSS Classes Leave Approvals Inbox Variants, Alerts & Active Filter Tabs Unstyled
- **Locations**:
  - [workflow_approvals.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js) (46 `wf-*` classes referenced)
  - [workflow_studio.css](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.css) (28 missing; **0** matches across all files in `src/projectbrain/server/static/**/*.{css,html}`)
- **Axis**: Correctness / Governance UX Parity
- **Issue**: Although base classes (`wf-btn`, `wf-modal`, `wf-template-card`, `wf-risk-badge`) prevent layout breakage in the live `1440x900` screenshot (`phase4_test_report.json` also observed default button chrome on `.wf-tab` and `.wf-link`), **28** classes used by `workflow_approvals.js` have zero CSS rules anywhere:
  - **Layout / Card**: `wf-approvals-root`, `wf-approvals-list`, `wf-approval-tabs`, `wf-approval-card`, `wf-approval-card--done`, `wf-approval-card-header`, `wf-approval-title`, `wf-approval-meta`, `wf-approval-summary`, `wf-approval-decided`, `wf-approval-actions`
  - **Semantic / Interactive**: `wf-tabs`, `wf-tab`, `wf-tab--active`, `wf-link`, `wf-muted`, `wf-chip`, `wf-chip--warning`, `wf-chip--danger`, `wf-badge--warning`, `wf-badge--success`, `wf-badge--danger`, `wf-badge--neutral`, `wf-risk-badge--high`, `wf-alert`, `wf-alert--warning`, `wf-alert--danger`, `wf-error-text`
  - Practical impact in a high-risk approval gate: operators cannot visually distinguish the active filter tab (`.wf-tab--active`), pending vs approved vs rejected vs expired badges (`.wf-badge--*`), urgent/expired countdown chips (`.wf-chip--warning/danger`), the two-person self-approval warning (`.wf-alert--warning`), or reject-comment validation errors (`.wf-error-text`).
- **Remedy**: Add a concise, token-aligned Phase 4 Approvals Inbox CSS section to `workflow_studio.css` (~80–120 LOC using existing `--wf-*` / theme CSS variables, zero `!important`, zero external URLs) covering all 28 classes, and add a static CSS parity assertion in `tests/test_wf_phase4_enterprise.py`.

---

### P2 — Non-Blocking Follow-Ups & Action Items

1. **`P2-1` — Operator Runbook Accuracy Corrections (`P4-12` Action Item)** ([ges-live-graph-and-workflows.md:193,245-246](file:///home/andrew/Documents/local-device/Project-Brain/docs/runbooks/ges-live-graph-and-workflows.md#L193)):
   - Line `193` conflates CodeVista local confirmation with Project-Brain's OAuth 2.0 PKCE / RFC 8628 Device Flow (`PB_OAUTH_*`, TTL 600s, poll 5s). Update it to describe `pb_runner/codevista_adapter.py`'s actual fail-closed `confirm_callback` workstation confirmation gate (`local_dev_confirmation_denied`). Also note `PB_WF_ENABLE_SESSION_VAULT=true` directly alongside the `feature_not_enabled` mention.
   - Lines `245-246` omit the mandatory `?project_id=<pid>` query parameter on `GET /workflows/session-secrets` and `DELETE /workflows/session-secrets/{secret_key}` (`routes/workflows.py:1188,1231`); copy-pasting those commands during an incident returns HTTP `422`.
   - Line `265` should also mention per-node `require_two_person: true` alongside `PB_WF_REQUIRE_TWO_PERSON_APPROVAL=true`.
   - *(Verified accurate: `pb_runner/README-windows.md`, `deploy/ges/.env.ges.example`, `PB_WF_*` env names, and `GET /learning/pitfalls-page` all exist and match.)*
2. **`P2-2` — `workflow_approvals.js` Stale Tab Race, Redundant Fetches & Double Event Dispatch**:
   - [workflow_approvals.js:604-637](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js#L604-L637): Add a monotonic request-generation token to `renderList()` so switching tabs quickly never lets an older response overwrite newer tab cards / `lastRowsById`.
   - [workflow_approvals.js:313-327,765](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js#L313-L327): Guard `refreshPendingBadge()` with `if (disposed || !rootEl) return;` and skip calling it on initial mount when `renderList()` already reported `serverPendingCount` for `'pending'`.
   - [workflow_approvals.js:581-585](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js#L581-L585): Single Approve/Reject triggers **3** `GET /workflows/approvals` requests (`onDecided -> loadApprovals()`, `renderList()`, `refreshPendingBadge()`). Pass updated `pending_count` from the `POST .../decide` response directly to `reportPendingCount` and drop the duplicate fetches.
   - [workflow_approvals.js:303-310](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js#L303-L310) + [workflow_studio.js:2850-2852](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L2850-L2852): `reportPendingCount()` calls `onCountChange` AND dispatches `pb:wf-approvals-count`, while `workflow_studio.js` dispatches `pb:wf-approvals-count` again inside `onCountChange`. Dispatch in one owner only.
3. **`P2-3` — `_maybe_report_recurring_step_failure` Concurrent Modulo Skip** ([dag_engine.py:486-491](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L486-L491)): Checking `failure_count_24h % _RECURRING_FAILURE_THRESHOLD != 0` can silently miss firing at `3` if two failing step updates commit concurrently (`2 -> 4`). Track a per-`(workflow_id, node_id, error_code)` watermark or recent audit marker instead of exact modulo.
4. **`P2-4` — `codevista_adapter.py` Schema Fallback Drift, Over-Broad Prompt Filter & `cwd` Default**:
   - [codevista_adapter.py:43-181](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/codevista_adapter.py#L43-L181): 137-line standalone fallback duplicates `codevista_capability.py` (omits `description` fields in `input_schema.properties`). Add a unit test asserting structural equality between the primary and fallback dicts (and consider splitting schema constants out to keep `codevista_adapter.py` below 1,000 LOC).
   - [codevista_adapter.py:195,340-344](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/codevista_adapter.py#L195): `_SHELL_META_RE` (`[;&|`$<>\x00]`) blocks legitimate coding prompts/queries containing `&&`, `>`, `<`, or `$var` even though execution strictly uses `create_subprocess_exec(..., shell=False)`. Narrowing prompt/query checks to `\x00` + CR + leading-flag injection preserves security while avoiding false positives (keep `_PATH_FORBIDDEN_RE` strict for paths/binaries).
   - [codevista_adapter.py:519-521](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/codevista_adapter.py#L519-L521): `workspace_root=None` defaults to `Path.cwd().resolve()`; require explicit `workspace_root` in production `register_codevista_executors()` wiring so it fails closed like server-side `workspace_guard.py`.
5. **`P2-5` — `workflow_approvals.js` Minor Edge Cases**:
   - Line `744` defaults missing `props.projectId` to `'default'` instead of failing closed with an empty state.
   - Lines `249-256` (`canApproveRole`) trust `account.role_preset` whenever `role !== 'reader'` (slightly looser than `workflow_studio.js:352`, which requires `isCollab && (hasCap('workflow:approve_high_risk') || caps.length === 0 && ...)`). UI-only because server `_require_wf_approver` enforces authoritatively; align helpers to avoid showing dead Approve buttons to restricted collaborators.
   - Line `708` emits fallback `pb:wf-open-run` which currently has no listener outside `hookCtx.onOpenRun`.
6. **`P2-6` — `workflow_artifact_purge_loop` Initial Delay & Dangling `artifacts_json` Refs** ([api.py:1051-1065](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L1051-L1065)): First purge runs `21600s` (6h) after startup rather than shortly after boot; disk files are removed cleanly while `workflow_step_runs.artifacts_json` retains old IDs (downloads safely return `404`). Document this behavior in the runbook or add a short startup jitter if immediate post-restart cleanup is desired.
7. **`P2-7` — Cache-Buster Propagation on Nested Import** ([workflow_approvals.js:25](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_approvals.js#L25)): `import { PBWorkbench } from './workbench_bridge.js'` omits the `?v=3.5.0` cache-buster query propagated by `workflow_studio.js:166`. *(Also confirm Phase 3 `P2-2` 404 on `./workflow_approvals.js` is now cleanly resolved.)*

---

## Notable Strengths Verified
- **`session_vault.py`** ([session_vault.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/session_vault.py)): Textbook fail-closed secret vault — strict env flag gating (`PB_WF_ENABLE_SESSION_VAULT`), `pbenc:v1:` envelope verification on both encrypt & decrypt, `from None` exception redaction, metadata-only `SELECT` projections, `Cache-Control: private, no-store` on all REST endpoints, `decrypt_session_secret_ram_only` kept strictly internal, full audit trail (`vault.secret_written`, `vault.secret_deleted`, `vault.secret_accessed`), and dual-dialect SQLite/PostgreSQL upsert (`ON CONFLICT ... EXCLUDED.*`).
- **`role_catalog.py` & `default_roles_seed.json`**: Safe, idempotent upgrade path targeting only untouched `system_seed` rows (`is_system = 1 AND (updated_by IS NULL OR updated_by = 'system_seed')`), preserving Admin edits, `*` wildcards, `trainee` exclusions, `auditor` `__none__`, and `client` isolation.
- **`codevista_adapter.py` Confirmation & Containment**: `execute_ide_task` cannot disable local developer confirmation via payload (`mandatory=True` hardcoded), fails closed on `None`/non-`True`/exception, executes strictly via `create_subprocess_exec(..., shell=False)`, rejects wrapper scripts (`.bat`/`.cmd`/`.sh`/`.ps1`), validates symlinks segment-by-segment, and honors `abort_event` within `< 500ms`.
- **`mistake_consolidator.py` `ingest_workflow_mistake_report`**: Double `mask_text()` + `strip_memory_echo_blocks()` + `strip_prompt_injection_delimiters()` + `strip_external_markdown_images()` applied to *every* field (not just `error_summary`), plus graceful error handling so learning never interrupts DAG runs.
- **No-N+1 Approval Enrichment & Clean Lifespan Shutdown**: `_enrich_approval_rows()` chunks IN-queries by 200; `api.py:1142,1152-1153` cleanly cancels and awaits `artifact_purge_task`.

---

## Review Checklist
- [x] Context, spec (§3.4, §4.4), plan (`P4-01`..`P4-12`), and test report (`phase4_test_report.json`) reviewed
- [x] Syntax verified (`node --check` & `.venv/bin/python -m py_compile` -> `SYNTAX_ALL_OK`)
- [x] CodeVista Draft 2020-12 descriptor validation verified (`VALID: True`)
- [x] CSS parity checked (28 missing classes flagged as `P1-3`)
- [x] Cross-layer security boundaries checked (`P1-1` M8 v2 provenance spoofing, `P1-2` remote MCP path traversal)
- [x] Dual-dialect SQLite/PG compliance verified (`atomic_txn()`, `?`, `ON CONFLICT ... EXCLUDED.*`)
- [x] Resolve `P1-1`, `P1-2`, `P1-3` and re-run targeted tests (`pytest` + CSS parity check) before flipping verdict to `APPROVED`
- [x] Apply `P2-1` runbook corrections during `P4-12`

---

## Sign-Off Signature
- **Reviewer**: `code-reviewer` (`P4-10`, AGY `gemini-4-neon`)
- **Verdict**: `CHANGES_REQUESTED` *(0 P0 · 3 Surgical P1 · 7 P2)*
- **Sign-Off Hash**: `19dd94b275bc21adc1f0c95057594c1d0f46a8ae`
- **Ready for Security Audit (`P4-11`)**: `YES` *(parallel `P4-11` Carbon audit may proceed; fold `P1-1` & `P1-2` into the final pre-merge remediation pass alongside any `P4-11` findings)*

---

## Post-Hardening Sign-Off (P4-HARDEN)

- **Hardening Task**: `P4-HARDEN` (`builder`)
- **Date**: `2026-12-21`
- **Resolved Findings**:
  1. **`P1-1` + `P4-SEC-05`** ([mistake_consolidator.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/mistake_consolidator.py)):
     - Removed `"workflow_failure"` from public `ALLOWED_REPORT_KINDS` and moved it to module-private `_INTERNAL_REPORT_KINDS`, preventing external MCP callers (`projectbrain_report_mistake`) and public `ingest_mistake_report()` from forging `signal_source="workflow_engine"` + `claim_type="verified_fact"`.
     - Removed dead `"workflow_failure"` promotion/rewrite branches inside `ingest_mistake_report()` while preserving direct internal `ingest_workflow_mistake_report()` provenance.
     - Added `_WF_UNTRUSTED_OR_ECHO_TAG_RE` inside `_sanitize_workflow_mistake_field()` to strip `<pb_wf_untrusted_*>` and `<pb_memory_echo*>` delimiter tags alongside existing DLP and anti-poisoning sanitizers.
  2. **`P1-2` + `P4-SEC-02`** ([mcp.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/ai/mcp.py)):
     - Added `_WF_MCP_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{3,64}\Z")` and enforced validation on raw `workflow_id` / `run_id` (before `.strip()`, rejecting trailing newlines, spaces, path traversal, query strings, fragments, and encoded slashes) in both `projectbrain_trigger_workflow` and `projectbrain_get_workflow_run` prior to any RBAC/remote HTTP/DB execution (`{"error": "invalid_workflow_id"}` / `{"error": "invalid_run_id"}`).
     - Wrapped interpolated remote path segments with `urllib.parse.quote(..., safe="")` before calling `_pb_remote_v3_request(...)`.
  3. **`P1-3`** ([workflow_studio.css](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.css)):
     - Added §8 Swiss-minimalist Light & Dark mode CSS rules (`[data-theme="dark"]` / `.dark-mode`, responsive `@media (max-width: 1280px)` & `720px`) covering all **28 missing `wf-*` classes** referenced by `workflow_approvals.js` (`wf-approvals-root`, `wf-tabs`, `wf-tab`, `wf-tab--active`, `wf-approval-*`, `wf-link`, `wf-muted`, `wf-chip*`, `wf-badge--*`, `wf-risk-badge--high`, `wf-alert*`, `wf-error-text`).
     - Verified `missing_classes == []`, balanced braces (`347/347`), zero external `http(s)://` URLs, zero `data:` scripts, and live `:8090` delivery (`200 OK`, `content-length: 65840`, `8` matches).
  4. **`P2-1` + `P4-SEC-06`** ([ges-live-graph-and-workflows.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/runbooks/ges-live-graph-and-workflows.md)):
     - Updated §5.2 to distinguish `pb_runner/codevista_adapter.py`'s fail-closed `confirm_callback` workstation gate (`local_dev_confirmation_denied`, `require_local_confirm=True` hardcoded) from end-user OAuth 2.0 PKCE / Device Flow (`PB_OAUTH_*`), and noted `PB_WF_ENABLE_SESSION_VAULT=true` explicitly.
     - Added mandatory `?project_id=<pid>` to §6.3 Session Vault `GET /workflows/session-secrets` and `DELETE /workflows/session-secrets/{secret_key}` commands and noted per-node `require_two_person: true` + `?project_id=<pid>` in §7.
  5. **Regression Tests** ([test_wf_phase4_enterprise.py](file:///home/andrew/Documents/local-device/Project-Brain/tests/test_wf_phase4_enterprise.py)):
     - Added `TestPhase4HardeningRegressions` covering `P1-1` + `P4-SEC-05`, `P1-2` + `P4-SEC-02`, and `P1-3`.
- **Verification Results**:
  - `.venv/bin/python -m py_compile` (`mistake_consolidator.py`, `mcp.py`, `test_wf_phase4_enterprise.py`) -> `OK`
  - `node --check src/projectbrain/server/static/modules/workflow_approvals.js` -> `OK`
  - `.venv/bin/pytest -q tests/test_wf_phase4_enterprise.py tests/test_wf_studio_airgap.py tests/test_ges_role_mcp_binding.py tests/test_m8_v2_hindsight_self_learning.py tests/test_m8_v2_stress_and_duplicates.py` -> **`107 passed in 55.85s` (0 failures)**
  - Pilot restart: `systemctl --user restart projectbrain-ges.service` -> `http://192.168.80.70:8090/health` `200 OK`, `http://192.168.80.70:8090/static/modules/workflow_studio.css` `200 OK` (updated CSS verified), legacy `http://127.0.0.1:8080/health` `200 OK` (untouched).
- **Final Post-Hardening Verdict**: **`APPROVED`** *(0 P0 · 0 P1 Open · `P4-SEC-05` & `P4-SEC-06` Resolved alongside `P1-1`, `P1-2`, `P1-3`, `P2-1`)*
