# Feature Specification: GES 11-Group Document Taxonomy, Dual Folder Tree, Server Document Picker & IAM Consolidation

- **Feature ID:** `ges-doc-taxonomy-and-iam-consolidation`
- **Repository:** `Project-Brain` (branch `develop-ges`)
- **Stage:** Stage 1 Spec (`D-01`)
- **Status:** Locked / Ready for Implementation

---

## 1. Executive Summary & Existing Codebase Findings

### 1.1 Goals
1. **Track A — Document Taxonomy, Virtual + Physical Folder Tree & Server Document Picker:**
   - Replace the flat 11-item `DOC_ROLES` list with a standardized **11-group SDLC/ODC Document Taxonomy** covering **36 canonical `doc_role` codes** (plus the `spec` legacy alias mapped to `03-architecture`, preserving 100% backwards compatibility with all 11 existing roles).
   - Provide **dual folder tree scaffolding**: persistent virtual folders in the Document Hub DB (`project_doc_folders`) so empty folders appear in `/app/docs`, plus optional physical directory scaffolding on server disk strictly bounded by `workspace_guard.py`.
   - Replace raw text path entry in `doc_hub.js` with a **2-column Server Folder & Document Picker modal** (`doc_server_picker.js` / `.css`) backed by fail-closed `workspace_guard.py` APIs (`/sources/workspace/*`), with selective picking, auto-classification, batch/per-file overrides, folder routing modes, and idempotent SHA-256 sync.
   - Add `doc_group` and `folder_prefix` subtree filtering across `/sources/documents`, `/dms/discover`, `/app/docs`, and Copilot Document Scope Picker (`doc_scope_picker.js`).
   - Seed `docs:import_server` and `docs:manage_folders` capabilities for `admin`, `pm`, `tech_lead`, `ba`, `qc`.
2. **Track B — IAM Consolidation:**
   - Retire the duplicate `Identity RBAC (cũ)` sidebar entry (`/app/settings/iam`, `btnTabAuth`) while keeping an automatic SPA redirect `/app/settings/iam` → `/app/pm/team` and keeping server HTML serving (`200`) + backend `/auth/accounts*` and `/auth/settings` APIs intact.
   - Make **`Đội ngũ & Phân quyền` (`/app/pm/team`)** the single User & RBAC Management Console: Admin-only Role Preset CRUD (backed by existing `/admin/gateway/roles*`), legacy `client` visibility via `legacy_roles`, and **Per-User Custom Capability Overrides** inside BOTH Create User and Edit User drawers with strict PM non-escalation enforcement.
   - Relocate **`Global Auth & Security Policy`** (`allow_registration`, `default_signup_role`, `session_ttl_hours`, `require_rest_auth` via `GET/PUT /auth/settings`) into an Admin-only `policy` tab inside **`Bảo mật & Audit` (`/app/admin/audit` — `audit_console.js`)**.

### 1.2 Verified Existing Codebase Findings
| Area | Finding | Impact on Design |
| --- | --- | --- |
| **Migrations** | No top-level `migrations/` directory exists. Project-Brain uses inline idempotent dual-dialect DDL in `core/db.py` (`ensure_doc_versioning_tables()`), `core/tenant_manager.py` (`_TENANT_COMMON_STATEMENTS` / `_ROOT_ONLY_STATEMENTS`), and `gateway/schema.py` (Master DB). | Add `project_doc_folders` inside `core/db.py` + `core/tenant_manager.py` (`_TENANT_COMMON_STATEMENTS`) using strict SQLite + PostgreSQL 16 syntax (`TEXT`/`INTEGER`/`BIGINT`, `?` placeholders). Do not add a dead `migrations/` folder. |
| **`document_versions` schema** | `document_versions` already has `doc_role TEXT DEFAULT 'general'` and `folder_path TEXT DEFAULT '/'`. It has a complex rebuild migration (`document_versions__v2_rebuild`) in `tenant_manager.py`. | **Do NOT alter `document_versions`.** Derive `doc_group` deterministically via `doc_taxonomy.resolve_doc_group(doc_role)` (O(1) dict lookup) and enrich API responses + filter `doc_group` by expanding to matching `doc_role` codes (including `spec` alias). |
| **Legacy folder routes** | Existing routes in `sources.py` are `POST /sources/folder-scan` and `POST /sources/ingest-folder` (not `/scan-folder`/`/import-folder`). `tests/test_dms_routes.py:1240-1320` tests them against `tmp_path` without setting `PB_PROJECT_WORKSPACE_ROOT` and asserts static strings inside `doc_hub.js`. | Add new fail-closed `/sources/workspace/*` and `/sources/folders*` endpoints. Harden `/sources/folder-scan` and `/sources/ingest-folder` to enforce `docs:import_server` + fail-closed `workspace_guard.py` allowlist. Update `tests/test_dms_routes.py` fixture to set `PB_PROJECT_WORKSPACE_ROOT=str(tmp_path)` and assert new picker wiring. |
| **Workspace guard** | `src/projectbrain/graphify_engine/workspace_guard.py` already provides dynamic `.env` loading (`PB_PROJECT_WORKSPACE_ROOT`, `PB_EXTRA_WORKSPACE_ROOTS`), fail-closed `resolve_safe_dir()`, `is_sensitive_filename()`, `ALL_IGNORED_DIRS`, `_BLOCKED_DIRECT_SEGMENTS`, and `_is_forbidden_system_path()`. `graphify.py:1710-1837` maps `WorkspaceRootUnconfiguredError → 503` and `WorkspacePathError → 400/403`. | Reuse `workspace_guard.py` without modifying it. Mirror `graphify.py`'s error envelope `{error, message}` and HTTP status codes (`503`, `403`, `400`). |
| **Role catalog & custom capabilities** | `role_catalog.py`, `pm_team.py`, and `pm_team_workbench.js` already persist per-user custom capabilities into `account_persona_profiles.capabilities_json` and `mcp_accounts.allowed_tools` inside `atomic_txn()`. `pm_team.py` already accepts `custom_capabilities` and `reset_capabilities_to_role`. **Gaps found:** (1) `role_catalog.set_user_custom_permissions()` blocks `ADMIN_ONLY_PERMISSION_IDS` for PMs, but does NOT block PMs from granting non-admin capabilities they personally lack; (2) `pm_team_workbench.js` Create User drawer omits `custom_capabilities` UI; (3) `pm_team_workbench.js` lacks Admin Role Preset CRUD (currently only in `admin_gateway_console.js` via `/admin/gateway/roles*`). | Close all 3 gaps directly. Pass `actor_capabilities` from `pm_team.py` into `role_catalog.set_user_custom_permissions()`. Add capability toggle matrix in Create/Edit User drawers and Admin Role Preset CRUD wired to existing `/admin/gateway/roles*`. |
| **Existing test assertions** | `tests/test_ges_role_catalog.py:92` asserts `role["capabilities"] == list(ODC_ROLE_PRESETS[name].capabilities)`. `tests/test_ges_hierarchical_iam.py:1011` asserts `len(presets) == 10` on `GET /pm/team/presets`. `tests/test_ui_routing.py:32` asserts `GET /app/settings/iam` returns `200 text/html`. | Keep `default_roles_seed.json`, `presets.py`, `role_catalog._SEED_CAPABILITY_UPGRADES`, and `auth.py:PERSONA_CAPABILITIES` strictly synchronized. Keep `presets` in `GET /pm/team/presets` at 10 DB-seeded roles; return legacy `client` under `legacy_roles` for admins. Keep FastAPI serving `index.html` for `/app/settings/iam` and redirect client-side in `app.js`. |
| **Code count correction** | The 11 requested groups list **36 canonical `doc_role` codes** (5+4+4+3+4+4+3+2+3+3+1) plus the `spec` legacy alias = **37 accepted values**. (Earlier draft wording said "27" as a shorthand.) | Document and implement all 36 canonical codes + `spec` alias accurately so every requested SDLC/ODC type and all 11 legacy roles work identically. |

---

## 2. Track A — Document Taxonomy (`doc_taxonomy.py`)

New pure module: `src/projectbrain/graphify_engine/doc_taxonomy.py`.

### 2.1 Canonical 11-Group / 36-Type Catalog (+ `spec` Legacy Alias)
| # | `doc_group` | Default Folder | Display Name (EN / VI) | Canonical `doc_role` Codes | Legacy Aliases |
| --- | --- | --- | --- | --- | --- |
| 1 | `01-requirements` | `/01-requirements` | Requirements / Yêu cầu nghiệp vụ | `brd`, `prd`, `srs`, `user_story`, `change_request` | — |
| 2 | `02-design` | `/02-design` | Design / Thiết kế | `ui_ux_design`, `screen_spec`, `system_design`, `db_design` | — |
| 3 | `03-architecture` | `/03-architecture` | Architecture / Kiến trúc | `architecture`, `adr`, `api_contract`, `tech_spec` | `spec` → `03-architecture` (canonical group) |
| 4 | `04-development` | `/04-development` | Development / Phát triển | `coding_guideline`, `setup_guide`, `module_doc` | — |
| 5 | `05-testing-qa` | `/05-testing-qa` | Testing & QA / Kiểm thử & QA | `test_plan`, `test_case`, `checklist`, `uat_report` | — |
| 6 | `06-user-guide` | `/06-user-guide` | User Guide / Hướng dẫn sử dụng | `user_guide`, `admin_guide`, `onboarding_guide`, `faq` | — |
| 7 | `07-operations` | `/07-operations` | Operations / Vận hành | `runbook`, `deployment_guide`, `release_notes` | — |
| 8 | `08-security-compliance` | `/08-security-compliance` | Security & Compliance / Bảo mật & Tuân thủ | `security_policy`, `audit_report` | — |
| 9 | `09-project-management` | `/09-project-management` | Project Management / Quản lý dự án | `project_plan`, `meeting_notes`, `handover` | — |
| 10 | `10-client-qa` | `/10-client-qa` | Client Q&A / Hỏi đáp khách hàng | `qa_log`, `clarification`, `client_decision` | — |
| 11 | `11-general` | `/11-general` | General / Tài liệu chung | `general` | `""` / unknown → `11-general` |

**Backwards compatibility guarantee:** All 11 pre-existing `doc_role` values (`general`, `prd`, `srs`, `brd`, `adr`, `architecture`, `api_contract`, `spec`, `test_plan`, `release_notes`, `runbook`) remain valid and unchanged in DB storage. Existing docs stored at `folder_path="/"` remain intact at `"/"` and resolve to `doc_group` based on their `doc_role`.

### 2.2 Public API Contract of `doc_taxonomy.py`
- `DOC_GROUPS: Tuple[Dict[str, Any], ...]` — ordered 11 groups (`id`, `folder_path`, `label_en`, `label_vi`, `sort_order`, `roles`).
- `DOC_TYPES: Tuple[Dict[str, Any], ...]` — ordered 36 canonical types (`id`, `group_id`, `label_en`, `label_vi`, `default_folder`, `aliases`).
- `LEGACY_ROLE_ALIASES: Dict[str, str]` — `{"spec": "tech_spec"}` for group resolution (note: DB `doc_role` value `"spec"` is preserved untouched when supplied explicitly).
- `ALL_DOC_ROLE_IDS: FrozenSet[str]` — 36 canonical IDs + `"spec"` (37).
- `ALL_DOC_GROUP_IDS: FrozenSet[str]` — 11 group IDs.
- `resolve_doc_group(doc_role: Optional[str]) -> str` — maps any `doc_role` (incl. `"spec"`) to one of the 11 group IDs; unknown/empty → `"11-general"`.
- `get_roles_for_group(doc_group: str) -> FrozenSet[str]` — returns canonical roles for `doc_group` plus any legacy aliases mapping to it (e.g., `03-architecture` returns `{"architecture", "adr", "api_contract", "tech_spec", "spec"}`).
- `normalize_doc_role(raw: Optional[str], *, strict: bool = False) -> str` — strips/lowercases; if `strict=True` raises `ValueError` on unknown role; otherwise falls back to `"general"`.
- `normalize_virtual_folder_path(raw: Optional[str], *, strict: bool = False) -> str` — normalizes separators to POSIX, ensures leading `/`, strips trailing `/` (except root `"/"`), rejects `\x00`, control chars, `..`, and Windows drive prefixes (`ValueError` when `strict=True`).
- `default_folder_for_role(doc_role: Optional[str]) -> str` — returns `/{group_id}` for the role's group.
- `classify_document_path(relative_path: str) -> Dict[str, Any]` — deterministic heuristic classifier inspecting parent folder segments first, then filename tokens (case-insensitive, word-boundary/separator-aware). Returns:
  ```json
  {
    "suggested_doc_group": "02-design",
    "suggested_doc_role": "db_design",
    "suggested_folder_path": "/02-design",
    "confidence": 0.9,
    "matched_rule": "filename:erd_schema"
  }
  ```
- `export_taxonomy_payload() -> Dict[str, Any]` — JSON-serializable payload for `GET /sources/taxonomy`.

### 2.3 Auto-Classify Heuristic Priority Rules
1. **Exact/numbered folder segment match (`confidence: 0.92`):** e.g., folder `01-requirements`, `requirements`, `brd`, `prd`, `srs` → `01-requirements`; `02-design`, `design`, `ui-ux`, `figma`, `database`, `db` → `02-design`; `03-architecture`, `arch`, `adr`, `api`, `openapi`, `swagger`, `specs` → `03-architecture`; `04-development`, `dev`, `engineering`, `coding` → `04-development`; `05-testing-qa`, `qa`, `qc`, `testing`, `tests`, `uat` → `05-testing-qa`; `06-user-guide`, `manual`, `guide`, `guides`, `onboarding`, `faq` → `06-user-guide`; `07-operations`, `ops`, `runbooks`, `deploy`, `deployment`, `releases` → `07-operations`; `08-security-compliance`, `security`, `compliance`, `audit` → `08-security-compliance`; `09-project-management`, `pm`, `management`, `meetings`, `handover` → `09-project-management`; `10-client-qa`, `client-qa`, `clarification`, `clarifications`, `qna`, `qa-log` → `10-client-qa`.
2. **Filename keyword match (`confidence: 0.85–0.90`, refines `doc_role` even when group matched from folder!):**
   - `brd` → `brd`; `prd` → `prd`; `srs` → `srs`; `user.?story|us[-_]\d` → `user_story`; `change.?request|cr[-_]\d` → `change_request`
   - `ui.?ux|wireframe|mockup|figma` → `ui_ux_design`; `screen.?spec|screen[-_]` → `screen_spec`; `db.?design|erd|schema|data.?dict` → `db_design`; `system.?design|hld|lld|sdd` → `system_design`
   - `adr[-_\d]|decision.?record` → `adr`; `openapi|swagger|api.?contract|api.?spec|graphql` → `api_contract`; `tech.?spec|rfc[-_\d]|spec` → `tech_spec`; `arch|architecture|topology` → `architecture`
   - `coding.?guide|style.?guide|conventions` → `coding_guideline`; `setup|install|getting.?started|local.?dev` → `setup_guide`; `module|component|readme` → `module_doc`
   - `uat` → `uat_report`; `checklist` → `checklist`; `test.?case|tc[-_]\d` → `test_case`; `test.?plan|test.?strategy` → `test_plan`
   - `admin.?guide|operator.?guide` → `admin_guide`; `onboarding` → `onboarding_guide`; `faq` → `faq`; `user.?guide|user.?manual|handbook` → `user_guide`
   - `release.?notes|changelog` → `release_notes`; `deploy|deployment|cicd|helm|docker` → `deployment_guide`; `runbook|playbook|sop|incident` → `runbook`
   - `audit.?report|pentest|soc2|iso27001|vuln` → `audit_report`; `security.?policy|infosec|dlp|rbac.?policy` → `security_policy`
   - `meeting|minutes|mom|standup|retro` → `meeting_notes`; `handover|transition|kt[-_]` → `handover`; `project.?plan|roadmap|schedule|milestone|wbs` → `project_plan`
   - `client.?decision|decision.?log` → `client_decision`; `clarification|confirm` → `clarification`; `q.?&.?a|qa.?log|qna|question` → `qa_log`
3. **Default fallback (`confidence: 0.25`):** `doc_group="11-general"`, `doc_role="general"`, `suggested_folder_path="/11-general"`, `matched_rule="fallback:general"`.

---

## 3. Dual-Dialect Database Schema (`core/db.py` & `core/tenant_manager.py`)

**Dual-dialect rule:** Strictly `TEXT`, `INTEGER`, `BIGINT`, `?` placeholders, `ON CONFLICT (...) DO UPDATE/DO NOTHING`. Zero `AUTOINCREMENT`, `SERIAL`, `JSONB`, or SQLite-only pragmas in shared DDL.

### 3.1 New Table: `project_doc_folders` (Per-Project DB, `_TENANT_COMMON_STATEMENTS`)
Added to:
- `src/projectbrain/core/db.py` → `ensure_doc_versioning_tables()`
- `src/projectbrain/core/tenant_manager.py` → `_TENANT_COMMON_STATEMENTS` (available in both single-DB SQLite and multi-DB SQLite/PostgreSQL 16 project DBs alongside `document_versions`)

```sql
CREATE TABLE IF NOT EXISTS project_doc_folders (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    folder_path TEXT NOT NULL,
    label TEXT,
    doc_group TEXT,
    is_standard INTEGER NOT NULL DEFAULT 0,
    physical_root_id TEXT,
    physical_rel_path TEXT,
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, source_id, branch, folder_path)
);

CREATE INDEX IF NOT EXISTS idx_proj_doc_folders_lookup
    ON project_doc_folders(project_id, source_id, branch, folder_path);
```

### 3.2 Column Semantics
- `id`: deterministic or UUID string (`f"fld_{uuid4().hex}"`).
- `source_id`: `'__default__'`, `'__shared__'`, or child source slug (mirrors `document_versions.source_id`).
- `folder_path`: canonical POSIX path starting with `/`, never trailing `/` (except `'/'`), max length 512.
- `doc_group`: optional taxonomy group ID (`'01-requirements'`..`'11-general'`).
- `is_standard`: `1` for scaffolded standard root folders, `0` for custom folders/subfolders.
- `physical_root_id` / `physical_rel_path`: optional linkage to the safe workspace root alias & relative path where physical directory was scaffolded (**never** stores raw OS absolute path in DB API responses!).

---

## 4. Security & Correctness Invariants

### 4.1 Track A — Document & Filesystem Invariants (`INV-DOC-01..08`)
- **`INV-DOC-01` (Fail-Closed Workspace Allowlist):** ALL server filesystem endpoints (`/sources/workspace/*`, physical scaffolding in `/sources/folders*`, and hardened legacy `/sources/folder-scan` & `/sources/ingest-folder`) MUST resolve directories strictly through `workspace_guard.py` (`PB_PROJECT_WORKSPACE_ROOT` / `PB_EXTRA_WORKSPACE_ROOTS`). Unconfigured root returns HTTP `503` (`workspace_root_unconfigured`). Path outside root returns HTTP `403` (`path_outside_root`).
- **`INV-DOC-02` (Zero Symlink Escape & Traversal):** Every path segment in both read scans and physical `mkdir` scaffolding is checked with `is_symlink()` / `lstat()` before resolving. Any `..`, NUL/control char (`ord < 32` or `127`), Windows drive prefix, leading `/` in relative paths, or symlink segment is rejected (`400` or `403 symlink_escape_blocked`).
- **`INV-DOC-03` (Sensitive File & Dotdir Masking):** Files matching `workspace_guard.is_sensitive_filename()` (`.env*`, `*.pem`, `*.key`, `secrets.*`, `*.db`, `*.sqlite*`, etc.) and directories in `ALL_IGNORED_DIRS` / `_BLOCKED_DIRECT_SEGMENTS` (`.git`, `.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`, `.projectbrain`, `node_modules`, `.venv`, etc.) are NEVER listed, scanned, imported, or scaffolded into.
- **`INV-DOC-04` (Non-Destructive Physical Scaffolding):** Physical folder creation uses `mkdir(parents=False, exist_ok=True)` segment-by-segment after validating each segment under `root.path`. It NEVER deletes, truncates, renames, or overwrites any existing file or symlink. `DELETE /sources/folders` removes only an empty virtual DB record; it never touches server disk.
- **`INV-DOC-05` (Zero Raw OS Path Leakage):** `/sources/workspace/roots`, `/sources/workspace/browse`, and `/sources/folders` expose only opaque `root_id`, `label`, and `rel_path` — never absolute OS paths (`/home/...`, `/opt/...`).
- **`INV-DOC-06` (Capability Gating):**
  - `/sources/workspace/*` and legacy `/sources/folder-scan`, `/sources/ingest-folder` require `docs:import_server` (plus `doc:write` implied or verified on import).
  - `/sources/folders` (`POST`, `POST /scaffold`, `DELETE`) requires `docs:manage_folders` (physical creation additionally checks `workspace_guard.py` allowlist).
  - Read endpoints (`/sources/taxonomy`, `GET /sources/folders`, `GET /sources/documents`) require authenticated `reader` (respecting existing `PB_REQUIRE_REST_AUTH` + Document ACL `is_doc_authorized` + `approved_only` rules).
- **`INV-DOC-07` (Idempotent SHA-256 Sync & Per-File Validation):** Batch/server imports validate magic bytes/extension/size (`PB_MAX_UPLOAD_MB`) per file, compute SHA-256, skip identical active versions (`skipped_unchanged`), and create a new version when bytes differ (`uploaded`). Per-file `doc_role` / `folder_path` overrides cannot bypass `normalize_virtual_folder_path(strict=True)` or `normalize_doc_role(strict=True)`.
- **`INV-DOC-08` (Subtree & Group Filter Exactness):** Filtering by `folder_prefix="/02-design"` matches `"/02-design"` and `"/02-design/..."` — NEVER `"/02-design-v2"`. Filtering by `doc_group="03-architecture"` matches all canonical roles in that group plus legacy alias `"spec"`.

### 4.2 Track B — IAM Consolidation Invariants (`INV-IAM-01..05`)
- **`INV-IAM-01` (Single Console & Zero Broken Links):** Sidebar removes `Identity RBAC (cũ)` (`/app/settings/iam`, `btnTabAuth`). Client-side navigation to `/app/settings/iam`, `/app/iam`, or `/app/auth` redirects immediately to `/app/pm/team`. Server continues returning `200 text/html` for `/app/settings/iam` so deep-links and `test_ui_routing.py` pass. Backend `/auth/accounts*` and `/auth/settings` remain intact.
- **`INV-IAM-02` (Global Auth Policy Isolation):** Relocated `Global Auth & Security Policy` tab (`policy`) inside `/app/admin/audit` is rendered and actionable **ONLY** when `account.role === 'admin'`. `auditor` and `pm` accounts cannot see the tab or call `PUT /auth/settings` (`403`). ODC local-only locks (`PB_ODC_LOCAL_ONLY=true`) display read-only lock indicators matching `auth.py:3366-3391`.
- **`INV-IAM-03` (PM Non-Escalation on Custom Capability Overrides):** When a non-admin PM creates or edits a user with `custom_capabilities`:
  - PM can NEVER grant any capability in `ADMIN_ONLY_PERMISSION_IDS` (`403 admin_capability_forbidden`).
  - PM can NEVER grant any capability **added above the target role template defaults and not already held by the user** if that capability is NOT present in the PM's own effective `actor_capabilities` (`403 role_escalation_denied`).
  - Checking only *newly added* overrides prevents false 403s when a PM creates standard `developer`/`qc` accounts whose template naturally includes `code:sync`/`qa:etl`/`req:write`.
- **`INV-IAM-04` (Admin Lockout & System Role Integrity):** Existing protections in `role_catalog.py` stay enforced: last active admin cannot lose `iam:admin`/`gateway:admin` or be demoted/suspended; `auditor` stays locked to `llm_enabled=false` and `allowed_tools="__none__"`; `client` stays isolated to `portal:only`.
- **`INV-IAM-05` (Backwards-Compatible Preset Contract):** `GET /pm/team/presets` keeps `presets` strictly equal to the 10 DB-seeded roles (`admin`, `pm`, `tech_lead`, `ba`, `developer`, `dev_fe`, `dev_be`, `qc`, `trainee`, `auditor`) so `tests/test_ges_hierarchical_iam.py:1011` (`len == 10`) stays green. Admin responses additionally include `legacy_roles: [client_role_spec]`. `ODC_ROLE_PRESETS` matches `default_roles_seed.json` verbatim.

---

## 5. REST API Contracts

### 5.1 New Capabilities (`role_catalog.py`, `default_roles_seed.json`, `presets.py`, `auth.py`)
Group: `knowledge_docs` (`admin_only: False`):
- **`docs:import_server`** — *"Import Server Docs / Nhập tài liệu từ máy chủ"* — Browse vetted workspace roots, scan docs, run auto-classification, and import selected files into Document Hub.
- **`docs:manage_folders`** — *"Manage Document Folders / Quản lý cây thư mục tài liệu"* — Create custom virtual folders, scaffold the 11 standard SDLC/ODC folders (virtual + optional physical), and remove empty virtual folders.

Seeded by default in **`admin`, `pm`, `tech_lead`, `ba`, `qc`** (also added to `_SEED_CAPABILITY_UPGRADES` in `role_catalog.py` so existing DBs with `updated_by='system_seed'` upgrade idempotently on restart).

### 5.2 New Endpoints on `src/projectbrain/server/routes/sources.py`

#### `GET /sources/taxonomy`
- Auth: `reader` (any authenticated user when auth required).
- Response `200`: `{ "status": "ok", "groups": [...11], "types": [...36], "aliases": {"spec": "tech_spec"}, "total_groups": 11, "total_types": 36 }`.

#### `GET /sources/workspace/roots?project_id=...`
- Auth: `docs:import_server` (check `project_id`).
- Response `200`: `{ "roots": [{ "root_id": "primary", "label": "...", "is_primary": true, "available": true }] }`.
- Errors: `503 workspace_root_unconfigured`.

#### `GET /sources/workspace/browse?root_id=primary&rel_path=&project_id=default&include_files=false`
- Auth: `docs:import_server`.
- Response `200`:
  ```json
  {
    "root_id": "primary",
    "root_label": "projects",
    "rel_path": "my-project",
    "parent_rel_path": "",
    "breadcrumbs": [{"label": "projects", "rel_path": ""}, {"label": "my-project", "rel_path": "my-project"}],
    "directories": [{"name": "docs", "rel_path": "my-project/docs"}],
    "files": [],
    "truncated": false
  }
  ```
- Errors: `400 invalid_path|unknown_root|not_directory`, `403 symlink_escape_blocked|path_outside_root`, `503 workspace_root_unconfigured`.

#### `POST /sources/workspace/scan-docs`
- Auth: `docs:import_server`.
- Request:
  ```json
  {
    "root_id": "primary",
    "rel_path": "my-project/docs",
    "project_id": "my-project",
    "branch": "main",
    "source_id": null,
    "recursive": true,
    "max_files": 500,
    "ext_filter": [],
    "keyword": "",
    "doc_group_filter": null
  }
  ```
- Response `200`:
  ```json
  {
    "status": "ok",
    "root_id": "primary",
    "rel_path": "my-project/docs",
    "total_scanned": 24,
    "supported_count": 21,
    "skipped_sensitive": 1,
    "skipped_symlinks": 0,
    "truncated": false,
    "extension_counts": {".md": 12, ".docx": 6, ".pdf": 3},
    "group_counts": {"01-requirements": 4, "02-design": 5},
    "files": [
      {
        "relative_path": "design/erd_billing.md",
        "filename": "erd_billing.md",
        "sub_folder": "design",
        "ext": ".md",
        "size_bytes": 4096,
        "supported": true,
        "exceeds_limit": false,
        "is_empty": false,
        "selected_default": true,
        "suggested_doc_group": "02-design",
        "suggested_doc_role": "db_design",
        "suggested_folder_path": "/02-design",
        "confidence": 0.9,
        "matched_rule": "filename:erd",
        "sync_status": "new"
      }
    ]
  }
  ```
  (`sync_status` is `"new"`, `"unchanged"`, or `"modified"` compared against active `document_versions.file_sha256` for the derived `doc_key`; skipped for files > `MAX_SAFE_FILE_BYTES`.)

#### `POST /sources/workspace/import-docs`
- Auth: `docs:import_server`.
- Request:
  ```json
  {
    "root_id": "primary",
    "rel_path": "my-project/docs",
    "project_id": "my-project",
    "branch": "main",
    "source_id": null,
    "scope": "source",
    "folder_mode": "taxonomy",
    "target_folder_path": "/",
    "default_doc_role": "general",
    "initial_status": null,
    "selected_files": [
      {"relative_path": "design/erd_billing.md", "doc_role": "db_design", "folder_path": "/02-design/billing"}
    ]
  }
  ```
  - `folder_mode`: `"taxonomy"` (route to `/{suggested_doc_group}` unless overridden per file), `"preserve"` (preserve relative subfolders under `target_folder_path`), `"flat"` (put all files directly in `target_folder_path`).
  - Automatically ensures virtual folder chain rows exist in `project_doc_folders` for every target folder created.
  - Returns `{ "status": "completed"|"partial", "selected_count": N, "uploaded": [...], "skipped_unchanged": [...], "errors": [...], "folders_created": [...] }`.

#### `GET /sources/folders?project_id=default&branch=main&source_id=&include_shared=true`
- Auth: `reader` (ACL-aware document counts).
- Response `200`:
  ```json
  {
    "status": "ok",
    "project_id": "my-project",
    "branch": "main",
    "folders": [
      {
        "folder_path": "/01-requirements",
        "label": "Requirements",
        "doc_group": "01-requirements",
        "is_standard": true,
        "has_physical": true,
        "physical_root_id": "primary",
        "physical_rel_path": "my-project/docs/01-requirements",
        "doc_count": 2,
        "subtree_doc_count": 5,
        "virtual_only": false
      }
    ]
  }
  ```
  Merges persisted rows from `project_doc_folders` with distinct `folder_path` values present on accessible `document_versions` rows so existing folders never disappear.

#### `POST /sources/folders`
- Auth: `docs:manage_folders`.
- Request: `{ "project_id": "my-project", "branch": "main", "source_id": null, "folder_path": "/02-design/web-frontend", "label": "Web FE", "doc_group": "02-design", "create_physical": false, "root_id": null, "rel_path": null }`.
- Validates `folder_path` via `normalize_virtual_folder_path(strict=True)`. If `create_physical=true`, validates `(root_id, rel_path)` via `workspace_guard.py` and creates the directory segment-by-segment without overwriting files.
- Response `201`: created/existing folder record + `physical_created: bool`.

#### `POST /sources/folders/scaffold`
- Auth: `docs:manage_folders`.
- Request:
  ```json
  {
    "project_id": "my-project",
    "branch": "main",
    "source_id": null,
    "groups": ["01-requirements", "02-design"],
    "sub_modules": ["web-frontend"],
    "create_physical": true,
    "root_id": "primary",
    "rel_path": "my-project/docs"
  }
  ```
  (`groups` omitted/empty = all 11 standard groups; `sub_modules` validated as safe slugs `^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$` and created inside each selected group when non-empty.)
- Response `200`: `{ "status": "ok", "created_virtual": [...], "existing_virtual": [...], "created_physical": [...], "existing_physical": [...], "folders": [...] }`.

#### `DELETE /sources/folders?project_id=...&branch=...&source_id=&folder_path=/02-design/empty`
- Auth: `docs:manage_folders`.
- Refuses deletion with HTTP `409` if any active/draft document or child virtual folder exists under `folder_path` (subtree check). Never removes physical disk files.
- Response `200`: `{ "status": "deleted", "folder_path": "..." }`.

#### Modified Existing Endpoints
- **`GET /sources/documents`**: add optional query params `doc_group: Optional[str] = None` and `folder_prefix: Optional[str] = None` (keep exact `folder_path` param working for backwards compatibility); include `doc_group` on every returned document dict.
- **`POST /dms/discover`**: add optional `doc_group: Optional[str] = None` to `DiscoverRequest`; include `doc_group` on every returned match item.
- **`POST /sources/folder-scan` & `POST /sources/ingest-folder` (Hardened Legacy):** require `docs:import_server`; validate folder path strictly against `workspace_guard.get_allowed_workspace_roots()` (returns `503` if unconfigured, `403` if outside allowed roots, `400` on traversal/symlink/invalid); include `doc_group` / auto-classify fields in scan response without removing existing keys.
- **`GET /pm/team/presets`**: keep `presets` / `roles` strictly at 10 DB-seeded roles; for `is_admin=True`, include `"legacy_roles": [role_catalog.resolve_role_spec("client")]`.
- **`POST /pm/team/users` & `PATCH /pm/team/users/{username}`**: pass `actor_capabilities=set(actor.get("capabilities") or ())` into `role_catalog.set_user_custom_permissions(...)`; include `effective_capabilities`, `added_capabilities`, `removed_capabilities`, `is_customized` in `_format_user_response()`.

---

## 6. UI / UX Design Summary

### 6.1 `doc_server_picker.js` + `doc_server_picker.css` (New)
- Dynamic stylesheet injection (`<link id="docServerPickerStyles">` inside JS, zero `index.html` coupling).
- **2-Column Server Document Picker `<dialog>`:**
  - **Left Column (38%):** Workspace Root dropdown (`GET /sources/workspace/roots`), breadcrumb trail, recursive toggle, safe directory browser (`GET /sources/workspace/browse`), and "Scan Selected Folder" button. Never exposes raw OS paths.
  - **Right Column (62%):** Filter bar (extension pills, keyword search, `doc_group` filter, `sync_status` filter), folder mode selector (`Auto-route by Group` / `Preserve Subfolders` / `Flat`), batch `doc_role` & `target_folder_path` controls, select-all/docs-only/new-or-modified/none quick actions, and file table showing checkbox, path, auto-classify badge + confidence, inline per-file `doc_role` & `target_folder_path` override dropdowns, and SHA-256 sync badge (`NEW` / `MODIFIED` / `SYNCED`).
  - **Footer:** Live count (`X selected · Y new · Z modified · W unchanged`) + primary "Import Selected Documents" button + result summary strip.
- **Scaffold Standard Folders Modal (`openScaffoldFoldersModal`):**
  - Checklist of all 11 standard SDLC/ODC folders (select all / none), optional comma-separated sub-module names (e.g. `web-frontend, billing-api`), toggle "Also create physical folders on server disk" with safe workspace root + folder browser selector, and instant preview of paths to create.

### 6.2 `doc_hub.js` & `doc_scope_picker.js`
- Hydrate 11 groups & 36 types (+ `spec` alias) from `GET /sources/taxonomy` on init with static fallback matching `doc_taxonomy.py`.
- Add `doc_group` filter dropdown alongside grouped `doc_role` `<optgroup>` selector in both `doc_hub.js` and `doc_scope_picker.js`.
- Fix `doc_hub.js:951` prefix bug (`folder.startsWith(prefix)` → `folder === prefix || folder.startsWith(prefix + '/')`).
- Merge empty virtual folders from `GET /sources/folders` into `buildFolderTree()` with subtle empty/standard/physical badges and delete-empty-folder icon (`docs:manage_folders`).
- Toolbar buttons: **Import from Server** (`docs:import_server`), **Scaffold 11 Folders** (`docs:manage_folders`), **+ Subfolder** (`docs:manage_folders`). Keep browser multi-file/folder upload (`webkitdirectory`) available inside the upload modal for non-server local files.

### 6.3 IAM Consolidation (`pm_team_workbench.js`, `audit_console.js`, `persona_nav.js`, `help_guide.js`, `index.html`, `app.js`)
- Remove `btnTabAuth` (`Identity RBAC (cũ)`) from `index.html` and `persona_nav.js`. Update `help_guide.js` links to `/app/pm/team`.
- `app.js`: redirect `/app/settings/iam`, `/app/iam`, `/app/auth` → `/app/pm/team` with `history.replaceState` preserving safe query params. Keep server SPA route returning `200 text/html`.
- `pm_team_workbench.js`:
  - **Presets tab:** For Admins, add `+ Create Role`, `Edit`, `Delete` (custom roles only), and `Reset Defaults` buttons backed by existing `/admin/gateway/roles*`, plus read-only card for legacy `client` from `legacy_roles`.
  - **Create User & Edit User drawers:** Include collapsible **Per-User Custom Capability Overrides** panel grouped by `permission_groups` with inherited-from-role indicators, `+ Granted` / `- Revoked` delta badges, and disabled locks on capabilities a PM does not hold or `ADMIN_ONLY_PERMISSION_IDS`. Include `client` option in Admin role select dropdown.
  - **User Directory rows:** Display compact `Custom (+X / -Y)` pill when `user.is_customized === true`.
- `audit_console.js`:
  - Add Admin-only `policy` tab (`Chính sách Bảo mật / Security Policy`) visible ONLY when `PBWorkbench.getAccount()?.role === 'admin'`.
  - Renders `allow_registration`, `default_signup_role`, `session_ttl_hours`, `require_rest_auth` form calling `GET/PUT /auth/settings`, with clear lock indicators when `PB_ODC_LOCAL_ONLY=true` enforces policy locks.

---

## 7. Acceptance Criteria & Verification Matrix
- **AC-TAX-01:** `doc_taxonomy.py` exposes 11 groups, 36 canonical types, and `spec` legacy alias; all 11 existing roles map cleanly without error.
- **AC-TAX-02:** Auto-classify correctly categorizes representative paths across all 11 groups (e.g., `requirements/BRD_v1.docx`, `design/erd.md`, `adr/ADR-004.md`, `qa/uat_report.xlsx`, `client-qa/clarification_log.md`).
- **AC-FLD-01:** `project_doc_folders` creates cleanly on SQLite (single-DB + multi-DB) with zero PostgreSQL-incompatible DDL.
- **AC-FLD-02:** Scaffolding all 11 standard folders + sub-module creates virtual rows AND physical directories inside `PB_PROJECT_WORKSPACE_ROOT`, without touching existing files, and returns 503 if root is unconfigured.
- **AC-FLD-03:** Symlink escape, `..` traversal, control chars, `.git`/`.ssh` dotdirs, and sensitive files (`.env`, `id_rsa`, `*.db`) are strictly rejected/masked across `/sources/workspace/*`, `/sources/folders/scaffold`, `/sources/folder-scan`, and `/sources/ingest-folder`.
- **AC-IMP-01:** `POST /sources/workspace/import-docs` supports `taxonomy`, `preserve`, and `flat` modes, per-file overrides, virtual folder registration, and SHA-256 skip-unchanged / version-bump-on-modify.
- **AC-FLT-01:** `GET /sources/documents` and `POST /dms/discover` filter accurately by `doc_group` (incl. `spec` inside `03-architecture`) and `folder_prefix` subtree boundary (`/02-design` excludes `/02-design-v2`).
- **AC-IAM-01:** `docs:import_server` and `docs:manage_folders` exist in `PERMISSION_CATALOG`, `default_roles_seed.json`, `ODC_ROLE_PRESETS`, `_SEED_CAPABILITY_UPGRADES`, and `PERSONA_CAPABILITIES` for `admin`, `pm`, `tech_lead`, `ba`, `qc`.
- **AC-IAM-02:** Non-admin PM is rejected (`403`) when trying to grant any capability outside their own effective capabilities (including revoked `docs:import_server`/`docs:manage_folders`) or any admin-only capability; PM can still create standard `developer`/`qc` roles.
- **AC-IAM-03:** `Identity RBAC (cũ)` is absent from sidebar; `/app/settings/iam` returns HTTP `200` SPA shell and redirects client-side to `/app/pm/team`; `Global Auth & Security Policy` lives in Admin-only tab inside `/app/admin/audit`; `GET /pm/team/presets` still returns `len(presets) == 10` plus `legacy_roles` for admins.
- **AC-REG-01:** Zero regressions across the existing 589 tests (all passing via `.venv/bin/python -m pytest`).
