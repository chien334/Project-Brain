# 5-Axis Code Review & Re-Audit: `ges-project-workspace-isolation-and-unified-doc-build` (`W-14` -> `W-14-REAUDIT`)

- **Feature ID:** `ges-project-workspace-isolation-and-unified-doc-build`
- **Branch:** `develop-ges`
- **Reviewer:** Rule 1 Security Auditor & 5-Axis Code Reviewer (`W-14-REAUDIT`, read-only audit)
- **Initial Review Date:** 2026-12-22 (`CHANGES_REQUESTED` — 3 High, 4 Medium, 1 grouped Low)
- **Re-Audit Date:** 2026-12-22 (**`APPROVED`** — 0 Critical, 0 High, 0 Open Medium blockers)
- **Reference Artifacts:**
  - Spec: [ges-project-workspace-isolation-and-unified-doc-build.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-project-workspace-isolation-and-unified-doc-build.spec.md)
  - Plan: [ges-project-workspace-isolation-and-unified-doc-build.plan.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-project-workspace-isolation-and-unified-doc-build.plan.md)
  - Test Report: [workspace_isolation_doc_build_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/workspace_isolation_doc_build_test_report.json) (`245/245` PASS, 16 suites, isolated SQLite; live GES PG Migration 020 pending restart)
  - Paired Security Audit: [workspace_isolation_doc_build_security_audit.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/security/workspace_isolation_doc_build_security_audit.md)
- **Diff Scope:** 25 modified tracked files (`+10,017 / -607` across `src/` & `tests/`) + 15 untracked docs/code/SQL/test files (40 total).
- **Final Verdict:** **`APPROVED`** *(0 Critical | 0 High | 0 Open Medium blockers | 1 Accepted Tradeoff | Low/Info Backlog)*

---

## Executive Summary

Following the targeted hardening pass (`W-14-HARDEN-A`, `W-14-HARDEN-B`, `W-14-TEST`), **all 3 High-severity authorization/leakage blockers (`SEC-01`, `SEC-02`, `SEC-03`) and all actionable Medium findings (`SEC-04`, `SEC-06`, `SEC-07`) have been verified resolved directly in source code** and covered by passing adversarial regression tests (`245/245` PASS, 0 failures/errors/skipped):

1. **`SEC-01` (HIGH -> RESOLVED):** `projectbrain_database_topology` (`ai/mcp.py:5460-5565`) always calls `_check_mcp_auth_context`, derives `caller_is_admin = (role == "admin")`, blocks omitted `project_id` for scoped accounts, filters `None`/`doc_reader`/restricted `kb_reader` projects, and scrubs DB descriptors. `routes/master_topology.py:384-388,415-419,536-540` redacts descriptors to backend type when `is_admin is False`.
2. **`SEC-02` (HIGH -> RESOLVED):** `server/api.py:167,1600-1663` adds `/master` to `_PROJECT_SCOPED_PREFIXES`, extracts query/header/path/body `project_id`/`user_id`, excludes `/master/hub/discover` from `_READ_ONLY_POST_ROUTES` bypass, and blocks `None`/`kb_reader`/`doc_reader` mutating HTTP calls (`403`). Every flagged endpoint in `project_sources.py`, `graphify.py`, `codegraph.py`, `master_topology.py`, and `sources.py` now enforces capability/read access, eliminates relation IDOR (`_resolve_relation_guard_project`), jails non-admin hub ops (`_authorize_and_resolve_hub_root`), and filters/redacts `GET /codegraph/projects`.
3. **`SEC-03` (HIGH -> RESOLVED):** `_McpAsgiMiddleware` (`server/api.py:181-187,851-943`) checks **every** string value across `_MCP_PROJECT_ARG_KEYS` (`project_id`, `user_id`, `base_project_id`, `target_project_id`, `source_project_id`), rejects non-string project args (`403`), enforces `kb_reader`/`doc_reader` allowlists even when `allowed_projects="*"` (`:924`), and locks `projectbrain_toggle_plugin` to admin (`_ADMIN_MCP_TOOLS`). Independent AST verification confirmed **66/66** `@mcp_server.tool()` handlers in `ai/mcp.py` are guarded (60 direct + 6 transitive, **0 unguarded**, **0 missing `tool_name=`**).

---

## Re-Audit Findings Summary

| ID | Original | Current Status | Key Files Verified | Regression Test |
| --- | --- | --- | --- | --- |
| **`SEC-01`** | HIGH | **RESOLVED** | `ai/mcp.py:5460-5565`, `routes/master_topology.py:384-388,415-419,536-540` | `test_sec01_mcp_database_topology_redaction_and_no_enumeration` |
| **`SEC-02`** | HIGH | **RESOLVED** | `server/api.py:167,1600-1663`, `project_sources.py`, `graphify.py:517,1437`, `codegraph.py:214-356,372,451,1041,1159`, `master_topology.py:467,561,635`, `sources.py:4813` | `test_sec02_cross_project_collaborator_mutating_rest_and_idor_blocked` |
| **`SEC-03`** | HIGH | **RESOLVED** | `server/api.py:120-122,181-187,851-943`, `ai/mcp.py` (66/66 AST guarded; admin-only `toggle_plugin` & `register_*`; jailed `discover_workspace_sources` & `bootstrap_project_hub`) | `test_sec03_mcp_dual_arg_smuggling_and_toggle_plugin_admin_only` |
| **`SEC-04`** | MEDIUM | **RESOLVED** | `routes/sources.py:252-304` called on all 5 routes (`:687,:1093,:1360,:3060,:3784`) | `test_sec04_sources_upload_initial_status_active_requires_doc_approve` |
| **`SEC-05`** | MEDIUM | **ACCEPTED TRADEOFF (Low/Info)** | `routes/sources.py:877-885` (`workspace_bound` gate preserves legacy unbound `test_dms_routes.py` compat) | `test_dms_routes.py` (10/10 PASS) |
| **`SEC-06`** | MEDIUM | **RESOLVED** | `gateway/project_memberships.py:85-87,576-592` (`_NON_CODE_PRESETS` ceiling for default `allowed_tools="*"`) | `test_sec06_default_ba_wildcard_tools_kb_reader_denied_codegraph` |
| **`SEC-07`** | MEDIUM | **RESOLVED** *(residual Low note)* | `doc_build_runner.py:354-355,2409-2430,2458-2462,2517-2529`, `routes/sources.py:2391` *(legacy `doc_versioning.py:5357` noted)* | `test_sec07_mask_str_fails_closed_on_mask_text_exception_and_sec08_env_clamps` |
| **`SEC-08`** | LOW | **PARTIALLY RESOLVED** *(non-blocking backlog)* | Resolved: `selected_items` cap (`:1325-1329`), MB clamps (`:300,:303`), `@`/`:` rejection (`project_memberships.py:139-140`), `app.js:8254` static icon | `test_sec02`, `test_sec07_..._sec08_env_clamps` |

---

## 5-Axis Scorecard (Post-Hardening)

| Axis | Focus Area | Initial (`W-14`) | Re-Audit (`W-14-REAUDIT`) | Notes |
| --- | --- | --- | --- | --- |
| **Axis 1** | Per-Project Workspace Jailing & Filesystem Safety (`INV-JAIL-01..05`, `INV-UPL-04`) | CONDITIONAL PASS | **PASS** | `SEC-01`, `/master/hub/*` jail bypass, `GET /codegraph/projects` `project_path`, and SSE replay `scope_prefix` stripping all verified fixed. |
| **Axis 2** | Multi-Project Scoped Memberships & Zero Escalation (`INV-MEM-01..05`) | FAIL — CHANGES_REQUESTED | **PASS** | `SEC-01`, `SEC-02`, `SEC-03` (66/66 MCP tools guarded), `SEC-04`, and `SEC-06` all resolved and verified with adversarial tests. |
| **Axis 3** | Unified Document Build, SSE Security & Fixed Folder Upload (`INV-BLD-01..04`, `INV-UPL-01..03`) | CONDITIONAL PASS | **PASS** | Fail-closed `_mask_str`, `status IN ('active', 'draft')` in `sources.py` & `doc_build_runner.py`, `selected_items` cap, and MB upper clamps verified; `SEC-05` documented as accepted legacy-compat tradeoff. |
| **Axis 4** | Dual-Dialect SQLite 3 / PostgreSQL 16 Parity & Air-Gap Frontend Hygiene | PASS | **PASS** | 100% ANSI/dual-dialect parity; 0 CDN URLs, 0 inline HTML `on*=`, 0 `@keyframes`, 0 added `fa-spin`/`fa-pulse` (`app.js:8254` fixed). |
| **Axis 5** | Strict ODC Confidentiality & Secret Hygiene | PASS | **PASS** | 0 real client/pilot names, 0 real secrets/passwords/tokens, 0 private LAN IPs across all 40 modified/untracked files. |

---

## Test Suite & Verification Evidence

- **Command/Report:** [workspace_isolation_doc_build_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/workspace_isolation_doc_build_test_report.json) (`W-14-TEST`)
- **Result:** **`245 / 245` PASS** across `16` suites (`0` failed, `0` errors, `0` skipped, `190.5s`)
- **Adversarial Security Regression Verification:** Directly read and verified genuine assertions (no skipped/mocked auth bypasses) in:
  - `test_sec01_mcp_database_topology_redaction_and_no_enumeration` (`tests/test_ges_project_memberships.py:608`)
  - `test_sec02_cross_project_collaborator_mutating_rest_and_idor_blocked` (`tests/test_ges_project_memberships.py:772`)
  - `test_sec03_mcp_dual_arg_smuggling_and_toggle_plugin_admin_only` (`tests/test_ges_project_memberships.py:971`)
  - `test_sec06_default_ba_wildcard_tools_kb_reader_denied_codegraph` (`tests/test_ges_project_memberships.py:1064`)
  - `test_sec04_sources_upload_initial_status_active_requires_doc_approve` (`tests/test_ges_unified_doc_build.py:735`)
  - `test_sec07_mask_str_fails_closed_on_mask_text_exception_and_sec08_env_clamps` (`tests/test_ges_unified_doc_build.py:831`)

---

## Non-Blocking Low / Informational Follow-Ups

See full list in [workspace_isolation_doc_build_security_audit.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/security/workspace_isolation_doc_build_security_audit.md):
- `sources.py:1495-1496` ZIP `payload_lookup` basename fallback on duplicate nested names.
- `doc_build.py:872-879,946-953` minor 403-vs-404 job-ID existence oracle (64-bit random IDs).
- `pm_team.py:2827-2871,2924-2957` non-PM `lead` peer-`lead` downgrade/revoke check.
- `project_sources.py:1001` `GET /sources/shared-bindings` `_enforce_source_read_access` check.
- `server/api.py:120-122` middleware parity for `projectbrain_register_mcp` / `projectbrain_register_external_mcp`.
- `doc_build.py:964` explicit `is_admin=is_admin_account(viewer)` arg to `stream_job_events()` (currently fails closed with `False`).
- `project_sources.py:604,666` unconditional `_require_capability` call style parity.
- `doc_versioning.py:1738,5357` direct non-REST `initial_status` validation and legacy `status='active'` query.
- Pre-existing `doc_hub.js:3607,3621` `.onclick =` assignments and pre-existing `fa-spin` usages outside this diff.

---

## Live Environment Note

Per `workspace_isolation_doc_build_test_report.json`:
- Live `projectbrain-ges.service` (port `8090`) and prod (`8080`) remain healthy (`200 OK`, prod untouched).
- Migration 020 tables (`project_memberships`, `project_doc_build_targets`, `doc_build_jobs`) and new columns on `master_projects` / `master_project_sources` are **pending the user's authorized `sudo systemctl restart projectbrain-ges.service`**.

---

## Verdict

**`APPROVED`**

Code quality, workspace isolation, cross-project RBAC, MCP guard completeness (`66/66`), DLP fail-closed behavior, dual-dialect SQL parity, air-gap UI hygiene, and ODC confidentiality all meet release standards. Cleared for user-authorized `sudo systemctl restart projectbrain-ges.service` to apply Migration 020 on live GES PostgreSQL 16.
