# Specification: Per-Project Workspace Isolation, Scoped Memberships & Unified Document Build

- **Feature ID:** `ges-project-workspace-isolation-and-unified-doc-build`
- **Branch:** `develop-ges`
- **Status:** Locked (User-Approved Architecture)
- **Database Compatibility:** Dual-dialect SQLite 3 & PostgreSQL 16 (`TEXT`, `INTEGER`, `BIGINT`, `?` placeholders, `gateway/db_tx.py` `atomic_txn()`)
- **Naming Convention:** Strictly generic identifiers (`parent-program`, `child-alpha`, `child-beta`, `child-gamma`, `web-fe`, `api-be`, `/srv/workspace/parent-program`). Never embed real pilot/client names in schema, code, specs, or tests.

---

## 1. Problem Statement & Goals

Project-Brain currently isolates **database records** per project (`pb_proj_<slug>_<hash8>` + branch schemas), and `graphify_engine/workspace_guard.py` prevents escapes outside global `PB_PROJECT_WORKSPACE_ROOT` / `PB_EXTRA_WORKSPACE_ROOTS`. However, four operational and security gaps remain for multi-project ODC workspaces (e.g., `/srv/workspace/parent-program/{child-alpha,child-beta,child-gamma}`):

1. **No per-project filesystem jail:** Any non-admin user holding `graph:build` or `docs:import_server` for `child-alpha` can currently browse and import sibling directories (`child-beta`, `child-gamma`) inside the same configured `PB_PROJECT_WORKSPACE_ROOT`.
2. **Flat account-level roles across projects:** `mcp_accounts.allowed_projects` grants the same account-level capabilities across every project listed. There is no way to grant Employee A full `member` access on `child-alpha` while restricting them to read-only `kb_reader` (CodeGraph + Docs + MCP investigate/estimate) or `doc_reader` (Docs-only) access on `child-beta`.
3. **Ephemeral build targets & fragmented document sync UX:** CodeGraph builds do not persist their `(workspace_root_id, workspace_rel_path, branch, default_mode)` binding on `master_project_sources`, and Document Hub lacks saved sync targets, 1-click rebuild/sync, and async 5-phase Live SSE document ingestion mirroring Graph Builder.
4. **Unconstrained upload folders & missing disk write-back:** `POST /sources/upload` and `POST /sources/upload-batch` still accept free-text `folder_path` values (including `/` or arbitrary non-taxonomy paths) and store files only inside the DB/KB blob store rather than syncing uploaded files safely into `<child>/document/<fixed-folder>/` on disk.

This spec closes all four gaps across four locked pillars while preserving full backward compatibility with existing tests and air-gapped Swiss-minimalist UI constraints.

---

## 2. Canonical Directory Topology & Terminology

On the server host inside `PB_PROJECT_WORKSPACE_ROOT` (e.g., `/srv/workspace/parent-program`):

```text
<PB_PROJECT_WORKSPACE_ROOT>/                 # e.g. /srv/workspace/parent-program (root_id='primary')
├── child-alpha/                             # workspace_rel_path = 'child-alpha'
│   ├── source/                              # source_rel_path    = 'child-alpha/source'
│   │   ├── web-fe/                          # saved on master_project_sources
│   │   └── api-be/                          # saved on master_project_sources
│   └── document/                            # docs_rel_path      = 'child-alpha/document'
│       ├── 01-requirements/
│       ├── 02-design/
│       ├── 03-architecture/
│       ├── 04-development/
│       ├── 05-testing-qa/
│       ├── 06-user-guide/
│       ├── 07-operations/
│       ├── 08-security-compliance/
│       ├── 09-project-management/
│       ├── 10-client-qa/
│       └── 11-general/
├── child-beta/
│   ├── source/
│   └── document/01-requirements..11-general/
└── child-gamma/
    ├── source/
    └── document/01-requirements..11-general/
```

- **Opaque Path Discipline:** APIs MUST NEVER expose raw host OS paths (`/srv/workspace/...`, Windows drive paths) to any client. All paths are represented as `(workspace_root_id, rel_path)`.
- **Jailed Relative Paths for Non-Admin:** When a non-admin (`lead`/`member`) browses `child-alpha` with `scope_kind="source"`, the root label is `source` (or `child-alpha`) and `rel_path=""` maps to `child-alpha/source`. Returned `rel_path` entries are relative to the jailed directory (e.g., `web-fe`), never exposing `child-alpha/source/web-fe` or parent directory names.
- **Canonical Root-Relative Storage:** Master DB tables (`master_projects`, `master_project_sources`, `project_doc_build_targets`, `graph_build_jobs`, `doc_build_jobs`) persist `workspace_rel_path` relative to the configured `workspace_root_id` (e.g., `child-alpha/source/web-fe`) so both Admin and jailed non-admin rebuilds resolve identically. Responses to non-admin callers MUST strip the project/scope prefix before returning.

---

## 3. Formal Invariants

### Pillar 1 — Strict Per-Project Workspace Jailing (`INV-JAIL-01..05`)

- **`INV-JAIL-01` (Precedence: 503 before 403):** Every workspace endpoint MUST check global `get_allowed_workspace_roots()` first. If `PB_PROJECT_WORKSPACE_ROOT` is unconfigured or invalid, fail closed with HTTP `503 {"error": "workspace_root_unconfigured"}` **before** checking per-project workspace binding (`403`).
- **`INV-JAIL-02` (Fail-Closed Unbound Non-Admin):** For non-admin callers (`is_admin=False`), if `master_projects` has no row for `project_id` or `workspace_rel_path` is `NULL`/empty (or equals `""`, `"."`, `".."`), `get_project_scoped_roots()` and `resolve_project_safe_dir()` MUST raise `ProjectWorkspaceNotBoundError` mapped to HTTP `403 {"error": "project_workspace_not_bound"}`. NEVER fall back to `PB_PROJECT_WORKSPACE_ROOT` or any parent folder.
- **`INV-JAIL-03` (Single Jailed Root & Traversal Rejection):** A non-admin bound to `child-alpha` receives **at most one** `WorkspaceRoot` scoped by `scope_kind`:
  - `scope_kind="source"` → `source_rel_path` (if set, validated inside `workspace_rel_path`) else `workspace_rel_path`
  - `scope_kind="docs"` → `docs_rel_path` (if set, validated inside `workspace_rel_path`) else `workspace_rel_path`
  - `scope_kind="any"` → `workspace_rel_path`
  Any `../child-beta`, sibling name, alternate `root_id`, control character, Windows drive prefix, blocked hidden dotdir, or symlink segment escaping the jailed directory MUST return HTTP `403` (`path_outside_root`, `symlink_escape_blocked`, or `unknown_root` mapped as `403`/`400` per route — specifically `403` for any cross-project/escape attempt).
- **`INV-JAIL-04` (Admin Discovery & Binding Privilege):** Verified `admin` callers (`is_admin=True`) retain full access to all configured `PB_PROJECT_WORKSPACE_ROOT` / `PB_EXTRA_WORKSPACE_ROOTS` on `/app/workspace/projects` and workspace APIs so Admin can browse `parent-program/`, bind `child-alpha`/`child-beta`/`child-gamma`, and 1-click scaffold `source/` + `document/01..11`. Non-admin callers receive HTTP `403` on binding mutations (`PATCH /master/projects/{project_id}`) and workspace scaffolding (`POST /master/projects/{project_id}/scaffold-workspace`).
- **`INV-JAIL-05` (Zero Cross-Project Prefix Leak):** No non-admin response from `/graphify/workspace-*`, `/graphify/build-jobs*`, `/sources/workspace/*`, `/sources/folder-scan`, `/sources/ingest-folder`, `/sources/doc-build/*`, or `/sources/upload*` may contain the parent program path, sibling project names, or absolute host paths.

### Pillar 2 — Multi-Project Scoped Membership: `lead`, `member`, `kb_reader`, `doc_reader` (`INV-MEM-01..05`)

- **`INV-MEM-01` (4 Explicit Membership Roles):** `project_memberships.membership_role` accepts strictly `'lead' | 'member' | 'kb_reader' | 'doc_reader'`. Primary key / uniqueness is `(username, project_id)`.
- **`INV-MEM-02` (Per-Project Capability & MCP Tool Resolution):** `resolve_effective_capabilities_for_project(account, project_id)` computes `(effective_role, effective_caps, membership_role)` and `resolve_effective_mcp_tools_for_project(account, project_id)` computes the effective MCP tool allowlist for `/mcp-http`, `/mcp`, and `ai/mcp.py`:
  - Global `admin`: retains global admin role, capabilities, and tools (still subject to `INV-UPL-04` disk jail on upload writes).
  - `'lead'` (Sub-project Leader owning `child-X`): grants full project team/source/doc capabilities within `project_id` (including `doc:read`, `doc:read_approved`, `doc:write`, `docs:import_server`, `docs:manage_folders`, `graph:build`, `copilot:ask`, plus preset/custom caps), capped below global admin (`admin:*`, `portal:only`, `gateway:*` excluded). Still strictly jailed to `project_id`'s `workspace_rel_path`!
  - `'member'` (Core member of `child-X`): inherits the account's `role_preset` + custom overrides + account `allowed_tools` within `project_id` (identical to existing single-role behavior).
  - `'kb_reader'` *(RECOMMENDED DEFAULT for cross-project sharing to devs — Read-Only Knowledge + Source + MCP)*:
    - **ALLOWED capabilities & views:** `doc:read`, `doc:read_approved`, `copilot:ask`, AND read-only Graph Explorer (`/app/graph/explorer`, `GET /graphify/subgraph`, `GET /graphify/graph`, `GET /graphify/search`, `GET /codegraph/data` with Build button hidden!).
    - **ALLOWED MCP tools (strictly intersected with the user's own `allowed_tools` so `ba`/`qc` never escalate!):**
      `projectbrain_list_sources`, `projectbrain_query`, `projectbrain_query_codegraph`, `projectbrain_query_graphify`, `projectbrain_hybrid_query`, `projectbrain_cross_source_impact`, `projectbrain_trace_code_and_docs`, `projectbrain_discover_documents`, `projectbrain_get_document_content`, `projectbrain_get_project_pitfalls`, `projectbrain_query_learned_rules`, `projectbrain_database_topology`.
      This lets cross-project devs run `/pb-investigate` and `/pb-estimate` cleanly against `child-beta` from their local machine!
    - **DENIED (`403` + hidden in UI):** ALL write/admin/server-disk actions on `child-X`: `graph:build`, `docs:import_server`, `docs:manage_folders`, `doc:write`, `doc:approve`, `workflow:*`, `iam:manage_team`, `/graphify/workspace/*`, `POST /graphify/build-jobs`, `/sources/workspace/*`, `/sources/folder-scan`, `/sources/ingest-folder`, `/sources/doc-build/*` mutations, `/sources/folders*` mutations, `/pm/team/*`, `projectbrain_sync_graphify`, `projectbrain_sync_codegraph`, `projectbrain_upload_document`, `projectbrain_push_processed_document`, `projectbrain_ingest_docs_folder`, `projectbrain_store`, `projectbrain_delete`, `projectbrain_register_source`, `projectbrain_promote_branch_graph`, etc.
  - `'doc_reader'` (Cross-project Docs-Only Read-Only):
    - **ALLOWED capabilities & views:** ONLY `doc:read`, `doc:read_approved`, `copilot:ask` (Docs-only scope; hides CodeGraph/Source Explorer AND server disk!).
    - **ALLOWED MCP tools (intersected with user's own `allowed_tools`):** `projectbrain_discover_documents`, `projectbrain_get_document_content`, `projectbrain_query` (Docs-only).
    - **DENIED (`403` + hidden in UI):** CodeGraph/Graphify read & build routes (`GET /graphify/subgraph`, `GET /graphify/graph`, `GET /graphify/search`, `GET /codegraph/data`), CodeGraph/topology/trace/impact MCP tools, AND all write/admin/server-disk/workflow/team actions!
- **`INV-MEM-03` (Home-Project Preservation):** Holding `kb_reader` or `doc_reader` on `child-beta` MUST NEVER degrade or alter the user's `member` or `lead` permissions on their home project `child-alpha` (nor vice versa).
- **`INV-MEM-04` (Backward Compatibility & Sync):** Any legacy `mcp_accounts.allowed_projects` entry lacking an explicit `project_memberships` row behaves as `'member'`. Granting or revoking a `project_memberships` row keeps `mcp_accounts.allowed_projects` synchronized (preserving existing `allowed_projects` invariants and preventing PMs from viewing or mutating foreign projects). `GET /auth/me`, `POST /auth/login`, and `GET /auth/verify` emit `account.project_memberships: Dict[str, str]` mapping each permitted `project_id` → `'lead' | 'member' | 'kb_reader' | 'doc_reader'`.
- **`INV-MEM-05` (Non-Escalation & Foreign-Project Masking):** A PM or project `lead` may only list/grant/revoke memberships for projects inside their own managed scope (`admin` for all; PM/`lead` only for projects where they manage users). A PM reading `GET /pm/team/users` MUST NOT see foreign project IDs in `allowed_projects` or `project_memberships`. Intersecting `kb_reader` / `doc_reader` MCP allowlists with the account's own `allowed_tools` guarantees a `ba` or `qc` never gains dev codegraph tools via cross-project sharing.

### Pillar 3 — Saved Build Bindings & Unified Live SSE Document Build (`INV-BLD-01..04`)

- **`INV-BLD-01` (Persistent Code Source Build Bindings):** Every successful `POST /graphify/build-jobs` submission/completion persists `(workspace_root_id, workspace_rel_path, branch, default_mode, auto_split_docs, auto_link_sources, last_job_id, last_built_at)` on `master_project_sources` (canonical root-relative path; redacted on non-admin read). Enables 1-click **Rebuild / Incremental Sync** from `/app/graph/explorer` and `/app/workspace/sources`.
- **`INV-BLD-02` (Saved Doc Build Targets):** `project_doc_build_targets` persists reusable document sync targets per `(project_id, workspace_root_id, workspace_rel_path, branch, folder_mode, selected_groups_json)` plus last sync summary (`last_synced_at`, `last_file_count`, `last_summary_json`). All target mutations require `docs:import_server` + `doc:write` within `project_id` and validate paths via `resolve_project_safe_dir(..., scope_kind="docs")`.
- **`INV-BLD-03` (5-Phase Async Live SSE Lifecycle & Security):** `doc_build_jobs` mirrors `graph_build_jobs`:
  - Phases: `queued` → `scanning` → `classifying` → `parsing` → `indexing` → terminal (`done` | `failed` | `cancelled`).
  - Duplicate active lock on `(project_id, target_key, branch)` returning HTTP `409 build_lock_conflict`.
  - Concurrency cap via `PB_MAX_CONCURRENT_DOC_BUILDS` (default `2`, clamped `1..8`).
  - SSE endpoint `/sources/doc-build/jobs/{job_id}/stream`: header/cookie auth only (MUST reject `?token=` query params with `401`/`403`), monotonic integer `seq`, 500-event ring buffer, `Last-Event-ID` replay, 15s `: keepalive`, DLP masking via `gateway.dlp.mask_text`, host OS path redaction, cooperative cancellation, and startup crash recovery `recover_stale_doc_build_jobs()`.
- **`INV-BLD-04` (Dry-Run Preview by 11 Fixed Taxonomy Folders):** `POST /sources/doc-build/preview` executes a fail-closed read-only scan returning counts and sample entries grouped strictly by the 11 canonical taxonomy groups (`01-requirements`..`11-general`) with SHA-256 `new` / `modified` / `unchanged` status and zero OS path leakage.

### Pillar 4 — Strict Fixed Taxonomy Folder Upload & Direct Disk Sync (`INV-UPL-01..04`)

- **`INV-UPL-01` (Strict Fixed Taxonomy Enforcement):** When `master_projects` has a row for `project_id` with `strict_fixed_doc_folders == 1`, `POST /sources/upload` and `POST /sources/upload-batch` MUST validate `folder_path` using `doc_taxonomy.validate_fixed_folder_path(folder_path, strict=True)`:
  - Accepted: `/01-requirements` .. `/11-general` or any safe nested subfolder beneath them (e.g., `/03-architecture/api`).
  - Rejected with HTTP `400 {"error": "invalid_fixed_folder"}`: `/`, `/docs`, `/specs/auth`, `/finance`, traversal `..`, BiDi/zero-width chars, NFKC lookalike dots, or unknown root folders.
  - Legacy Compatibility Rule: Projects with **no row** in `master_projects` (unregistered legacy unit tests such as `proj_batch` in `test_dms_routes.py`) treat `strict_fixed_doc_folders` as `0` until registered in `master_projects`. Registered projects default to `strict_fixed_doc_folders = 1` (Admin may explicitly set `0` via `PATCH /master/projects/{project_id}` only for legacy migration).
- **`INV-UPL-02` (Bidirectional `folder_path ↔ doc_role` Auto-Sync):**
  - On backend upload (when `strict_fixed_doc_folders == 1`): if `folder_path` is empty/`/` and a non-`general` `doc_role` is provided, derive `folder_path = f"/{resolve_doc_group(doc_role)}"`. If `folder_path` is a valid fixed taxonomy path and `doc_role` is omitted or `'general'`, assign the group's primary canonical role (or keep `'general'` for `/11-general`). If both are explicitly supplied and belong to different groups, align cleanly per precedence rule: explicit `folder_path` wins for storage location while logging `doc_role_aligned: true` (or returning `doc_group` matching the folder!).
  - On frontend (`doc_hub.js`): replace free-text folder input with a **Fixed Taxonomy Folder Selector** dropdown (+ optional nested subfolder slug input) that stays bidirectionally synced with `doc_role`.
- **`INV-UPL-03` (Graceful Unbound Upload Fallback):** When `sync_uploads_to_disk == 1`, if `PB_PROJECT_WORKSPACE_ROOT` is unconfigured or the project has no bound `docs_rel_path`/`workspace_rel_path`, uploads MUST STILL succeed in DB/KB and return `disk_synced: false` with `disk_sync_reason: "project_workspace_not_bound" | "workspace_root_unconfigured"`.
- **`INV-UPL-04` (Atomic Symlink-Safe Disk Write Jail):** When `sync_uploads_to_disk == 1` AND the project workspace is bound, BOTH non-admin AND admin uploads MUST write strictly inside that project's bound `docs_rel_path` (`resolve_project_safe_dir(..., is_admin=False, scope_kind="docs")`):
  - Validate fixed folder segments (first segment in `ALL_DOC_GROUP_IDS`, zero `..`, dotdirs, or sensitive patterns).
  - Create intermediate folders segment-by-segment checking `is_symlink()` at every level.
  - Sanitize filename (`Path(name).name`, reject empty/`.`/`..`/control/BiDi chars, reject `is_sensitive_filename()` matches such as `.env`, `*.sqlite`, `id_rsa`, reject Windows reserved names).
  - Write to a sibling temp file opened with `os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW` (mode `0o640`), `fsync`, close, verify destination is not a symlink via `lstat`, then `os.replace()`. If destination is a symlink, abort with HTTP `403 symlink_escape_blocked` (do not overwrite!).
  - Return `disk_synced: true`, `disk_rel_path: "<fixed_folder>/<safe_filename>"` (never an absolute OS path).

---

## 4. Database Schema (Dual-Dialect SQLite 3 & PostgreSQL 16)

All new Master DB tables MUST be registered in `src/projectbrain/core/db.py` `_MASTER_ONLY_TABLES`, added to `src/projectbrain/core/tenant_manager.py` `_MASTER_CATALOG_STATEMENTS`, and documented in `src/projectbrain/migrations/020_workspace_isolation_and_doc_build.sql`.

### 4.1 `master_projects` Extension (Idempotent `ALTER TABLE`)

| Column | SQLite & PG Type | Default | Description |
| --- | --- | --- | --- |
| `parent_program` | `TEXT` | `NULL` | Logical parent program grouping (e.g. `parent-program`) |
| `workspace_root_id` | `TEXT` | `'primary'` | Opaque root alias from `workspace_guard` |
| `workspace_rel_path` | `TEXT` | `NULL` | Project root relative to `workspace_root_id` (e.g. `child-alpha`) |
| `source_rel_path` | `TEXT` | `NULL` | Code sources dir relative to root (e.g. `child-alpha/source`) |
| `docs_rel_path` | `TEXT` | `NULL` | Documents dir relative to root (e.g. `child-alpha/document`) |
| `strict_fixed_doc_folders` | `INTEGER` | `1` | `1` = enforce `/01-requirements`..`/11-general` on uploads |
| `sync_uploads_to_disk` | `INTEGER` | `1` | `1` = atomically write uploads into bound `docs_rel_path` |

### 4.2 `master_project_sources` Extension (Idempotent `ALTER TABLE`)

> Note: Existing table name in repository is **`master_project_sources`** (not `master_sources`).

| Column | SQLite & PG Type | Default | Description |
| --- | --- | --- | --- |
| `workspace_root_id` | `TEXT` | `'primary'` | Saved opaque root alias |
| `workspace_rel_path` | `TEXT` | `NULL` | Saved canonical root-relative path (e.g. `child-alpha/source/web-fe`) |
| `default_mode` | `TEXT` | `'delta'` | `'full' \| 'delta' \| 'git_dirty'` |
| `auto_split_docs` | `INTEGER` | `1` | Remembered doc auto-split flag |
| `auto_link_sources` | `INTEGER` | `1` | Remembered cross-source auto-link flag |
| `last_job_id` | `TEXT` | `NULL` | Most recent `graph_build_jobs.job_id` |
| `last_built_at` | `BIGINT` | `NULL` | Epoch ms of last completed graph build |

*(Note: `root_branch` already exists on `master_project_sources` and stores the default branch.)*

### 4.3 `project_memberships` (Master DB)

```sql
CREATE TABLE IF NOT EXISTS project_memberships (
    username TEXT NOT NULL,
    project_id TEXT NOT NULL,
    membership_role TEXT NOT NULL DEFAULT 'member', -- 'lead' | 'member' | 'kb_reader' | 'doc_reader'
    granted_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY (username, project_id)
);

CREATE INDEX IF NOT EXISTS idx_proj_memberships_project
    ON project_memberships(project_id, membership_role);
CREATE INDEX IF NOT EXISTS idx_proj_memberships_user
    ON project_memberships(username);
```

### 4.4 `project_doc_build_targets` (Master DB)

```sql
CREATE TABLE IF NOT EXISTS project_doc_build_targets (
    target_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    workspace_root_id TEXT NOT NULL DEFAULT 'primary',
    workspace_rel_path TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    folder_mode TEXT NOT NULL DEFAULT 'taxonomy',   -- 'taxonomy' | 'preserve' | 'flat'
    selected_groups_json TEXT NOT NULL DEFAULT '[]',
    last_synced_at BIGINT,
    last_file_count INTEGER NOT NULL DEFAULT 0,
    last_summary_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pdbt_project_updated
    ON project_doc_build_targets(project_id, updated_at);
```

### 4.5 `doc_build_jobs` (Master DB)

```sql
CREATE TABLE IF NOT EXISTS doc_build_jobs (
    job_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    target_id TEXT,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    root_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    folder_mode TEXT NOT NULL DEFAULT 'taxonomy',
    selected_groups_json TEXT NOT NULL DEFAULT '[]',
    initial_status TEXT,
    status TEXT NOT NULL DEFAULT 'queued',          -- 'queued' | 'running' | 'cancelling' | 'cancelled' | 'done' | 'failed'
    phase TEXT NOT NULL DEFAULT 'queued',           -- 'queued' | 'scanning' | 'classifying' | 'parsing' | 'indexing' | 'done' | 'failed' | 'cancelled'
    progress_pct INTEGER NOT NULL DEFAULT 0,
    total_files INTEGER NOT NULL DEFAULT 0,
    processed_files INTEGER NOT NULL DEFAULT 0,
    current_file TEXT,
    imported_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    skipped_unchanged_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    skipped_symlinks INTEGER NOT NULL DEFAULT 0,
    skipped_sensitive INTEGER NOT NULL DEFAULT 0,
    folders_created_json TEXT NOT NULL DEFAULT '[]',
    group_summary_json TEXT NOT NULL DEFAULT '{}',
    error_code TEXT,
    error_detail TEXT,
    logs_tail_json TEXT NOT NULL DEFAULT '[]',
    requested_by TEXT NOT NULL,
    requested_role TEXT NOT NULL,
    requested_persona TEXT NOT NULL,
    cancel_requested_at BIGINT,
    cancel_requested_by TEXT,
    started_at BIGINT,
    finished_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dbj_project_created
    ON doc_build_jobs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_dbj_status_created
    ON doc_build_jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_dbj_lock_lookup
    ON doc_build_jobs(project_id, branch, status);
```

---

## 5. REST & SSE API Contracts

### 5.1 Master Project Workspace Binding (`routes/master_topology.py`)

| Method & Path | Auth | Behavior |
| --- | --- | --- |
| `GET /master/topology` | Existing | Extends each project object with `parent_program`, `workspace_root_id`, `workspace_rel_path`, `source_rel_path`, `docs_rel_path`, `strict_fixed_doc_folders`, `sync_uploads_to_disk`, `workspace_bound` (bool). Non-admin never sees raw OS paths. |
| `GET /master/projects/{project_id}/workspace-binding` | Auth member or Admin | Returns `{project_id, workspace_bound, workspace_root_id, strict_fixed_doc_folders, sync_uploads_to_disk, parent_program, has_source_dir, has_docs_dir}`. Non-admin omits `parent_program` and raw parent-relative prefixes. |
| `PATCH /master/projects/{project_id}` | **Admin only** | Validates non-empty relative subdirs via `resolve_safe_dir` (checking `source_rel_path`/`docs_rel_path` sit inside `workspace_rel_path`), rejects `""`, `"."`, `".."`, symlinks, escapes (`400`/`403`). Updates the 7 binding fields. |
| `POST /master/projects/{project_id}/scaffold-workspace` | **Admin only** | 1-click creates `<workspace_rel_path>/source/` + `<workspace_rel_path>/document/01-requirements..11-general/` safely on disk + virtual `project_doc_folders` rows. Never deletes files or follows symlinks. |

### 5.2 Multi-Project Memberships & MCP Enforcement (`routes/pm_team.py`, `routes/auth.py`, `server/api.py`, `ai/mcp.py`)

| Method & Path | Auth | Behavior |
| --- | --- | --- |
| `GET /auth/me`, `GET /auth/verify`, `POST /auth/login` | Authenticated | `account.project_memberships` map (`{project_id: "lead" \| "member" \| "kb_reader" \| "doc_reader"}`) merged with legacy `allowed_projects` entries defaulting to `"member"`. |
| `GET /pm/team/projects/{project_id}/memberships` | Admin or project PM/`lead` | Lists `{username, display_name, role_preset, membership_role, granted_by, updated_at}`. Blocks `kb_reader` & `doc_reader` (`403`). |
| `PUT /pm/team/projects/{project_id}/memberships/{username}` | Admin or project PM/`lead` | Body: `{"membership_role": "lead" \| "member" \| "kb_reader" \| "doc_reader"}` (UI defaults cross-project share picker to `kb_reader`). Upserts row, syncs `mcp_accounts.allowed_projects`, audits event. Blocks PMs outside `project_id` and blocks promoting `admin` accounts (`403`). |
| `DELETE /pm/team/projects/{project_id}/memberships/{username}` | Admin or project PM/`lead` | Deletes row, removes `project_id` from `allowed_projects`, audits event. |
| `POST /mcp-http` & `/mcp` (`tools/call`) | Bearer/PAT | Pure-ASGI middleware in `server/api.py` + defense-in-depth checks in `ai/mcp.py` (`_check_mcp_auth_context`, `_check_mcp_write_rbac`) enforce `resolve_effective_mcp_tools_for_project(account, target_proj)`: `kb_reader` runs the 12 read-only investigate/estimate tools (intersected with own `allowed_tools`) and receives `403` (`-32003`) on write/sync/admin tools; `doc_reader` runs Docs-only read tools and receives `403` on CodeGraph/topology/trace/impact and all write tools. |

### 5.3 Unified Document Build & Live SSE (`routes/doc_build.py`)

| Method & Path | Auth / Capability | Behavior |
| --- | --- | --- |
| `GET /sources/doc-build/targets?project_id=` | `doc:read` or `docs:import_server` | Lists saved `project_doc_build_targets` (prefix-redacted for non-admin!). |
| `POST /sources/doc-build/targets` | `docs:import_server` + `doc:write` | Saves/updates a reusable target after `resolve_project_safe_dir(..., scope_kind="docs")`. |
| `DELETE /sources/doc-build/targets/{target_id}?project_id=` | `docs:import_server` + `doc:write` | Deletes target row only (never deletes files or docs). |
| `POST /sources/doc-build/preview` | `docs:import_server` | Dry-run preview grouped by the 11 Fixed Taxonomy Folders (`groups[]`, `new_count`, `modified_count`, `unchanged_count`, `sample_files`, `skipped_symlinks`, `skipped_sensitive`). |
| `POST /sources/doc-build/jobs` (`202`) | `docs:import_server` + `doc:write` | Submits async job either from `target_id` or explicit `(root_id, rel_path, branch, folder_mode, selected_groups)`. Enforces lock (`409`) and jailed scope (`503` then `403`). |
| `GET /sources/doc-build/jobs?project_id=` | `docs:import_server` or `doc:write` or `admin` | Lists doc build jobs (prefix-redacted for non-admin). Explicitly denies `kb_reader` & `doc_reader` with `403`. |
| `GET /sources/doc-build/jobs/{job_id}` | `docs:import_server` or `doc:write` (in job's project) | Returns full job snapshot (prefix-redacted for non-admin, DLP-masked logs). |
| `GET /sources/doc-build/jobs/{job_id}/stream` | Same (header/cookie auth only; rejects `?token=`) | SSE stream with `id: <seq>`, events `snapshot \| phase \| progress \| log \| done \| failed \| cancelled`, `Last-Event-ID` replay, 15s `: keepalive`. |
| `POST /sources/doc-build/jobs/{job_id}/cancel` | `docs:import_server` + `doc:write` | Cooperative cancel (`409` if already terminal). |

### 5.4 Upload Strict Taxonomy & Disk Sync (`routes/sources.py`)

- `POST /sources/upload` response adds:
  ```json
  {
    "folder_path": "/03-architecture",
    "doc_group": "03-architecture",
    "doc_role_aligned": false,
    "disk_synced": true,
    "disk_rel_path": "03-architecture/api-spec.md",
    "disk_sync_reason": null
  }
  ```
- `POST /sources/upload-batch` response adds:
  ```json
  {
    "disk_synced_count": 3,
    "disk_sync_skipped_count": 0,
    "disk_sync_reason": null
  }
  ```
  and per-file `disk_synced` / `disk_rel_path` fields inside `uploaded[]`.

### 5.5 Source Build Bindings (`routes/project_sources.py` & `routes/graphify.py`)

- `GET /master/sources?project_id=` includes `workspace_root_id`, `workspace_rel_path` (redacted for non-admin if outside jailed prefix), `default_mode`, `auto_split_docs`, `auto_link_sources`, `last_job_id`, `last_built_at`.
- `POST /graphify/build-jobs` accepts optional `target_update: true` (default `true`) and persists build binding metadata on `master_project_sources` automatically.

---

## 6. UI / UX Requirements (Air-Gapped, Zero CDN, Zero Inline Handlers, No Animations)

1. **Admin Workspace Binding Panel (`/app/workspace/projects` in `app.js` + `index.html`):**
   - Each project card displays Workspace Binding badge (`Bound` / `Unbound`), `strict_fixed_doc_folders`, and `sync_uploads_to_disk` indicators.
   - Admin sees **"Bind Workspace"** modal/inline drawer (uses existing opaque root browser) and 1-click **"Scaffold source/ + document/01..11"** button.
2. **Project Switcher & Dynamic Sidebar (`persona_nav.js` + `app.js`):**
   - Show membership badge (`Lead` / `Member` / `KB Reader` / `Doc Reader`) in project switcher / context pill using `account.project_memberships`.
   - When switching to a project where membership is **`kb_reader`**: keep Docs (read-only), Copilot, and Graph Explorer (**view-only**, hiding Build / Rebuild buttons), while hiding Sources write/import, Workflows, Team, and all write/server-disk controls.
   - When switching to a project where membership is **`doc_reader`**: dynamically hide CodeGraph, Sources, Workflows, Team, and write/import buttons, leaving only Docs (read-only) & Copilot (Docs-only).
3. **Cross-Project Membership UI (`/app/pm/team` in `pm_team_workbench.js`):**
   - Panel / modal section for **Project Memberships** allowing Admin (or PM/`lead` on their project) to grant/change/revoke `'lead' | 'member' | 'kb_reader' | 'doc_reader'` across users for the active project, defaulting new cross-project shares to **`kb_reader`** (recommended for devs using `/pb-investigate` & `/pb-estimate`).
4. **1-Click Rebuild CodeGraph (`graph_builder.js`):**
   - Load saved `master_project_sources` bindings (`GET /master/sources`) and render **1-click Rebuild** (`delta` / `full`) buttons per source right inside the Graph Builder history/panel & explorer toolbar.
5. **Unified Build Document UX & Fixed Folder Upload (`doc_build_panel.js` + `doc_hub.js` + `doc_server_picker.js`):**
   - Add 1-click **"Sync nhanh Tài liệu"** button right on `/app/docs` toolbar (when user has `docs:import_server` + `doc:write` and a saved target exists; otherwise opens the Build/Sync modal).
   - Dry-Run preview grouped by the 11 Fixed Taxonomy Folders + 5-phase Live SSE progress bar (`scanning → classifying → parsing → indexing → done`) with cancel & reconnect.
   - Replace free-text folder input in `doc_hub.js` upload modal with **Fixed Taxonomy Folder Selector** (`<select>` for `/01-requirements`..`/11-general` + optional subfolder slug) bidirectionally synced with `doc_role`. Show `disk_synced` / `disk_sync_reason` toast after upload.
6. **Preservation Constraints (`tests/test_iam_consolidation.py`):**
   - Zero `btnTabAuth`, zero `Identity RBAC (cũ)`, zero `/app/settings/iam` in `persona_nav.js` / `help_guide.js`.
   - Preserve verbatim `'/app/iam': '/app/settings/iam'`, `'/app/auth': '/app/settings/iam'`, ``navigateTo(`/app/pm/team``, `replace: true`, `isLegacyIamRedirect` in `app.js`.
   - Zero CDN URLs, zero inline `on*=` attributes, zero CSS pulse/fade animations.

---

## 7. Existing-Test Compatibility Strategy

| Existing Test Suite | Conflict Risk | Mitigation |
| --- | --- | --- |
| `tests/test_ges_workspace_guard.py` | Calls `resolve_safe_dir` / `browse_directory` directly without project binding | Keep all existing `workspace_guard.py` function signatures & semantics untouched; add new `*_project_*` functions alongside them. |
| `tests/test_ges_ui_graph_builder.py` | Calls `/graphify/workspace-*` and `/build-jobs` as `pm`/`tech_lead` without binding `workspace_rel_path`; asserts `503` when `PB_PROJECT_WORKSPACE_ROOT` is unset | Enforce `503` before `403` (`INV-JAIL-01`). Update non-admin fixtures in `W-13` to bind `workspace_rel_path` to project subdirs AND add explicit `403 project_workspace_not_bound` + `../child-beta` tests. |
| `tests/test_doc_taxonomy_and_folders.py` | Calls `/sources/workspace/*` and `/sources/folders/scaffold` as `ba`/`pm`/`qc` without binding | Keep `admin` working unbound (`200`). Update non-admin fixtures in `W-13` to bind `workspace_rel_path`/`docs_rel_path` AND add fail-closed `403` tests. |
| `tests/test_dms_routes.py` & `tests/test_doc_versioning_v2.py` | Uploads to `/specs/auth`, `/finance`, `/docs`, `/specs/core`, `/imports` on unregistered projects | Enforce `strict_fixed_doc_folders` when a `master_projects` row exists with `strict_fixed_doc_folders == 1`. Legacy unregistered projects (no `master_projects` row) bypass strict taxonomy validation so zero legacy upload tests break. |
| `tests/test_ges_hierarchical_iam.py` | Asserts `allowed_projects` masking for PMs on shared developers | Keep `mcp_accounts.allowed_projects` synced with `project_memberships`, default legacy entries without rows to `'member'`, and mask foreign project IDs from both `allowed_projects` and `project_memberships` for non-admin PMs. |
| `tests/test_iam_consolidation.py` | Static string checks across `index.html`, `persona_nav.js`, `app.js`, `help_guide.js`, `audit_console.js` | Preserve every locked string verbatim; verify via pytest in `W-13`. |
