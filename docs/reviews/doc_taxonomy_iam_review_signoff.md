# 5-Axis Code Review Sign-Off — `ges-doc-taxonomy-and-iam-consolidation`

- **Task ID:** `D-15-REVIEW` (`code-reviewer`)
- **Repository:** `/home/andrew/Documents/local-device/Project-Brain` (branch `develop-ges`)
- **Review Date:** `2026-12-22`
- **Spec Baseline:** [ges-doc-taxonomy-and-iam-consolidation.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-doc-taxonomy-and-iam-consolidation.spec.md)
- **Plan Baseline:** [ges-doc-taxonomy-and-iam-consolidation.plan.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-doc-taxonomy-and-iam-consolidation.plan.md)
- **Scope Reviewed:**
  - **Backend (13 files):** `doc_taxonomy.py`, `doc_folders.py`, `core/db.py`, `core/tenant_manager.py`, `doc_versioning.py`, `doc_scope_engine.py`, `routes/doc_scope.py`, `routes/sources.py`, `gateway/default_roles_seed.json`, `gateway/presets.py`, `gateway/role_catalog.py`, `routes/auth.py`, `routes/pm_team.py`
  - **Frontend (10 files):** `doc_server_picker.js`, `doc_server_picker.css`, `doc_hub.js`, `doc_scope_picker.js`, `audit_console.js`, `pm_team_workbench.js`, `persona_nav.js`, `help_guide.js`, `index.html`, `app.js`
  - **Tests (5 files + extended regression):** `test_doc_taxonomy_and_folders.py`, `test_iam_consolidation.py`, `test_dms_routes.py`, `test_ges_hierarchical_iam.py`, `test_ges_role_catalog.py` (plus `test_ges_role_mcp_binding.py`, `test_ui_routing.py`, `test_security_iam_v31.py`, `test_ges_workspace_guard.py`, `test_wf_security.py`)

---

## Executive Verdict: `APPROVED` *(0 P0 · 0 P1 · 7 P2 · 8 Nit)*

The `ges-doc-taxonomy-and-iam-consolidation` implementation satisfies all core functional, security (`INV-DOC-01..08`, `INV-IAM-01..05`), dual-dialect SQLite/PostgreSQL, air-gap, and backwards-compatibility requirements with **zero `P0` critical defects** and **zero `P1` blocking defects**.

All 11 taxonomy groups, 36 canonical `doc_role` codes, and the legacy `spec` alias (`37` accepted values) are synchronized verbatim between Python (`doc_taxonomy.py`) and JS (`doc_server_picker.js`). Dual virtual + physical scaffolding preflights strictly through `workspace_guard.py` before writing any directory or DB row, uses `O_NOFOLLOW` on file reads, blocks symlinks/traversal/dotdirs/sensitive files, leaks zero raw OS paths, and deletes only empty virtual DB records. IAM consolidation cleanly removes `Identity RBAC (cũ)`, preserves HTTP `200` SPA shell serving with client-side redirects for `/app/settings/iam`, `/app/iam`, and `/app/auth` → `/app/pm/team`, keeps `GET /pm/team/presets` strictly at 10 DB-seeded roles (with `legacy_roles: [client]` for admins), enforces PM non-escalation against `actor_capabilities` across create/patch/put-permissions, and relocates `Global Auth & Security Policy` into an Admin-only tab inside `/app/admin/audit`.

---

## Summary Table

| Severity | Count | Blocking? | Summary |
|---|---:|---|---|
| **P0 (Critical)** | 0 | No | Clean — zero auth bypass, path escape, symlink escape, XSS, data loss, or CDN leaks. |
| **P1 (Blocking)** | 0 | No | Clean — all core invariants and acceptance criteria verified green. |
| **P2 (Minor / Non-Blocking)** | 7 | No | Lock indicator on initial `GET /auth/settings`, partial-import error key mismatch in picker UI, 2 workflow caps missing from JS fallback constant, dark-mode `meta[name="color-scheme"]` selector gap, legacy scan sort `stat()` call, picker tab gating/spec note, and pre-existing `test_security_iam_v31.py` failure. |
| **Nit** | 8 | No | Classifier generic `readme` rule precedence, duplicate `./` normalization, post-filter key disambiguation, inline styles / `<fieldset>` polish, `window.confirm` consistency, `atomic_txn` alignment, macOS symlink prefix note, and file-size / pre-existing CSS notes. |

---

## Independent Reviewer Verification

| Check | Result |
|---|---|
| Python syntax (`py_compile`, 17 files) | `SYNTAX_ALL_OK` |
| JavaScript syntax (`node --check`, 8 files) | `SYNTAX_ALL_OK` |
| Taxonomy parity (`doc_taxonomy.py` vs `doc_server_picker.js` `DEFAULT_TAXONOMY`) | `Groups: True (11/11)`, `Types: True (36/36)`, `ALL_DOC_ROLE_IDS: 37`, `aliases: {'spec': 'tech_spec'}` |
| Auto-classify spot-check (15 paths across all 11 groups + unknown fallback) | `15/15 OK` |
| IAM seed sync (`PERMISSION_CATALOG`, `default_roles_seed.json`, `ODC_ROLE_PRESETS`, `_SEED_CAPABILITY_UPGRADES`, `auth.PERSONA_CAPABILITIES`) | Exact match: `['admin', 'ba', 'pm', 'qc', 'tech_lead']` for both `docs:import_server` and `docs:manage_folders`; zero preset-vs-seed drift |
| Dual-dialect SQL audit (`doc_folders.py`, `core/db.py`, `core/tenant_manager.py`) | Zero `AUTOINCREMENT`, `SERIAL`, `JSONB`, `PRAGMA`, or `%s` SQL placeholders; 100% DDL match to Spec §3.1 |
| Filesystem / OS path leak audit (`doc_folders.py`, `doc_taxonomy.py`, `sources.py` diff) | `0` occurrences of `str(root.path)`, `str(parent_dir)`, `str(root_dir)`, `rmtree`, `unlink`, `rmdir`, `subprocess`, `shell=` |
| Air-gap / Zero-CDN / XSS audit (all 7 scoped JS modules) | `0` external URLs/CDNs, `0` `eval`/`new Function`, `0` HTML inline event handlers (`doc_hub.js` has 2 JS `.onclick =` property assignments only), `0` unescaped dynamic HTML interpolations |
| CSS class parity (`doc_server_picker.css`, `doc_hub.js`, `doc_scope_picker.js`, `audit_console.js`, `pm_team_workbench.js`) | `0` newly introduced missing CSS classes (see `Nit-8` for pre-existing classes) |
| Scoped pytest suite (`test_doc_taxonomy_and_folders.py`, `test_iam_consolidation.py`, `test_dms_routes.py`, `test_ges_hierarchical_iam.py`, `test_ges_role_catalog.py`, `test_ges_role_mcp_binding.py`, `test_ui_routing.py`) | **`108 passed` in `74.64s`** |
| Extended security & IAM regression suite (above 7 + `test_security_iam_v31.py`, `test_ges_workspace_guard.py`, `test_wf_security.py`) | **`277 passed, 1 failed` in `298.42s`** — lone failure is pre-existing/out-of-scope `test_security_iam_v31.py::test_include_optional_v31_routers_skips_missing_and_mounts_present` (see `P2-7`). Note: task context cites `201/201` from the implementer's run; this review independently verified `108/108` scoped and `277/278` extended. |

---

## 5-Axis Evaluation

### 1. Correctness & Spec Parity — **Pass (Strong)**
- **11 groups / 36+1 roles:** [doc_taxonomy.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/doc_taxonomy.py#L46-L226) defines all 11 ordered groups (including `10-client-qa`: `qa_log`, `clarification`, `client_decision`), 36 canonical codes (`5+4+4+3+4+4+3+2+3+3+1 = 36`), and `LEGACY_ROLE_ALIASES = {"spec": "tech_spec"}`. `resolve_doc_group("spec")` maps to `"03-architecture"`, `get_roles_for_group("03-architecture")` includes `"spec"`, and `normalize_doc_role("spec")` preserves `"spec"` verbatim for DB backwards compatibility. All 11 pre-existing roles remain valid.
- **Dual virtual + physical scaffold:** [doc_folders.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/doc_folders.py#L922-L1244) supports idempotent virtual row creation + optional physical directory scaffolding (`mkdir(parents=False, exist_ok=False)` segment-by-segment), sub-module slug validation (`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`), preflight-before-DB-write ordering (zero orphan rows on `503`/`403`/`400`), and virtual-only deletion (`409` on non-empty subtree, `physical_untouched: True`).
- **Selective import, auto-classify, per-file override & SHA-256 sync:** [sources.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L2200-L2590) and [doc_versioning.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/doc_versioning.py#L5180-L5405) implement `taxonomy`, `preserve`, and `flat` modes, strict per-file override validation (`strict=True`), virtual folder chain registration for both `uploaded` and `skipped_unchanged` items, and SHA-256 skip-unchanged / version-bump-on-modify sync. Minor UI error-key mismatch noted in `P2-2`.
- **IAM consolidation, redirect & Policy tab:** `btnTabAuth` / `Identity RBAC (cũ)` removed from `index.html` and `persona_nav.js`; `help_guide.js` links updated to `/app/pm/team` and `/app/admin/audit`; `app.js:816-817,3848-3852,3918-3945` aliases `/app/iam` and `/app/auth` to `/app/settings/iam` and redirects non-portal callers to `/app/pm/team` via `history.replaceState` preserving query params; `GET /pm/team/presets` returns strictly 10 DB-seeded roles plus `legacy_roles: [client]` for admins; `pm_team_workbench.js` adds Admin Role Preset CRUD (`/admin/gateway/roles*`) and Create/Edit User inline capability overrides; `audit_console.js` hosts the Admin-only `policy` tab (`GET/PUT /auth/settings`). Initial `GET /auth/settings` lock metadata gap noted in `P2-1`.

### 2. Security & Isolation (`INV-DOC-01..08`, `INV-IAM-01..05`) — **Pass (Strong)**
- **`INV-DOC-01` (Fail-Closed Allowlist):** `/sources/workspace/*`, physical scaffolding in `/sources/folders*`, and hardened legacy `/sources/folder-scan` & `/sources/ingest-folder` all resolve strictly via `workspace_guard.py`, returning `503 workspace_root_unconfigured`, `403 path_outside_root`/`symlink_escape_blocked`, or `400 invalid_path`.
- **`INV-DOC-02` (Zero Symlink Escape & Traversal):** Segment-by-segment `is_symlink()` + `resolve(strict=True)` + `is_relative_to(root.path)` + `_is_forbidden_system_path()` checks exist on read scans, file selection, and physical `mkdir` scaffolding. `_read_file_bytes_nofollow()` and `_sha256_file_nofollow()` open leaf files with `O_NOFOLLOW` and bounded lengths.
- **`INV-DOC-03` (Sensitive & Dotdir Masking):** `_is_blocked_dir_name()`, `_validate_physical_segments()`, and `is_sensitive_filename()` mask `.git`, `.env*`, `.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`, `.projectbrain`, `node_modules`, `.venv`, `*.db`, `*.sqlite*`, `secrets.*`, etc.
- **`INV-DOC-04` (Non-Destructive Scaffolding):** Zero `unlink`/`rmtree`/`rmdir` calls; `mkdir(parents=False, exist_ok=False)` never overwrites files or follows existing symlinks; `DELETE /sources/folders` touches DB only.
- **`INV-DOC-05` (Zero OS Path Leakage):** Only opaque `root_id`, `label`, `rel_path`, and `primary`/`extra_N` tokens are returned across `/sources/workspace/*`, `/sources/folders*`, and hardened legacy routes.
- **`INV-DOC-06` (Capability Gating):** Verified on all new and legacy routes (see `P2-6` for the intentional `docs:manage_folders` browse allowance and `qc` `docs:import_server` note).
- **`INV-DOC-07` (Idempotent SHA-256 & Strict Overrides):** Per-file `doc_role` / `folder_path` validated with `strict=True`, `validate_doc_key()` enforces `^[a-z0-9][a-z0-9_-]{0,127}$` (`HTTP 400`), upload magic bytes/extension/size validated via `validate_upload_bytes()`.
- **`INV-DOC-08` (Exact Subtree & Group Filtering):** Verified across `doc_folders.py:233-239`, `doc_versioning.py:681-687,949-955`, `doc_scope_engine.py:117-121,437-487`, and `doc_hub.js:254-261`.
- **`INV-IAM-01..05`:** `auth.py:1143-1170` gates `GET/PUT /auth/settings` to Admin (`401`/`403`); `audit_console.js` hides the `policy` tab and short-circuits `loadPolicy()`/`savePolicy()` when `!isAdminAccount()`; `role_catalog.py:2556-2652` blocks both `ADMIN_ONLY_PERMISSION_IDS` (`403 admin_capability_forbidden`) and newly added unheld non-admin capabilities (`403 role_escalation_denied`); all 3 non-admin `set_user_custom_permissions()` call sites in `pm_team.py` (`1206`, `1585`, `1904`) pass `actor_capabilities=set(actor.get("capabilities") or ())`; `_HARD_DENY_LLM_PRESETS = frozenset({"auditor", "client"})` preserves hard isolation; `pm_team.py:1538-1540` prevents editing a user without changing role from clobbering `capabilities_json`.
- **XSS & Air-Gap:** Zero external CDNs/URLs, zero `eval`/`new Function`, zero HTML inline handlers, strict `PBWorkbench.escapeHTML` usage across all modified/new JS modules.

### 3. Database & Dual-Dialect Integrity — **Pass (Clean)**
- `project_doc_folders` DDL and `idx_proj_doc_folders_lookup` in [core/db.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/db.py#L1820-L1868) and [core/tenant_manager.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/tenant_manager.py#L615-L632) match Spec §3.1 column-for-column (`TEXT`, `INTEGER`, `BIGINT`, `UNIQUE(project_id, source_id, branch, folder_path)`), and `"project_doc_folders"` is registered in the tenant table set (`core/db.py:121`).
- `document_versions` schema is untouched; `doc_group` is derived deterministically in O(1) via `resolve_doc_group()`.
- `doc_folders.py` uses `?` placeholders and standard `ON CONFLICT (...) DO UPDATE SET ... EXCLUDED.*` syntax.
- `search_document_history()` escapes LIKE metacharacters via `_escape_like()` (`\`, `%`, `_`) with `ESCAPE '\'` (safe on both SQLite and PostgreSQL `standard_conforming_strings=on`).
- Exact subtree boundary (`/02-design` ≠ `/02-design-v2`) holds in Python and SQL (`= ? OR LIKE ? ESCAPE '\'`).
- **Zero N+1 queries:** `pm_team.py:589-602` loads `role_specs` once per `list_team_users()` request; `doc_folders.py:878-885` computes subtree counts in memory from `direct_counts`; `sources.py:700-764` bulk-loads active hashes/doc keys once per scan/import.

### 4. UI / UX & CSS Integrity — **Pass (Minor Polish in `P2-4`, `Nit-4`, `Nit-5`)**
- `doc_server_picker.css` dynamically injects `<link id="docServerPickerStyles">` idempotently with zero `index.html` coupling, responsive `@media (max-width: 960px)` and `@container (width < 600px)` layouts, zero missing CSS classes, and full light/dark custom properties for `[data-theme="dark"]` / `.dark-mode`.
- Zero newly introduced missing CSS classes in `doc_hub.js`, `doc_scope_picker.js`, `audit_console.js`, or `pm_team_workbench.js`.
- `<dialog closedby="any">` + pointer-outside fallback implemented cleanly in `doc_server_picker.js`; `<fieldset>`/`<legend>` semantics used cleanly in `pm_team_workbench.js`.
- Minor dark-mode theme toggle selector mismatch (`meta[name="color-scheme"]`) noted in `P2-4`.

### 5. Maintainability & Regression Safety — **Pass (Clean)**
- Clean modular separation (`doc_taxonomy.py` pure zero-dep catalog, `doc_folders.py` persistence/scaffolding, `doc_server_picker.js`/`.css` reusable modals).
- Full backwards compatibility preserved for legacy `doc_role="spec"`, `folder_path="/"` docs, `GET /app/settings/iam` (`200 text/html`), `/auth/accounts*`, `/auth/settings`, and `GET /pm/team/presets` (`len == 10`).
- `108/108` scoped tests pass; `277/278` extended tests pass (only pre-existing `test_security_iam_v31.py` fails — see `P2-7`).

---

## Detailed Findings

### P2 — Minor / Non-Blocking

1. **`P2-1` — `GET /auth/settings` omits `odc_local_only` / `locked_fields`, delaying lock indicators until a rejected `PUT` (`INV-IAM-02`)**
   - **Locations:** [auth.py:633-638](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/auth.py#L633-L638), [audit_console.js:552-596,398-404](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/audit_console.js#L552-L596)
   - **Detail:** `_get_auth_settings()` returns only `{allow_registration, default_signup_role, session_ttl_hours, require_rest_auth}`. `audit_console.js` checks 8 candidate keys (`odc_local_only`, `local_only`, `locked_fields`, etc.) and sees none on initial load, so under `PB_ODC_LOCAL_ONLY=true` the checkboxes appear enabled until a `PUT /auth/settings` returns `403`. Backend lock enforcement (`auth.py:3372-3396`) remains 100% intact.
   - **Fix:** Include `"odc_local_only": is_odc_local_only()` and `"locked_fields": ["allow_registration", "require_rest_auth"] if is_odc_local_only() else []` in `get_auth_settings_endpoint()` (and `put`).

2. **`P2-2` — `doc_server_picker.js` checks `relative_path`/`rel_path` on import errors, missing `filename` returned by `upload_batch_documents()`**
   - **Locations:** [doc_server_picker.js:1650-1659](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/doc_server_picker.js#L1650-L1659), [doc_versioning.py:5286,5330,5405](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/doc_versioning.py#L5286)
   - **Detail:** `upload_batch_documents()` appends `{"filename": rel_hint or fname, "error": str(exc)}`, whereas `doc_server_picker.js` reads `e.relative_path || e.rel_path || ''`. On partial import failure, `erroredPaths` is empty and failed rows are marked `syncStatus = 'unchanged'` (`SYNCED`) and unchecked in the table UI (while the result banner/toast still correctly displays `Errors: N`).
   - **Fix:** Read `e.relative_path || e.rel_path || e.filename || ''` in `doc_server_picker.js` (and/or include `relative_path` in `sources.py` error entries).

3. **`P2-3` — `PM_ADMIN_ONLY_CAPS` & `PM_FALLBACK_PERMISSION_CATALOG` omit `workflow:manage_clients` and `workflow:approve_high_risk`**
   - **Locations:** [pm_team_workbench.js:102-115,184-185,302-312,753](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/pm_team_workbench.js#L102-L115) vs `role_catalog.ADMIN_ONLY_PERMISSION_IDS`
   - **Detail:** Backend `ADMIN_ONLY_PERMISSION_IDS` contains 14 IDs including `workflow:manage_clients` and `workflow:approve_high_risk`. The JS fallback constant `PM_ADMIN_ONLY_CAPS` has only 12 IDs, and `PM_FALLBACK_PERMISSION_CATALOG` sets `admin_only: false` for all entries. Initial render uses server catalog `item.admin_only === true` properly, but the delegated `change` handler calls `isCapLockedForActor(capId)` with a string ID, which bypasses `item.admin_only`. Server-side `role_catalog.set_user_custom_permissions()` still enforces `403 admin_capability_forbidden`.
   - **Fix:** Add both workflow admin IDs to `PM_ADMIN_ONLY_CAPS` and look up the catalog item object inside `change` handlers.

4. **`P2-4` — Dark-mode selector gap for `meta[name="color-scheme"][content="dark"]`**
   - **Locations:** [doc_hub.js:48-67](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/doc_hub.js#L48-L67), [doc_scope_picker.js:192-205](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/doc_scope_picker.js#L192-L205), [doc_server_picker.css:86-117](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/doc_server_picker.css#L86-L117)
   - **Detail:** `theme_boot.js` and `app.js:1269-1326` toggle dark mode via `<meta name="color-scheme" content="dark">` (matched in `style.css:9268-9270` by `:root:has(> head > meta[name="color-scheme"][content="dark"]):not([data-theme='light'])`). `doc_hub.js` and `doc_scope_picker.js` override `.dh-group-pill` / `.doc-scope-group-badge` text colors only inside `@media (prefers-color-scheme: dark)`, and `doc_server_picker.css` scopes full dark palette tokens to `[data-theme="dark"]` / `.dark-mode`. Explicit dark-mode toggle on a light-OS host leaves darker pill text (`#b45309`, `#047857`, `#b91c1c`).
   - **Fix:** Match `style.css`'s 4-trigger dark selector pattern across all three stylesheets.

5. **`P2-5` — Legacy `_scan_existing_folder()` sort key calls `p.is_dir()` (follows symlinks) before symlink skip**
   - **Locations:** [sources.py:1894,1902](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L1894)
   - **Detail:** `sorted(curr_dir.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))` invokes `stat()` on symlink entries before line 1902 checks `entry.is_symlink()`, risking an unhandled `OSError` on dangling/looped symlinks. The new `_scan_workspace_docs()` correctly uses `os.scandir()` + `e.is_dir(follow_symlinks=False)`.
   - **Fix:** Align `_scan_existing_folder()` with `_scan_workspace_docs()`'s `os.scandir()` pattern.

6. **`P2-6` — Minor tab gating in `openBatchUploadModal` & `INV-DOC-06` wording note**
   - **Locations:** `doc_hub.js` (`data-rag-mode="server"` tab inside `openBatchUploadModal`), `sources.py` (`/sources/workspace/roots`, `/sources/workspace/browse`, `/sources/workspace/import-docs`)
   - **Detail:** (a) Tab `2. Chọn Thư Mục Server` in `openBatchUploadModal` renders even when `!canImportServer` (clicking it safely warns and backend enforces `403`). (b) `/workspace/roots` and `/workspace/browse` intentionally permit `("docs:import_server", "docs:manage_folders")` so the Scaffold modal works for folder managers; import routes check `docs:import_server` without requiring `doc:write` (consistent with `qc` receiving `docs:import_server` without `doc:write` in `default_roles_seed.json`).
   - **Fix:** Conditionally hide/disable `data-rag-mode="server"` when `!canImportServer`; optionally clarify `INV-DOC-06` in the spec doc.

7. **`P2-7` — Pre-existing / out-of-scope test failure in `test_security_iam_v31.py`**
   - **Location:** `tests/test_security_iam_v31.py:388` (`test_include_optional_v31_routers_skips_missing_and_mounts_present`)
   - **Detail:** Fails both inside the 10-file extended run (`277 passed, 1 failed`) and in isolation (`AssertionError: Missing expected mounted path: /dms/baselines`). Neither `test_security_iam_v31.py` nor `api.py` / `docs_governance.py` was modified by `ges-doc-taxonomy-and-iam-consolidation`.
   - **Fix:** Triage separately in a follow-up ticket checking `api.py` optional router stubbing.

### Nit — Polish & Observations

- **`Nit-1`** ([doc_taxonomy.py:432,511-523](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/doc_taxonomy.py#L432)): Generic filename tokens (`readme`, `module`, `component`) override parent folder groups (e.g., `05-testing-qa/readme.md` → `04-development/module_doc`, confidence `0.85`).
- **`Nit-2`** ([sources.py:1423-1426](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L1423-L1426)): `seen_rel` dedup in `import_workspace_documents()` does not collapse `./` or `//` (SHA-256 skip still prevents duplicate versions).
- **`Nit-3`** (`sources.py` `_scan_workspace_docs`): `doc_key` collision disambiguation runs after `ext_filter`/`keyword`/`doc_group_filter`, so a filtered-out sibling with the same stem won't trigger disambiguation during scan preview.
- **`Nit-4`** (`doc_server_picker.js`): 18 inline `style="..."` attributes (CSP-allowed under `style-src 'self' 'unsafe-inline'`) and the 11-group scaffold checkbox grid lacks `<fieldset>`/`<legend>` wrapping.
- **`Nit-5`** (`pm_team_workbench.js:1386,1400`): `deleteRolePreset()` and `resetDefaultRolePresets()` use native `window.confirm()` rather than the themed `PBWorkbench.confirmAction()` modal used in `doc_hub.js`.
- **`Nit-6`** (`doc_folders.py:979-1009,1180-1200`, `doc_server_picker.js:1599-1600`): `doc_folders.py` uses `tenant_context` + `db.commit()` instead of `atomic_txn()`, and `doc_server_picker.js` sends both `selected_files` and `items` (plus `relative_path` & `rel_path`) for compat.
- **`Nit-7`** (`sources.py:312-317`): Legacy absolute path resolution walks up above the workspace root checking `cur.is_symlink()`, which is fail-closed/safe on Linux but could reject symlinked OS temp prefixes (e.g., `/var` on macOS).
- **`Nit-8`** (`pm_team.py:483`, pre-existing CSS & file sizes): `parsed_caps if parsed_caps else list(default_caps)` falls back to defaults if `capabilities_json="[]"` (matching `role_catalog.py:2586`). Pre-existing missing CSS classes untouched by this feature: `doc_hub.js` (`dh-baselines-card`, `dh-batch-results`, `dh-comment-form`, `dh-meta-title-block`, `dh-reader-body`, `dh-tree-branch`) and `audit_console.js` (`ges-aud-tab-hint`). Large modules (`doc_server_picker.js` 2,746 LOC, `doc_folders.py` 1,373 LOC) are well-structured with clear section headers.
