# Execution Plan: Per-Project Workspace Isolation, Scoped Memberships & Unified Document Build

- **Feature ID:** `ges-project-workspace-isolation-and-unified-doc-build`
- **Spec:** [ges-project-workspace-isolation-and-unified-doc-build.spec.md](../specs/ges-project-workspace-isolation-and-unified-doc-build.spec.md)
- **Master To-Do:** [ges-project-workspace-isolation-and-unified-doc-build.todo.md](./ges-project-workspace-isolation-and-unified-doc-build.todo.md)
- **Branch:** `develop-ges`
- **Rules:** Dual-dialect SQLite 3 & PostgreSQL 16 (`TEXT`/`INTEGER`/`BIGINT`, `?` placeholders, `gateway/db_tx.py` `atomic_txn`). Generic names only (`parent-program`, `child-alpha`, `child-beta`, `child-gamma`, `web-fe`, `api-be`).

---

## 1. Parallel Wave DAG & Strictly Disjoint File Ownership

```mermaid
flowchart LR
    W00["W-00: Spec & Plan<br/>(DONE)"]
    W01["W-01: DB Schema &<br/>tenant_manager"]
    W02["W-02: workspace_guard<br/>Jail & Atomic Write"]
    W03["W-03: project_memberships<br/>Service"]
    W04["W-04: doc_taxonomy<br/>Fixed Folder Rules"]
    W05["W-05: doc_build_panel<br/>.js/.css (UI)"]
    W06["W-06: routes/auth.py<br/>Scoped Caps & /auth/me"]
    W07["W-07: doc_folders &<br/>build_runner"]
    W08["W-08: doc_build_runner<br/>5-Phase SSE Engine"]
    W09["W-09: master_topology,<br/>project_sources, pm_team"]
    W10["W-10: graphify, sources,<br/>doc_build, api.py"]
    W11["W-11: app, index,<br/>persona_nav, pm_team_wb"]
    W12["W-12: graph_builder,<br/>doc_picker, doc_hub"]
    W13["W-13: Tests &<br/>Regression Suite"]
    W14["W-14: Review & Carbon<br/>Security Audit"]

    W00 --> W01
    W00 --> W02
    W00 --> W03
    W00 --> W04
    W00 --> W05
    W01 --> W06
    W03 --> W06
    W01 --> W07
    W02 --> W07
    W04 --> W07
    W01 --> W08
    W02 --> W08
    W04 --> W08
    W01 --> W09
    W02 --> W09
    W03 --> W09
    W06 --> W09
    W07 --> W09
    W01 --> W10
    W02 --> W10
    W04 --> W10
    W06 --> W10
    W07 --> W10
    W08 --> W10
    W09 --> W11
    W06 --> W11
    W05 --> W12
    W09 --> W12
    W10 --> W12
    W11 --> W13
    W12 --> W13
    W13 --> W14
```

### Disjoint File-Ownership Matrix (ZERO Overlap Within Any Wave)

| Task | Wave | Suggested Channel / Model | Depends On | Strictly Owned Files |
| --- | --- | --- | --- | --- |
| `W-00` | 0 | `spec-engineer` (DONE) | — | `docs/specs/ges-project-workspace-isolation-and-unified-doc-build.spec.md`, `docs/plans/ges-project-workspace-isolation-and-unified-doc-build.plan.md`, `docs/plans/ges-project-workspace-isolation-and-unified-doc-build.todo.md` |
| `W-01` | 1 | `builder` — `gemini-4-neon` (dual-dialect DB foundation) | `W-00` | `src/projectbrain/core/db.py`, `src/projectbrain/core/tenant_manager.py`, `src/projectbrain/migrations/020_workspace_isolation_and_doc_build.sql` *(new)* |
| `W-02` | 1 | `builder` — `gemini-4-neon` (filesystem security boundary) | `W-00` | `src/projectbrain/graphify_engine/workspace_guard.py` |
| `W-03` | 1 | `builder` — `gemini-4-helium` | `W-00` | `src/projectbrain/gateway/project_memberships.py` *(new)* |
| `W-04` | 1 | `builder` — `lan/qwen4-coding` (`$0.00`) | `W-00` | `src/projectbrain/graphify_engine/doc_taxonomy.py` |
| `W-05` | 1 | `builder` — `lan/qwen4-coding` (`$0.00`) | `W-00` | `src/projectbrain/server/static/modules/doc_build_panel.js` *(new)*, `src/projectbrain/server/static/modules/doc_build_panel.css` *(new)* |
| `W-06` | 2 | `builder` — `gemini-4-neon` (auth/capability/MCP boundary) | `W-01`, `W-03` | `src/projectbrain/server/routes/auth.py`, `src/projectbrain/ai/mcp.py` |
| `W-07` | 2 | `builder` — `gemini-4-helium` | `W-01`, `W-02`, `W-04` | `src/projectbrain/graphify_engine/doc_folders.py`, `src/projectbrain/graphify_engine/build_runner.py` |
| `W-08` | 2 | `builder` — `gemini-4-helium` | `W-01`, `W-02`, `W-04` | `src/projectbrain/graphify_engine/doc_build_runner.py` *(new)* |
| `W-09` | 3 | `builder` — `gemini-4-helium` | `W-01`–`W-03`, `W-06`, `W-07` | `src/projectbrain/server/routes/master_topology.py`, `src/projectbrain/server/routes/project_sources.py`, `src/projectbrain/server/routes/pm_team.py` |
| `W-10` | 3 | `builder` — `gemini-4-neon` (`sources.py` 4.3k lines + `/mcp-http` + DLP/upload/jail boundary) | `W-01`, `W-02`, `W-04`, `W-06`–`W-08` | `src/projectbrain/server/routes/graphify.py`, `src/projectbrain/server/routes/codegraph.py`, `src/projectbrain/server/routes/sources.py`, `src/projectbrain/server/routes/doc_build.py` *(new)*, `src/projectbrain/server/api.py` |
| `W-11` | 4 | `builder` — `gemini-4-neon` (`app.js` 9.8k lines + IAM static check safety) | `W-06`, `W-09` | `src/projectbrain/server/static/app.js`, `src/projectbrain/server/static/index.html`, `src/projectbrain/server/static/modules/persona_nav.js`, `src/projectbrain/server/static/modules/pm_team_workbench.js` |
| `W-12` | 4 | `builder` — `lan/qwen4-coding` (`$0.00`, failover `deepseek-v4.1-flash`) | `W-05`, `W-09`, `W-10` | `src/projectbrain/server/static/modules/graph_builder.js`, `src/projectbrain/server/static/modules/doc_server_picker.js`, `src/projectbrain/server/static/modules/doc_hub.js` |
| `W-13` | 5 | `test-engineer` — `gemini-4-helium` | `W-11`, `W-12` | `tests/test_ges_workspace_isolation.py` *(new)*, `tests/test_ges_project_memberships.py` *(new)*, `tests/test_ges_unified_doc_build.py` *(new)*, `tests/test_ges_ui_graph_builder.py`, `tests/test_doc_taxonomy_and_folders.py`, `docs/reports/workspace_isolation_doc_build_test_report.json` |
| `W-14` | 6 | `security-auditor` & `code-reviewer` — **`gemini-4-carbon`** (`high`, Rule 1 locked) | `W-13` | `docs/reviews/workspace_isolation_doc_build_review.md`, `docs/security/workspace_isolation_doc_build_security_audit.md` |

---

## 2. Task-by-Task Implementation Details & Verification Gates

### Wave 1 — Foundation & Standalone Modules (5 Concurrent Slices)

#### `W-01`: Dual-Dialect Schema & `tenant_manager` Helpers
- Add `project_memberships`, `project_doc_build_targets`, `doc_build_jobs` to `_MASTER_ONLY_TABLES` in `core/db.py`.
- Add dual-dialect DDL statements to `_MASTER_CATALOG_STATEMENTS` in `core/tenant_manager.py` and write `src/projectbrain/migrations/020_workspace_isolation_and_doc_build.sql`.
- Add idempotent `ALTER TABLE` helpers in `tenant_manager.py` (`_ensure_workspace_and_build_columns_on_conn(conn, is_pg)` invoked inside `ensure_master_catalog()`) for:
  - `master_projects`: `parent_program`, `workspace_root_id`, `workspace_rel_path`, `source_rel_path`, `docs_rel_path`, `strict_fixed_doc_folders` (`DEFAULT 1`), `sync_uploads_to_disk` (`DEFAULT 1`).
  - `master_project_sources`: `workspace_root_id`, `workspace_rel_path`, `default_mode`, `auto_split_docs`, `auto_link_sources`, `last_job_id`, `last_built_at`.
- Add methods on `ProjectDatabaseManager`:
  - `get_project_workspace_binding(project_id)` (returns `None` if no row in `master_projects` — vital for legacy upload compat!)
  - `update_project_workspace_binding(project_id, **fields)`
  - `upsert_doc_build_target(...)`, `list_doc_build_targets(project_id)`, `get_doc_build_target(target_id, project_id)`, `delete_doc_build_target(target_id, project_id)`
  - Extend `update_project_source()` `direct_cols` with the 6 new build-binding columns and include all new fields in `get_master_topology()`.
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/core/db.py src/projectbrain/core/tenant_manager.py`

#### `W-02`: `workspace_guard.py` Per-Project Jailing & Atomic Write
- Add `ProjectWorkspaceNotBoundError(WorkspacePathError)` with `code="project_workspace_not_bound"`; include it in `VALID_PATH_ERROR_CODES`.
- Implement:
  - `get_project_scoped_roots(project_id, *, is_admin=False, scope_kind="any") -> List[WorkspaceRoot]`
    - **Step 1:** Check `get_allowed_workspace_roots()` — if empty, raise `WorkspaceRootUnconfiguredError` (`503` before `403`, `INV-JAIL-01`).
    - **Step 2:** If `is_admin=True`, return all configured roots.
    - **Step 3:** Look up `master_projects` via `tenant_manager.get_project_workspace_binding(project_id)`. If missing or `workspace_rel_path` empty/`"."`/`".."`, raise `ProjectWorkspaceNotBoundError` (`403`, `INV-JAIL-02`).
    - **Step 4:** Resolve scoped subdir (`source_rel_path` / `docs_rel_path` validated strictly inside `workspace_rel_path`). Return a single jailed `WorkspaceRoot` (`root_id=bound_root_id`, `label=scoped_dir.name`, `path=scoped_resolved`, `is_primary=True`).
  - `resolve_project_safe_dir(project_id, root_id, rel_path="", *, is_admin=False, scope_kind="any") -> Tuple[WorkspaceRoot, Path, str]` returning `(jailed_root, resolved_dir, canon_root_rel_path)` so callers can persist canonical root-relative paths in DB while keeping non-admin responses prefix-free (`INV-JAIL-05`).
  - `browse_project_directory(...)`, `preview_project_directory(...)`, `collect_project_safe_files(...)`.
  - `sanitize_upload_filename(raw_name)` (reject empty, `.`, `..`, control/BiDi chars, Windows reserved names, `is_sensitive_filename()`).
  - `atomic_write_safe_file(project_id, fixed_folder_rel, filename, data)` using `resolve_project_safe_dir(..., is_admin=False, scope_kind="docs")`, segment-by-segment `is_symlink()` check during `mkdir`, temp file with `os.O_CREAT|os.O_EXCL|os.O_WRONLY|O_NOFOLLOW` (`0o640`), `fsync`, destination `lstat` symlink block (`403 symlink_escape_blocked`), and `os.replace()` (`INV-UPL-04`).
- Preserve ALL existing signatures (`get_allowed_workspace_roots`, `resolve_safe_dir`, `browse_directory`, `preview_directory`, `collect_safe_files`).
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/graphify_engine/workspace_guard.py && .venv/bin/pytest tests/test_ges_workspace_guard.py -q`

#### `W-03`: `gateway/project_memberships.py` *(new)*
- Dual-dialect CRUD (`gateway.db_tx.atomic_txn`, `?` placeholders, zero SQL dialect divergence):
  - `VALID_MEMBERSHIP_ROLES = ("lead", "member", "kb_reader", "doc_reader")`
  - `DOC_READER_ALLOWED_CAPABILITIES = frozenset({"doc:read", "doc:read_approved", "copilot:ask"})`
  - `KB_READER_ALLOWED_CAPABILITIES = frozenset({"doc:read", "doc:read_approved", "copilot:ask"})` *(plus read-only Graph Explorer access via `membership_role == "kb_reader"`, never granting `graph:build` / `docs:import_server` / `doc:write`)*
  - `DOC_READER_ALLOWED_MCP_TOOLS = frozenset({"projectbrain_discover_documents", "projectbrain_get_document_content", "projectbrain_query"})`
  - `KB_READER_ALLOWED_MCP_TOOLS = frozenset({"projectbrain_list_sources", "projectbrain_query", "projectbrain_query_codegraph", "projectbrain_query_graphify", "projectbrain_hybrid_query", "projectbrain_cross_source_impact", "projectbrain_trace_code_and_docs", "projectbrain_discover_documents", "projectbrain_get_document_content", "projectbrain_get_project_pitfalls", "projectbrain_query_learned_rules", "projectbrain_database_topology"})`
  - `LEAD_PROJECT_CAPABILITY_FLOOR = frozenset({"doc:read", "doc:read_approved", "doc:write", "docs:import_server", "docs:manage_folders", "graph:build", "copilot:ask"})`
  - `ensure_project_memberships_schema()` (idempotent DDL matching `W-01`).
  - `list_memberships_for_user(username)`, `list_memberships_for_project(project_id)`, `get_membership(username, project_id)`, `upsert_membership(username, project_id, membership_role, *, granted_by=None)`, `delete_membership(username, project_id)`.
  - `build_effective_memberships_map(account)` merging explicit rows with legacy `allowed_projects` entries defaulting to `"member"`.
  - `resolve_effective_capabilities_for_project(account, project_id) -> Tuple[str, Set[str], str]`:
    - `admin` → global admin unchanged.
    - `kb_reader` → role clamped to `"reader"`, caps clamped to `KB_READER_ALLOWED_CAPABILITIES` (read-only Graph Explorer permitted without `graph:build`, write/workspace/team denied `403`).
    - `doc_reader` → role clamped to `"reader"`, caps clamped to `DOC_READER_ALLOWED_CAPABILITIES` (Graph Explorer AND write/workspace/team denied `403`).
    - `lead` → role at least `"collaborator"`, caps unioned with `LEAD_PROJECT_CAPABILITY_FLOOR` (never `admin:*`/`portal:only`/`gateway:*`).
    - `member` (or legacy implicit `allowed_projects`) → account preset/custom caps unchanged (`INV-MEM-03`, `INV-MEM-04`).
  - `resolve_effective_mcp_tools_for_project(account, project_id) -> Optional[Set[str]]`: intersects `KB_READER_ALLOWED_MCP_TOOLS` / `DOC_READER_ALLOWED_MCP_TOOLS` with the account's own `allowed_tools` so `ba`/`qc` never escalate (`INV-MEM-05`).
  - `sync_account_allowed_projects(username)` updating `mcp_accounts.allowed_projects` when memberships change (preserving `"*"` for global admins).
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/gateway/project_memberships.py`

#### `W-04`: `graphify_engine/doc_taxonomy.py`
- Add `FIXED_ROOT_FOLDER_IDS` (`tuple` of `01-requirements`..`11-general`), `is_valid_fixed_folder_path(folder_path)`, `validate_fixed_folder_path(folder_path, *, strict=True)` (raises `ValueError("invalid_fixed_folder: ...")` on `/`, `/docs`, `/specs/auth`, etc.), `resolve_group_from_folder_path(folder_path)`, `sync_folder_and_role(folder_path, doc_role, *, strict_fixed=False)` returning `(canon_folder_path, aligned_doc_role, doc_group, role_aligned_bool)`.
- Do NOT alter existing `DOC_GROUPS`, `DOC_TYPES`, `LEGACY_ROLE_ALIASES`, or `normalize_virtual_folder_path`.
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/graphify_engine/doc_taxonomy.py`

#### `W-05`: `doc_build_panel.js` & `doc_build_panel.css` *(new)*
- Air-gapped, Swiss-minimalist, zero CDN, zero inline `on*=` handlers, zero animations/pulses (`INV-BLD-03`, `INV-BLD-04`).
- Components:
  1. Dry-run preview panel grouped by the **11 Fixed Taxonomy Folders** showing `new`/`modified`/`unchanged` counts, sample files, and `skipped_symlinks`/`skipped_sensitive`.
  2. Live 5-phase SSE progress bar (`scanning → classifying → parsing → indexing → done`) with header-auth `fetch()` SSE parser (never `?token=`), `Last-Event-ID` reconnect, DLP-masked log tail, cancel button.
  3. Saved Doc Build Targets table with 1-click **Sync lại**, edit/delete, and new target form.
- Expose ES module exports + `window.PBDocBuildPanel`.
- **Verify:** `node --check src/projectbrain/server/static/modules/doc_build_panel.js` + brace-balance/no-CDN/no-inline-handler grep.

### Wave 2 — Auth/IAM & Async Build Engines (3 Concurrent Slices)

#### `W-06`: `routes/auth.py` & `ai/mcp.py` Project-Scoped Membership Enforcement
- `routes/auth.py`:
  - Call `ensure_project_memberships_schema()` inside `ensure_auth_schema()`.
  - Include `project_memberships` map (`{project_id: role}`) in `_build_account_dict()` (so `/auth/me`, `/auth/login`, `/auth/verify` return it automatically).
  - Update `_require_capability(..., project_id=..., source_id=...)` to call `resolve_effective_capabilities_for_project(account, base_project)` whenever `account` is authenticated and `project_id` is supplied:
    - Enforce `kb_reader` / `doc_reader` clamping BEFORE checking `min_role` / `capability` (`INV-MEM-02`), recording audit denial (`reason="kb_reader_restricted"` / `"doc_reader_restricted"`).
    - Verify `lead` capabilities apply inside their `lead` project without affecting any other project (`INV-MEM-03`).
  - Export `is_admin_account(account) -> bool`.
- `ai/mcp.py`:
  - Upgrade `_check_mcp_auth_context(resolved_project_id, *, write=False, tool_name=None, ...)` and `_check_mcp_write_rbac(resolved_project_id)` for defense-in-depth project-scoped enforcement of `lead | member | kb_reader | doc_reader` (`resolve_effective_capabilities_for_project` + `resolve_effective_mcp_tools_for_project`), blocking writes and out-of-scope tools on `kb_reader` / `doc_reader` projects.
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/server/routes/auth.py src/projectbrain/ai/mcp.py && .venv/bin/pytest tests/test_ges_hierarchical_iam.py tests/test_iam_consolidation.py -q`

#### `W-07`: `doc_folders.py` & `build_runner.py`
- `doc_folders.py`:
  - Thread `is_admin: bool = False` into `create_project_folder` and `scaffold_taxonomy_folders`, resolving physical paths via `resolve_project_safe_dir(..., is_admin=is_admin, scope_kind="docs")`.
  - Add `scaffold_project_workspace(project_id, *, workspace_root_id, workspace_rel_path, source_rel_path=None, docs_rel_path=None, branch="main", created_by="admin")` creating `<child>/source/` + `<child>/document/01-requirements..11-general/` safely on disk (segment symlink checks) + virtual rows in `project_doc_folders`.
- `build_runner.py`:
  - Thread `is_admin: bool = False` into `submit_job`, `submit_batch`, `_execute_job`, calling `resolve_project_safe_dir` / `collect_project_safe_files` with `scope_kind="source"`.
  - Persist `workspace_root_id`, canonical root-relative `workspace_rel_path`, `default_mode`, `auto_split_docs`, `auto_link_sources`, `last_job_id`, `last_built_at` to `master_project_sources` on submit and on completion (`INV-BLD-01`).
  - Helper `redact_job_rel_path_for_caller(job, project_id, *, is_admin=False)` stripping the project/scope prefix for non-admin reads (`INV-JAIL-05`).
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/graphify_engine/doc_folders.py src/projectbrain/graphify_engine/build_runner.py`

#### `W-08`: `graphify_engine/doc_build_runner.py` *(new)*
- Mirror `build_runner.py` architecture on `doc_build_jobs`:
  - `DocBuildRunner` with per-key lock (`(project_id, branch)`), global semaphore `PB_MAX_CONCURRENT_DOC_BUILDS` (`1..8`), 500-event SSE replay ring buffer, monotonic `seq`, `Last-Event-ID`, 15s `: keepalive`, DLP masking, host path redaction, cooperative cancellation, `recover_stale_doc_build_jobs()`.
  - 5 phases: `scanning → classifying → parsing → indexing → done`.
  - `dry_run_doc_build(...)` grouped strictly by the 11 Fixed Taxonomy Folders (`01-requirements`..`11-general`) with SHA-256 `new`/`modified`/`unchanged` detection.
  - Updates `project_doc_build_targets` (`last_synced_at`, `last_file_count`, `last_summary_json`) upon job completion (`INV-BLD-02`).
  - Redacts parent/project prefix on all paths emitted to non-admin callers (`INV-JAIL-05`).
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/graphify_engine/doc_build_runner.py`

### Wave 3 — REST/SSE API Routes & Startup Registration (2 Concurrent Slices)

#### `W-09`: `master_topology.py`, `project_sources.py`, `pm_team.py`
- `master_topology.py`:
  - Extend `collect_master_topology()` with the 7 workspace binding fields + `workspace_bound` bool.
  - Add `GET /master/projects/{project_id:path}/workspace-binding` (member/admin, prefix-redacted for non-admin).
  - Add `PATCH /master/projects/{project_id:path}` (Admin only, validates non-empty subdir inside configured root, `403` non-admin, `401` unauth when auth required).
  - Add `POST /master/projects/{project_id:path}/scaffold-workspace` (Admin only, calls `scaffold_project_workspace`).
  - Preserve existing unauthenticated baseline compat on `POST /master/projects`.
- `project_sources.py`:
  - Expose & accept saved build-binding fields on `GET/POST/PATCH /master/sources` (redacting parent prefix for non-admin when auth header present).
- `pm_team.py`:
  - Add `GET /pm/team/projects/{project_id:path}/memberships`, `PUT /pm/team/projects/{project_id:path}/memberships/{username}` (accepts `'lead' | 'member' | 'kb_reader' | 'doc_reader'`), `DELETE /pm/team/projects/{project_id:path}/memberships/{username}`.
  - Include scoped `project_memberships` map on `GET /pm/team/users` (strictly masked to `actor_projects` for non-admin PMs!).
  - Deny `kb_reader` & `doc_reader` on `/pm/team/*` (`403`).
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/server/routes/master_topology.py src/projectbrain/server/routes/project_sources.py src/projectbrain/server/routes/pm_team.py`

#### `W-10`: `graphify.py`, `codegraph.py`, `sources.py`, `doc_build.py` *(new)*, `api.py`
- `graphify.py`:
  - Replace direct `get_allowed_workspace_roots()` / `browse_directory()` / `preview_directory()` calls with `get_project_scoped_roots`, `browse_project_directory`, `preview_project_directory` (`scope_kind="source"`, `is_admin=is_admin_account(account)`).
  - Map `ProjectWorkspaceNotBoundError` → HTTP `403 {"error": "project_workspace_not_bound"}` while preserving `503 workspace_root_unconfigured` precedence.
  - Pass `is_admin` into `runner.submit_job` / `submit_batch` and redact job `rel_path` prefixes for non-admin callers.
  - Read-only Graph endpoints (`GET /graphify/subgraph`, `GET /graphify/graph`, `GET /graphify/search`): allow `kb_reader`, deny `doc_reader` with `403` when auth context is present.
- `codegraph.py`:
  - When auth context is present, allow `kb_reader` on read-only `GET /codegraph/data` & `GET /codegraph/status`, and deny `doc_reader` with `403` (keeping unauthenticated legacy tests intact when `PB_REQUIRE_REST_AUTH=false`).
- `sources.py`:
  - Enforce project-jailed `scope_kind="docs"` on `/workspace/roots`, `/workspace/browse`, `/workspace/scan-docs`, `/workspace/import-docs`, legacy `/folder-scan`, legacy `/ingest-folder`, and `/folders*`.
  - On `POST /sources/upload` & `POST /sources/upload-batch`:
    - Check `tenant_manager.get_project_workspace_binding(base_proj)`: if row exists and `strict_fixed_doc_folders == 1`, enforce `validate_fixed_folder_path` (`400 invalid_fixed_folder`) and `sync_folder_and_role` (`INV-UPL-01`, `INV-UPL-02`). Unregistered legacy projects bypass strict taxonomy validation so `test_dms_routes.py` stays green!
    - If `sync_uploads_to_disk == 1`, call `atomic_write_safe_file(...)` strictly inside `docs_rel_path`, returning `disk_synced`, `disk_rel_path`, `disk_sync_reason` without failing DB/KB upload when unbound (`INV-UPL-03`, `INV-UPL-04`).
- `doc_build.py` *(new)* + `api.py`:
  - Implement all 9 `/sources/doc-build/*` REST + SSE endpoints from spec §5.3 (reject `?token=` on `/stream`, require `docs:import_server` + `doc:write` for mutations, block `kb_reader` & `doc_reader` with `403`).
  - Include `doc_build.router` and invoke `get_doc_build_runner().recover_stale_doc_build_jobs()` at startup in `api.py`.
  - **Enforce project-scoped `membership_role` in `api.py`'s pure-ASGI `/mcp-http` & `/mcp` middleware (lines 791–841):** resolve `target_proj = arg_proj or req_project_id`, call `resolve_effective_mcp_tools_for_project(account, target_proj)`, permit `kb_reader`'s 12 read-only investigate/estimate tools (intersected with own `allowed_tools`), permit `doc_reader`'s Docs-only read tools, and reject write/sync/out-of-scope tools with `403` (`-32003`).
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/server/routes/graphify.py src/projectbrain/server/routes/codegraph.py src/projectbrain/server/routes/sources.py src/projectbrain/server/routes/doc_build.py src/projectbrain/server/api.py`

### Wave 4 — Frontend UI Integration (2 Concurrent Disjoint Slices)

#### `W-11`: `app.js`, `index.html`, `persona_nav.js`, `pm_team_workbench.js`
- `index.html` + `app.js`: Add Workspace Binding status badges, Admin **"Bind Workspace"** drawer, and 1-click **"Scaffold source/ + document/01..11"** button on `/app/workspace/projects` cards. Surface active project's membership role badge (`Lead` / `Member` / `KB Reader` / `Doc Reader`).
- `persona_nav.js`: Compute effective role/capabilities per active project from `account.project_memberships[activeProject]`. When active project is `kb_reader`, keep Docs (read-only), Copilot, and Graph Explorer (view-only, no Build) while hiding Sources write/import, Workflows, Team, and write/disk controls. When active project is `doc_reader`, hide CodeGraph, Sources, Workflows, Team, and write/import buttons (leaving Docs read-only + Copilot Docs-only).
- `pm_team_workbench.js`: Add **Project Memberships** control panel (`lead` | `member` | `kb_reader` | `doc_reader`, defaulting cross-project shares to `kb_reader`) wired to `/pm/team/projects/{pid}/memberships*`.
- **Verbatim Preservation:** Do NOT break `tests/test_iam_consolidation.py` (`'/app/iam': '/app/settings/iam'`, `'/app/auth': '/app/settings/iam'`, ``navigateTo(`/app/pm/team``, `replace: true`, `isLegacyIamRedirect`, zero `btnTabAuth`, zero `Identity RBAC (cũ)`, zero `/app/settings/iam` in `persona_nav.js`, zero CDN, zero inline `on*=`).
- **Verify:** `node --check src/projectbrain/server/static/app.js src/projectbrain/server/static/modules/persona_nav.js src/projectbrain/server/static/modules/pm_team_workbench.js`

#### `W-12`: `graph_builder.js`, `doc_server_picker.js`, `doc_hub.js`
- `graph_builder.js`: Load saved `master_project_sources` bindings (`GET /master/sources`) and add **1-click Rebuild (`delta` / `full`)** buttons per sub-source (`web-fe`, `api-be`, ...). Show helpful error state when `403 project_workspace_not_bound`.
- `doc_server_picker.js`: Integrate `doc_build_panel.js` Dry-Run 11-folder preview, Save Target checkbox/name, and async Live SSE build trigger.
- `doc_hub.js`:
  - Add 1-click **"Sync nhanh Tài liệu"** button right on `/app/docs` toolbar (when user has `docs:import_server` + `doc:write`; hidden for `doc_reader`).
  - Replace free-text folder input `#dhUpFolder` with **Fixed Taxonomy Folder Selector** (`<select>` for `/01-requirements`..`/11-general` + optional subfolder slug) bidirectionally synced with `#dhUpRole`.
  - Surface `disk_synced` / `disk_sync_reason` toast feedback after upload and hide write/import actions when active project membership is `doc_reader`.
- **Verify:** `node --check src/projectbrain/server/static/modules/graph_builder.js src/projectbrain/server/static/modules/doc_server_picker.js src/projectbrain/server/static/modules/doc_hub.js`

### Wave 5 — Testing & Regression (`W-13`)
- New suites (strictly using generic names `parent-program`, `child-alpha`, `child-beta`, `child-gamma`, `web-fe`, `api-be`):
  - `tests/test_ges_workspace_isolation.py`: `INV-JAIL-01..05` (`503` before `403`, unbound non-admin `403`, `../child-beta` `403`, symlink escape `403`, Admin browse/bind/scaffold `200`, zero parent/host path leak, `INV-UPL-01..04` strict fixed folder `400`, `folder_path ↔ doc_role` sync, unbound graceful `disk_synced: false`, atomic `O_NOFOLLOW` disk write & symlink overwrite block).
  - `tests/test_ges_project_memberships.py`: `INV-MEM-01..05` (cross-project Employee A `member` on `child-alpha` + `kb_reader` or `doc_reader` on `child-beta`: `kb_reader` allowed on read-only Graph Explorer + 12 MCP investigate/estimate tools via `POST /mcp-http` intersected with own `allowed_tools`, hard `403` on write/sync/workspace/team; `doc_reader` Docs-only with `403` on CodeGraph/topology/MCP code tools & all writes; home project preserved on `child-alpha`; `/auth/me` `project_memberships` map; legacy `allowed_projects` fallback `'member'`; PM foreign-project masking).
  - `tests/test_ges_unified_doc_build.py`: `INV-BLD-01..04` (saved `master_project_sources` build bindings + rebuild, `project_doc_build_targets` CRUD, dry-run 11-folder preview, async 5-phase Live SSE stream with `Last-Event-ID` replay, `?token=` rejection, `409` duplicate lock, cooperative cancel, stale crash recovery, DLP masking).
- Update non-admin fixtures in `tests/test_ges_ui_graph_builder.py` and `tests/test_doc_taxonomy_and_folders.py` to bind `workspace_rel_path` / `docs_rel_path` cleanly (no weakening of assertions!).
- Regression gate: run `test_ges_workspace_guard.py`, `test_ges_ui_graph_builder.py`, `test_doc_taxonomy_and_folders.py`, `test_dms_routes.py`, `test_doc_versioning_v2.py`, `test_security_dms_v2.py`, `test_iam_consolidation.py`, `test_ges_hierarchical_iam.py`, `test_ges_ui_cleanup.py`, plus all 3 new suites.
- Write `docs/reports/workspace_isolation_doc_build_test_report.json`.

### Wave 6 — 5-Axis Code Review & Rule 1 Security Audit (`W-14`)
- **LOCKED to `gemini-4-carbon` (`high`)** — NEVER route to OpenCode or Desktop.
- Audit `git diff`, path jailing (`O_NOFOLLOW`, symlink races, prefix leaks), `kb_reader` & `doc_reader` hard-clamping across REST and `/mcp-http` (`ai/mcp.py` + `api.py`), SSE `?token=` rejection, DLP masking, dual-dialect SQLite/PostgreSQL DDL parity, and confidentiality (zero real pilot/client names!).
- Produce `docs/reviews/workspace_isolation_doc_build_review.md` and `docs/security/workspace_isolation_doc_build_security_audit.md`.
