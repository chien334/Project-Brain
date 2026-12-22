# Master To-Do Board: `ges-project-workspace-isolation-and-unified-doc-build`

- **Spec:** [`docs/specs/ges-project-workspace-isolation-and-unified-doc-build.spec.md`](../specs/ges-project-workspace-isolation-and-unified-doc-build.spec.md)
- **Plan:** [`docs/plans/ges-project-workspace-isolation-and-unified-doc-build.plan.md`](./ges-project-workspace-isolation-and-unified-doc-build.plan.md)
- **Branch:** `develop-ges`
- **Confidentiality:** Generic identifiers only (`parent-program`, `child-alpha`, `child-beta`, `child-gamma`, `web-fe`, `api-be`). Zero real pilot/client names.

## Wave 0 — Planning
- [x] **W-00** — Inspect codebase, lock spec, disjoint Wave DAG plan & To-Do board (`spec-engineer` / `task-planner`)

## Wave 1 — Schema, Core Engines & Standalone Modules (Parallel, Disjoint)
- [x] **W-01** — `core/db.py`, `core/tenant_manager.py`, `migrations/020_workspace_isolation_and_doc_build.sql` — Dual-dialect DDL for `master_projects` (+7 cols), `master_project_sources` (+6 cols), `project_memberships`, `project_doc_build_targets`, `doc_build_jobs` + `_MASTER_ONLY_TABLES` + helpers (`gemini-4-neon`)
- [x] **W-02** — `graphify_engine/workspace_guard.py` — `ProjectWorkspaceNotBoundError` (`503` before `403`), `get_project_scoped_roots`, `resolve_project_safe_dir`, jailed browse/preview/collect, `sanitize_upload_filename`, `atomic_write_safe_file` (`O_NOFOLLOW`) (`gemini-4-neon`)
- [x] **W-03** — `gateway/project_memberships.py` *(new)* — Dual-dialect `project_memberships` CRUD (`lead` | `member` | `kb_reader` | `doc_reader`), `resolve_effective_capabilities_for_project`, `resolve_effective_mcp_tools_for_project` (intersected with own `allowed_tools` + `_NON_CODE_PRESETS` ceiling), `allowed_projects` sync (`gemini-4-helium`)
- [x] **W-04** — `graphify_engine/doc_taxonomy.py` — `is_valid_fixed_folder_path`, `validate_fixed_folder_path`, `sync_folder_and_role` (`lan/qwen4-coding`)
- [x] **W-05** — `server/static/modules/doc_build_panel.js` + `.css` *(new)* — Reusable 5-phase Live SSE Doc Build Panel, dry-run 11-folder preview, saved targets table (`lan/qwen4-coding`)

## Wave 2 — Auth/IAM & Async Build Engines (Parallel, Disjoint)
- [x] **W-06** — `server/routes/auth.py`, `ai/mcp.py` — Mirror `project_memberships` schema, emit `project_memberships` map in `/auth/me` & `/auth/login`, enforce project-scoped `_require_capability` + `is_admin_account` + defense-in-depth MCP guards (`66/66` tools guarded, `SEC-01`/`SEC-03` hardened) (`gemini-4-neon`, depends: `W-01`, `W-03`)
- [x] **W-07** — `graphify_engine/doc_folders.py`, `graphify_engine/build_runner.py` — Project-jailed physical scaffolding + `scaffold_project_workspace`; `build_runner` `is_admin` jail + save `master_project_sources` build bindings + non-admin prefix redaction (`gemini-4-helium`, depends: `W-01`, `W-02`, `W-04`)
- [x] **W-08** — `graphify_engine/doc_build_runner.py` *(new)* — Async 5-phase Live SSE Doc Build/Sync Runner (`scanning → classifying → parsing → indexing → done`), dry-run 11-folder preview, fail-closed DLP masking (`SEC-07`), replay buffer prefix redaction, env clamps (`SEC-08`), crash recovery (`gemini-4-helium`, depends: `W-01`, `W-02`, `W-04`)

## Wave 3 — Backend REST/SSE Routes & Startup Wiring (Parallel, Disjoint)
- [x] **W-09** — `routes/master_topology.py`, `routes/project_sources.py`, `routes/pm_team.py` — `PATCH /master/projects/{pid}`, `GET .../workspace-binding`, `POST .../scaffold-workspace`, saved build bindings on `/master/sources`, `/pm/team/projects/{pid}/memberships` CRUD + foreign-project masking + `SEC-01`/`SEC-02` hardening (`gemini-4-helium`, depends: `W-01`–`W-03`, `W-06`, `W-07`)
- [x] **W-10** — `routes/graphify.py`, `routes/codegraph.py`, `routes/sources.py`, `routes/doc_build.py` *(new)*, `server/api.py` — Project-jailed workspace routes (`source` & `docs` + legacy `/folder-scan`/`/ingest-folder`), strict fixed folder upload & atomic disk sync (`INV-UPL-01..04`; `SEC-05` unbound compat documented), `_enforce_initial_status_governance` (`SEC-04`), `/sources/doc-build/*` REST/SSE router & startup recovery, read-only Graph gating (`kb_reader` allowed, `doc_reader` `403`), `/master` + `membership_role` REST enforcement (`SEC-02`), & `/mcp-http` multi-arg `membership_role` tool enforcement (`SEC-03`) (`gemini-4-neon`, depends: `W-01`, `W-02`, `W-04`, `W-06`–`W-08`)

## Wave 4 — Frontend UI Integration (Parallel, Disjoint)
- [x] **W-11** — `app.js`, `index.html`, `modules/persona_nav.js`, `modules/pm_team_workbench.js` — Admin workspace binding & 1-click scaffold UI on `/app/workspace/projects`, dynamic `project_memberships` sidebar/switcher for `lead`/`member`/`kb_reader`/`doc_reader`, membership CRUD panel in `/app/pm/team` defaulting cross-project share to `kb_reader` (`gemini-4-neon`, depends: `W-06`, `W-09`)
- [x] **W-12** — `modules/graph_builder.js`, `modules/doc_server_picker.js`, `modules/doc_hub.js` — 1-click Rebuild from saved `master_project_sources` bindings, 1-click **"Sync nhanh Tài liệu"** on `/app/docs`, dry-run 11-folder preview + Live SSE wiring, Fixed Taxonomy Folder Selector upload dropdown + `disk_synced` toast (`lan/qwen4-coding`, depends: `W-05`, `W-09`, `W-10`)

## Wave 5 — Testing & Regression
- [x] **W-13** — `tests/test_ges_workspace_isolation.py`, `tests/test_ges_project_memberships.py`, `tests/test_ges_unified_doc_build.py` *(new)* + update non-admin fixtures in `test_ges_ui_graph_builder.py` & `test_doc_taxonomy_and_folders.py` + full regression & adversarial security suite (`245/245` PASS, `docs/reports/workspace_isolation_doc_build_test_report.json`) (`gemini-4-helium`, depends: `W-11`, `W-12`)

## Wave 6 — Review, Hardening & Rule 1 Security Audit Gate
- [x] **W-14** — 5-Axis Code Review + Rule 1 Carbon Security Audit + Hardening Pass (`W-14-HARDEN-A`/`B`, `W-14-TEST`) + Re-Audit (`W-14-REAUDIT`) — **`APPROVED`** (0 Critical, 0 High, 0 Open Medium blockers) — `docs/reviews/workspace_isolation_doc_build_review.md`, `docs/security/workspace_isolation_doc_build_security_audit.md` (depends: `W-13`)

## Live Deployment
- [x] **DEPLOY-GES** — Restarted systemd user unit `systemctl --user restart projectbrain-ges.service` and verified Migration 020 (`project_memberships`, `project_doc_build_targets`, `doc_build_jobs`, and all 7+7 new columns on `master_projects` & `master_project_sources`) on live GES PostgreSQL 16 (`:8090` `200 OK`; legacy `:8080` untouched `200 OK`).
