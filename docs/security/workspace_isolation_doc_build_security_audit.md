# Rule 1 Security Audit & Re-Audit: `ges-project-workspace-isolation-and-unified-doc-build` (`W-14` -> `W-14-REAUDIT`)

- **Feature ID:** `ges-project-workspace-isolation-and-unified-doc-build`
- **Branch:** `develop-ges`
- **Auditor:** Principal Application Security Auditor (`W-14-REAUDIT`, Read-Only Code Audit)
- **Initial Audit Date:** 2026-12-22 (`CHANGES_REQUESTED` — 3 High, 4 Medium, 1 grouped Low)
- **Re-Audit Date:** 2026-12-22 (**`APPROVED`** — 0 Critical, 0 High, 0 Open Medium blockers)
- **Audit Baseline:**
  - Spec: [ges-project-workspace-isolation-and-unified-doc-build.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-project-workspace-isolation-and-unified-doc-build.spec.md)
  - Plan: [ges-project-workspace-isolation-and-unified-doc-build.plan.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-project-workspace-isolation-and-unified-doc-build.plan.md)
  - Test Report: [workspace_isolation_doc_build_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/workspace_isolation_doc_build_test_report.json) (`245/245` PASS, 16 suites, 0 failed/errors/skipped)
  - Paired Review: [workspace_isolation_doc_build_review.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/reviews/workspace_isolation_doc_build_review.md)
- **Final Verdict:** **`APPROVED`** *(0 Critical | 0 High | 0 Open Medium Blockers | 1 Accepted Design Tradeoff | Low/Info Backlog)*

---

## Re-Audit Verification Table (`W-14` vs `W-14-REAUDIT`)

| ID | Original Severity | Re-Audit Status | OWASP / STRIDE | Exact Code Verification | Adversarial Regression Test |
| --- | --- | --- | --- | --- | --- |
| **`SEC-01`** | **HIGH** | **RESOLVED** | A01 / Information Disclosure | `ai/mcp.py:5460-5565` always calls `_check_mcp_auth_context`, derives `caller_is_admin = (role == "admin")` (never `None` when authenticated), blocks omitted `project_id` for scoped accounts, passes `is_admin` + `allowed_projects` to `collect_master_topology()`, filters out `None`/`doc_reader`/disallowed `kb_reader` projects and recomputes counts when `eff_topo_proj` is empty, scrubs `db_descriptor` and `master_database["descriptor"]`. `routes/master_topology.py:384-388,415-419,536-540` redacts descriptors to backend type when `is_admin is False`. | `tests/test_ges_project_memberships.py::test_sec01_mcp_database_topology_redaction_and_no_enumeration` (**PASS**) |
| **`SEC-02`** | **HIGH** | **RESOLVED** | A01 / Tampering & EoP | `server/api.py:167,1600-1663` adds `/master` to `_PROJECT_SCOPED_PREFIXES`, extracts query/header/path/body `project_id`/`user_id`, excludes `/master/hub/discover` from `_READ_ONLY_POST_ROUTES` mutation bypass (`:1643`), and blocks `None`/`kb_reader`/`doc_reader` mutating calls with `403`. All flagged endpoints guarded in `routes/project_sources.py` (`:542,:572,:722,:751,:797,:826,:850,:892,:928,:974,:1029,:1059,:1076`), `routes/graphify.py` (`:517,:1437`), `routes/codegraph.py` (`:214-356,:372,:451,:1041,:1159`), `routes/master_topology.py` (`:467,:561,:635`), and `routes/sources.py` (`:4813`). Cross-project relation IDOR eliminated via `_resolve_relation_guard_project`; non-admin hub ops jailed via `_authorize_and_resolve_hub_root`; `GET /codegraph/projects` filters permitted non-`doc_reader` projects and masks `project_path = None`. | `tests/test_ges_project_memberships.py::test_sec02_cross_project_collaborator_mutating_rest_and_idor_blocked` (**PASS**) |
| **`SEC-03`** | **HIGH** | **RESOLVED** | A01 / EoP & Spoofing | `server/api.py:181-187,851-943` extracts and verifies **every** string argument in `_MCP_PROJECT_ARG_KEYS` (`project_id`, `user_id`, `base_project_id`, `target_project_id`, `source_project_id`) plus `req_project_id`, rejects non-string project args (`403`), enforces `kb_reader`/`doc_reader` tool allowlists even when `allowed_projects="*"` (`elif effective_memberships:` at `:924`), and blocks `projectbrain_toggle_plugin` via `_ADMIN_MCP_TOOLS` (`:120-122`). Independent AST audit confirmed **66/66** `@mcp_server.tool()` handlers in `ai/mcp.py` are guarded (60 direct + 6 transitive via `_resolve_query_doc_scope`, `_run_doc_version_impact_tool`, `_check_mcp_workflow_trigger_rbac`, `_check_mcp_workflow_view_rbac`; **0 unguarded**, **0 missing `tool_name=`**). Admin checks verified on `projectbrain_toggle_plugin` (`:4854-4868`), `projectbrain_register_mcp_tool` (`:2081-2085`), and `projectbrain_register_external_mcp_tool` (`:2123-2127`); workspace jailing verified on `projectbrain_discover_workspace_sources` (`:6043-6074`) and `projectbrain_bootstrap_project_hub` (`:6127-6175`). | `tests/test_ges_project_memberships.py::test_sec03_mcp_dual_arg_smuggling_and_toggle_plugin_admin_only` (**PASS**) |
| **`SEC-04`** | **MEDIUM** | **RESOLVED** | A01 / Governance Bypass | `routes/sources.py:252-304` (`_enforce_initial_status_governance`) rejects values outside `("draft", "active")` with `400 invalid_initial_status` and enforces `doc:approve` on governed projects (`403 doc_approve_required`). Called across all 5 routes: `push-processed` (`:687`), `upload` (`:1093`), `upload-batch` (`:1360`), `workspace/import-docs` (`:3060`), `ingest-folder` (`:3784`). *(Low note: `doc_versioning.py:1738` retains `== "draft"` check if invoked directly bypassing REST.)* | `tests/test_ges_unified_doc_build.py::test_sec04_sources_upload_initial_status_active_requires_doc_approve` (**PASS**) |
| **`SEC-05`** | **MEDIUM** | **ACCEPTED TRADEOFF (Low/Info)** | A04 / Design Note | `routes/sources.py:877-885` intentionally gates `strict_fixed_doc_folders` on `binding is not None and bool(binding.get("workspace_bound")) and int(binding.get("strict_fixed_doc_folders", 1)) == 1` to preserve legacy unbound `master_projects` auto-registration test compatibility (`test_dms_routes.py`). Explicitly documented in code comment; no cross-project or disk escape risk. Revisit if unbound governed projects must enforce taxonomy pre-binding. | `tests/test_dms_routes.py` (**PASS** 10/10) |
| **`SEC-06`** | **MEDIUM** | **RESOLVED** | A01 / Least Privilege | `gateway/project_memberships.py:85-87,576-592` defines `_NON_CODE_PRESETS = frozenset({"ba", "qc", "client_portal", "auditor", "trainee"})` and caps `kb_reader` to `DOC_READER_ALLOWED_MCP_TOOLS` when `allowed_tools="*"` (`base_tools is None`) for non-code personas or restricted read accounts. | `tests/test_ges_project_memberships.py::test_sec06_default_ba_wildcard_tools_kb_reader_denied_codegraph` (**PASS**) |
| **`SEC-07`** | **MEDIUM** | **RESOLVED** *(residual Low note)* | A09 / Information Disclosure | `graphify_engine/doc_build_runner.py:354-355` fails closed (`"[DLP_REDACTION_ERROR]"`) when `mask_text` raises; SSE DB replay & terminal fallback (`:2409-2430,:2458-2462,:2517-2529`) strip `replay_scope_prefix` for non-admin callers (`routes/doc_build.py:964` omits `is_admin`, failing closed with default `False`); `routes/sources.py:2391` now queries `status IN ('active', 'draft')`. *(Residual Low note: legacy `doc_versioning.py:5357` and related helpers remain `status='active'`.)* | `tests/test_ges_unified_doc_build.py::test_sec07_mask_str_fails_closed_on_mask_text_exception_and_sec08_env_clamps` (**PASS**) |
| **`SEC-08`** | **LOW** | **PARTIALLY RESOLVED** *(non-blocking Low backlog)* | A04 / DoS & Hygiene | **Resolved:** `doc_build_runner.py:1325-1329` bounds `selected_items` by `cap`; `:300,:303` clamps `PB_MAX_UPLOAD_MB` (`0.1..500.0`) & `PB_MAX_IMPORT_TOTAL_MB` (`0.1..2048.0`); `project_memberships.py:139-140` rejects `@`/`:` in `_normalize_project_id_for_write`; `app.js:8254` replaced `fa-spin` with static `fa-folder-open`. **Remaining Low/Info backlog:** listed below. | `test_sec02`, `test_sec07_..._sec08_env_clamps` (**PASS**) |

---

## Independent AST Audit of `ai/mcp.py` (`SEC-03` Deep Verification)

Executed Python AST analysis over all `@mcp_server.tool()` definitions in `src/projectbrain/ai/mcp.py`:
- **Total `@mcp_server.tool()` handlers:** `66`
- **Directly calling `_check_mcp_auth_context` / `_check_mcp_write_rbac`:** `60`
- **Transitively guarded via shared helpers:** `6`
  - `projectbrain_query` (`:985`) & `projectbrain_hybrid_query` (`:3470`) -> `_resolve_query_doc_scope()` (`:867` -> `_check_mcp_auth_context`)
  - `projectbrain_doc_version_impact` (`:6524`) & `projectbrain_analyze_document_impact` (`:6551`) -> `_run_doc_version_impact_tool()` (`:6481` -> `_check_mcp_auth_context`)
  - `projectbrain_trigger_workflow` (`:7888`) -> `_check_mcp_workflow_trigger_rbac()` (`:7791` -> `_check_mcp_write_rbac` + persona/`workflow:run`)
  - `projectbrain_get_workflow_run` (`:8028`) -> `_check_mcp_workflow_view_rbac()` (`:7846` -> `_check_mcp_auth_context` + persona check)
- **Unguarded handlers:** **`0`**
- **Handlers missing explicit `tool_name=`:** **`0`**
- **Decorator `name=` parity check:** Confirmed `projectbrain_register_mcp_tool` uses decorator `name="projectbrain_register_mcp"` (`:2054`) matching `tool_name="projectbrain_register_mcp"` (`:2077`), and `projectbrain_register_external_mcp_tool` uses decorator `name="projectbrain_register_external_mcp"` (`:2098`) matching `tool_name="projectbrain_register_external_mcp"` (`:2119`).

---

## Residual Low / Informational Backlog (Non-Blocking)

1. **`sources.py:1495-1496`:** `upload_batch` ZIP `payload_lookup` falls back to basename, risking collision if nested directories contain identical filenames (e.g., `a/spec.md`, `b/spec.md`).
2. **`doc_build.py:872-879,946-953`:** Checking job existence prior to project membership creates a minor 403-vs-404 job-ID existence oracle (mitigated by 64-bit random hex IDs).
3. **`pm_team.py:2827-2871,2924-2957`:** A non-PM `lead` can downgrade/revoke another peer `lead` on the same project (cannot self-modify, modify admins, or modify PMs).
4. **`routes/project_sources.py:1001`:** `GET /sources/shared-bindings` lacks `_enforce_source_read_access` (could expose doc binding metadata to a `doc_reader` on an allowed project; no host paths or cross-project data).
5. **`server/api.py:120-122`:** Consider adding `"projectbrain_register_mcp"` and `"projectbrain_register_external_mcp"` to `_ADMIN_MCP_TOOLS` for middleware-layer parity with the admin checks in `ai/mcp.py:2081,2123`.
6. **`routes/doc_build.py:964`:** Calls `runner.stream_job_events(job_id, last_event_id=last_seq)` without passing `is_admin=is_admin_account(viewer)` (fails closed with default `is_admin=False`, stripping `replay_scope_prefix` for all callers).
7. **`routes/project_sources.py:604,666`:** `POST /master/sources` and `PATCH /master/sources/{id}` invoke `_require_capability` only when `account is not None and caller_is_admin is False`; safe when `PB_REQUIRE_REST_AUTH=1`, worth unconditionally calling `_require_capability` for consistency.
8. **`doc_versioning.py:1738,5357`:** Direct non-REST callers to `doc_versioning` treat unknown `initial_status` strings as non-draft, and legacy batch helper queries `status='active'` only (`sources.py:2391` and `doc_build_runner.py:1018` already use `status IN ('active', 'draft')`).
9. **Pre-existing UI hygiene:** `doc_hub.js:3607,3621` has 2 pre-existing JS `.onclick =` property assignments; `app.js` retains 54 pre-existing `fa-spin` occurrences (0 added in this feature's diff).

---

## ODC Confidentiality, Secret & Air-Gap Hygiene Re-Check

Scanned all **40** git-modified and untracked files on `develop-ges`:
- **Real pilot/client names & proprietary identifiers (external ODC client/pilot terms, real gateway keys):** **0 real hits** *(only 1 pre-existing synthetic DLP test fixture in `tests/test_ges_ui_graph_builder.py:1194`)*.
- **Real secrets / API keys / PEMs / passwords:** **0 real hits** *(only 2 synthetic DLP test fixtures: `pb_tok_SecretLeakTest987654321` in `tests/test_ges_ui_graph_builder.py:1195` and `pb_tok_DocBuildSecret987654321` in `tests/test_ges_unified_doc_build.py:502`)*.
- **Private RFC-1918 LAN IPs:** **0 hits**.
- **External CDN URLs (`.html`/`.js`/`.css`):** **0 hits**.
- **Inline HTML `on*=` attributes:** **0 hits**.
- **CSS `@keyframes`:** **0 hits**.
- **Added `fa-spin` / `fa-pulse` in static `git diff`:** **0 hits**.

---

## Verified Security Controls (Clean Pass)

- **Workspace Jail & TOCTOU Symlink Safety (`INV-JAIL-01..05`, `INV-UPL-04`):** `503` strictly before `403`; unbound non-admin fails closed across workspace, folder, hub, and build routes; `O_DIRECTORY | O_NOFOLLOW` chain walk; `O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW` (`0o640`); `fsync` + pre-replace `os.lstat` symlink block + `os.replace(..., src_dir_fd=..., dst_dir_fd=...)`.
- **Multi-Project Scoped Memberships & Zero Escalation (`INV-MEM-01..05`):** Cross-project `kb_reader`/`doc_reader` enforced identically at REST middleware, REST handlers, pure-ASGI `/mcp-http` middleware (all 5 project arg keys), and all 66/66 MCP tool handlers; default `ba`/`qc` wildcard toolsets capped against CodeGraph escalation.
- **SSE Auth, DLP & Replay Redaction (`INV-BLD-03`):** `?token=`/`?access_token=`/`?api_key=` rejected (`400 query_token_forbidden`); `fetch()` + `ReadableStream` + `Last-Event-ID`; fail-closed `_mask_str` (`[DLP_REDACTION_ERROR]`); `scope_prefix` stripped on DB replay and fallback; duplicate lock (`409`); crash recovery wired at startup.
- **Dual-Dialect SQLite 3 & PostgreSQL 16 Parity:** Migration 020, `core/db.py`, `core/tenant_manager.py`, `gateway/project_memberships.py`, and `doc_build_runner.py` verified ANSI/dual-dialect compatible.

---

## Live Environment & Deployment Note

Per `workspace_isolation_doc_build_test_report.json`:
- Live `projectbrain-ges.service` (port `8090`) and prod (`8080`) remain healthy (`200 OK`, prod untouched).
- Migration 020 tables (`project_memberships`, `project_doc_build_targets`, `doc_build_jobs`) and new columns on `master_projects` / `master_project_sources` are **NOT yet applied on live GES PostgreSQL 16** — pending the user's authorized `sudo systemctl restart projectbrain-ges.service`.

---

## Final Security Verdict

**`APPROVED`**

All 3 High blockers (**`SEC-01`**, **`SEC-02`**, **`SEC-03`**) and Medium security gaps (**`SEC-04`**, **`SEC-06`**, **`SEC-07`**) are verified resolved in code and backed by passing adversarial regression tests (`245/245` PASS, 0 failures). **`SEC-05`** is cleanly documented as an accepted backward-compatibility tradeoff, and **`SEC-08`** residual items are non-blocking Low/Info backlog. Feature is cleared to proceed to live GES restart (`sudo systemctl restart projectbrain-ges.service`) to apply Migration 020.
