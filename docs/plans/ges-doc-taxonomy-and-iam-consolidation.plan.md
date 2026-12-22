# Implementation Plan: GES 11-Group Document Taxonomy, Dual Folder Tree, Server Document Picker & IAM Consolidation

- **Feature ID:** `ges-doc-taxonomy-and-iam-consolidation`
- **Spec:** [`docs/specs/ges-doc-taxonomy-and-iam-consolidation.spec.md`](../specs/ges-doc-taxonomy-and-iam-consolidation.spec.md)
- **To-Do Board:** [`docs/plans/ges-doc-taxonomy-and-iam-consolidation.todo.md`](./ges-doc-taxonomy-and-iam-consolidation.todo.md)
- **Execution Mode:** `HYBRID_OPENCODE` (Channel C OpenCode Go CLI `lan/qwen4-coding` `$0.00` for bounded new/small slices + Channel B AGY Subagents for dual-dialect DB, monoliths, and security-critical slices)

---

## 1. Dependency DAG

```mermaid
flowchart TD
    D01["D-01: Spec & Plan (Done)"]
    D02["D-02: doc_taxonomy.py (OpenCode lan/qwen4-coding)"]
    D03["D-03: doc_server_picker.js + .css (OpenCode lan/qwen4-coding)"]
    D04["D-04: core/db.py + tenant_manager.py (AGY Helium)"]
    D05["D-05: Role Seed + Non-Escalation (AGY Neon - Security)"]
    D06["D-06: audit_console.js Policy Tab (OpenCode lan/qwen4-coding)"]
    D07["D-07: doc_folders.py (AGY Helium)"]
    D08["D-08: doc_versioning + doc_scope Filtering (AGY Helium)"]
    D09["D-09: routes/sources.py APIs & Hardening (AGY Neon - Security)"]
    D10["D-10: routes/pm_team.py (AGY Helium)"]
    D11["D-11: doc_hub.js + doc_scope_picker.js (AGY Helium)"]
    D12["D-12: pm_team_workbench + Nav Redirect (AGY Helium)"]
    D13["D-13: Tests + Full Regression (AGY Helium)"]

    D01 --> D02 & D03 & D04 & D05 & D06
    D02 & D04 --> D07
    D02 & D04 --> D08
    D02 & D05 & D07 & D08 --> D09
    D05 --> D10
    D02 & D03 & D08 & D09 --> D11
    D05 & D06 & D10 --> D12
    D09 & D10 & D11 & D12 --> D13
```

---

## 2. Disjoint File-Ownership Matrix

Every file is owned by **exactly one** task across the entire plan. Zero overlap exists between any parallel siblings.

### Wave 1 — Parallel Foundation & Standalone Modules
| Task ID | Channel / Model | Persona | Depends On | Owned Files (STRICT) | Summary |
| --- | --- | --- | --- | --- | --- |
| `D-02` | Channel C: `lan/qwen4-coding` (`$0.00`, no `#variant`) | `builder` | `D-01` | `src/projectbrain/graphify_engine/doc_taxonomy.py` (new) | 11-group / 36-type (+ `spec` alias) taxonomy catalog, strict folder normalization, group/role resolution, deterministic auto-classify heuristic, JSON payload exporter. |
| `D-03` | Channel C: `lan/qwen4-coding` (`$0.00`, no `#variant`) | `builder` | `D-01` | `src/projectbrain/server/static/modules/doc_server_picker.js` (new), `src/projectbrain/server/static/modules/doc_server_picker.css` (new) | 2-column Server Folder & Document Picker `<dialog>` + Scaffold 11 Folders modal. Dynamic `<link id="docServerPickerStyles">` injection inside JS (zero `index.html` touch). Calls `/sources/taxonomy`, `/sources/workspace/*`, `/sources/folders*`. Escapes all dynamic text via `PBWorkbench.escapeHTML`. |
| `D-04` | Channel B: `invoke_subagent(Model="inherit")` (`gemini-4-helium`) | `builder` | `D-01` | `src/projectbrain/core/db.py`, `src/projectbrain/core/tenant_manager.py` | Dual-dialect `project_doc_folders` table + `idx_proj_doc_folders_lookup` in `ensure_doc_versioning_tables()` and `_TENANT_COMMON_STATEMENTS` (SQLite + PostgreSQL 16 safe). No changes to `document_versions`. |
| `D-05` | Channel B: `invoke_subagent(Model="pro")` (`gemini-4-neon`, security-sensitive) | `builder` | `D-01` | `src/projectbrain/gateway/default_roles_seed.json`, `src/projectbrain/gateway/presets.py`, `src/projectbrain/gateway/role_catalog.py`, `src/projectbrain/server/routes/auth.py` | Add `docs:import_server` and `docs:manage_folders` to `PERMISSION_CATALOG`, seed JSON, `ODC_ROLE_PRESETS`, `_SEED_CAPABILITY_UPGRADES`, and `PERSONA_CAPABILITIES` (`admin`, `pm`, `tech_lead`, `ba`, `qc`). Tighten `set_user_custom_permissions()` with `actor_capabilities` PM non-escalation check (`INV-IAM-03`). Keep `/auth/accounts*` and `/auth/settings` intact. |
| `D-06` | Channel C: `lan/qwen4-coding` (`$0.00`, no `#variant`) | `builder` | `D-01` | `src/projectbrain/server/static/modules/audit_console.js` | Add Admin-only `policy` tab hosting relocated `Global Auth & Security Policy` form (`GET/PUT /auth/settings`), hidden for non-admin (`auditor`, `pm`), displaying ODC local-only lock badges when active. |

### Wave 2 — Backend Engines, Routes & Security Hardening
| Task ID | Channel / Model | Persona | Depends On | Owned Files (STRICT) | Summary |
| --- | --- | --- | --- | --- | --- |
| `D-07` | Channel B: `invoke_subagent(Model="inherit")` (`gemini-4-helium`) | `builder` | `D-02`, `D-04` | `src/projectbrain/graphify_engine/doc_folders.py` (new) | Virtual + physical folder registry service (`list_virtual_folders`, `create_virtual_folder`, `scaffold_standard_folders`, `delete_virtual_folder`, `ensure_virtual_folder_chain`). Reuses `workspace_guard.py` (unchanged) for segment-by-segment symlink-checked `mkdir(exist_ok=True)` and never overwrites files or deletes physical dirs. |
| `D-08` | Channel B: `invoke_subagent(Model="inherit")` (`gemini-4-helium`) | `builder` | `D-02`, `D-04` | `src/projectbrain/graphify_engine/doc_versioning.py`, `src/projectbrain/graphify_engine/doc_scope_engine.py`, `src/projectbrain/server/routes/doc_scope.py` | Derive `doc_group` on doc rows; add `doc_group` + subtree `folder_prefix` filtering to `list_documents()` and `discover_documents()`; extend `upload_batch_documents()` with per-file `{doc_role, folder_path}` overrides + `folder_mode` (`taxonomy`/`preserve`/`flat`) support; add `doc_group` to `POST /dms/discover`. |
| `D-09` | Channel B: `invoke_subagent(Model="pro")` (`gemini-4-neon`, security-critical) | `builder` | `D-02`, `D-05`, `D-07`, `D-08` | `src/projectbrain/server/routes/sources.py` | Mount `/sources/taxonomy`, `/sources/workspace/roots`, `/sources/workspace/browse`, `/sources/workspace/scan-docs`, `/sources/workspace/import-docs`, `GET/POST/DELETE /sources/folders`, `POST /sources/folders/scaffold`. Harden legacy `/sources/folder-scan` & `/sources/ingest-folder` with `docs:import_server` + fail-closed `workspace_guard.py` (`503`/`403`/`400`). Add `doc_group` and `folder_prefix` query params to `GET /sources/documents`. |
| `D-10` | Channel B: `invoke_subagent(Model="inherit")` (`gemini-4-helium`) | `builder` | `D-05` | `src/projectbrain/server/routes/pm_team.py` | Pass `actor_capabilities=set(actor.get("capabilities") or ())` into `role_catalog.set_user_custom_permissions()` on create/patch. Keep `presets` strictly at 10 roles (`test_ges_hierarchical_iam.py:1011`) and include `legacy_roles: [client]` for admins in `GET /pm/team/presets`. Enrich `_format_user_response()` with `effective_capabilities`, `added_capabilities`, `removed_capabilities`, `is_customized`. |

### Wave 3 — Frontend Integration & Navigation Consolidation
| Task ID | Channel / Model | Persona | Depends On | Owned Files (STRICT) | Summary |
| --- | --- | --- | --- | --- | --- |
| `D-11` | Channel B: `invoke_subagent(Model="inherit")` (`gemini-4-helium`) | `builder` | `D-02`, `D-03`, `D-08`, `D-09` | `src/projectbrain/server/static/modules/doc_hub.js`, `src/projectbrain/server/static/modules/doc_scope_picker.js` | Hydrate 11-group / 36-type (+ `spec`) taxonomy from `GET /sources/taxonomy` with static fallback. Add `doc_group` filter dropdown & grouped `<optgroup>` role selects. Fix subtree filter (`folder === prefix || folder.startsWith(prefix + '/')`). Merge virtual folders from `GET /sources/folders` into sidebar tree. Wire `doc_server_picker.js` (`Import from Server`, `Scaffold 11 Folders`, `+ Subfolder` gated by `docs:import_server`/`docs:manage_folders`). Upgrade `doc_scope_picker.js` with `doc_group`. |
| `D-12` | Channel B: `invoke_subagent(Model="inherit")` (`gemini-4-helium`) | `builder` | `D-05`, `D-06`, `D-10` | `src/projectbrain/server/static/modules/pm_team_workbench.js`, `src/projectbrain/server/static/modules/persona_nav.js`, `src/projectbrain/server/static/modules/help_guide.js`, `src/projectbrain/server/static/index.html`, `src/projectbrain/server/static/app.js` | Remove `Identity RBAC (cũ)` (`btnTabAuth`) from sidebar (`index.html`, `persona_nav.js`); update `help_guide.js` links to `/app/pm/team`. Add SPA redirect `/app/settings/iam`, `/app/iam`, `/app/auth` → `/app/pm/team` in `app.js` (keeping HTTP `200` SPA shell). Add Admin Role Preset CRUD UI (`/admin/gateway/roles*`) + legacy `client` option and Per-User Custom Capability Overrides toggles inside Create/Edit User drawers in `pm_team_workbench.js`. |

### Wave 4 — Test Suite & Full Regression Verification
| Task ID | Channel / Model | Persona | Depends On | Owned Files (STRICT) | Summary |
| --- | --- | --- | --- | --- | --- |
| `D-13` | Channel B: `invoke_subagent(Model="inherit")` (`gemini-4-helium`) | `test-engineer` | `D-09`, `D-10`, `D-11`, `D-12` | `tests/test_doc_taxonomy_and_folders.py` (new), `tests/test_iam_consolidation.py` (new), `tests/test_dms_routes.py` | Cover all `INV-DOC-01..08`, `INV-IAM-01..05`, taxonomy/auto-classify, dual scaffolding, workspace guard fail-closed security (`503`/`403`/`400`), SHA-256 sync & `folder_mode`, `doc_group` & subtree filters, PM non-escalation, legacy route redirect, relocated policy tab. Update `test_dms_routes.py` folder fixture to set `PB_PROJECT_WORKSPACE_ROOT=str(tmp_path)` + picker wiring assertions. Run full pytest suite (589 existing + new tests). |

> **Post-Wave-4 Gate (Recommended — Rule 1 Security Lock):** Invoke `/workflow-security` (`gemini-4-carbon`, `high`) to audit `D-05`, `D-07`, `D-09`, `D-10`, and `D-12` for path traversal, symlink races, privilege escalation, and XSS (`PBWorkbench.escapeHTML` compliance) before merging `develop-ges`.

---

## 3. Channel C Dispatch Notes (`lan/qwen4-coding`)
- Tasks `D-02`, `D-03`, and `D-06` are small, bounded, non-security slices ideal for `lan/qwen4-coding` (`$0.00`, omit `--reasoning-effort` / `#variant`).
- On transient LAN failure, orchestrator fails over once to `opencode-go/deepseek-v4.1-flash` / `opencode-go/gpt-5.6-luna`.
- Tasks `D-05` (IAM non-escalation) and `D-09` (filesystem workspace guard boundary) are intentionally locked to Channel B `invoke_subagent(Model="pro")` (`gemini-4-neon`).

---

## 4. Verification Commands per Slice
- **Python syntax:** `.venv/bin/python -m py_compile <modified_py_files>`
- **JavaScript syntax:** `node --check <modified_js_files>`
- **Targeted pytest:**
  - After `D-05` / `D-10`: `.venv/bin/python -m pytest tests/test_ges_role_catalog.py tests/test_ges_hierarchical_iam.py tests/test_ges_role_mcp_binding.py tests/test_security_iam_v31.py`
  - After `D-09`: `.venv/bin/python -m pytest tests/test_dms_routes.py tests/test_wf_security.py`
  - After `D-13`: `.venv/bin/python -m pytest tests/test_doc_taxonomy_and_folders.py tests/test_iam_consolidation.py tests/test_ui_routing.py tests/test_dms_routes.py tests/test_ges_role_catalog.py tests/test_ges_hierarchical_iam.py` followed by full suite `.venv/bin/python -m pytest`.
