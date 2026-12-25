# Implementation Plan: QC/Tester Re-Enablement & Multi-Member Test Case Compare, Translation Studio, and Dynamic Uploaded Template Hub

- **Feature ID:** `qc_compare_translation_templates`
- **Source Spec:** [qc_compare_translation_templates.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/qc_compare_translation_templates.spec.md)
- **Branch:** `develop-ges`
- **Status:** Ready for Build (`workflow-build`)
- **Database Parity:** Dual-dialect SQLite 3 & PostgreSQL 16 (ANSI DDL, `?` placeholders, `gateway/db_tx.py` `atomic_txn()`, triple registration)
- **Air-Gap & UI Posture:** Zero CDN URLs, zero inline `on*=` handlers, zero decorative `@keyframes`/`animation:`, balanced CSS braces, `PBWorkbench.escapeHTML()`, `node --check` passing on all JS files.
- **Dependency Additions:** **None** (uses existing `pyproject.toml` libraries: `python-docx`, `openpyxl`, `pypdf`, `pdfplumber`, `mammoth`, `markdownify`, `python-pptx`, `defusedxml`, `pyyaml`, `jsonschema`, stdlib `difflib`, `csv`, `re`, `zipfile`).

---

## 1. Overview & Architecture Decisions

This plan delivers three tightly integrated enterprise pillars on top of the active `develop-ges` branch without reverting or colliding with pre-existing uncommitted work:

1. **Pillar 1 — QC/Tester Re-Enablement & Multi-Member Test Case Compare:** Restores `qc` default route to `/app/qa/workbench`, promotes QC navigation out of collapsed `#gesMoreNavList` into a visible `quality_assurance` primary section, normalizes `tester` → `qc` across `presets.py`, `auth.py`, and `persona_nav.js`, adds template-aware testcase generation/export, and builds a deterministic EN/VI/JA multi-member comparison engine (`qc_testcase_sets`, `qc_testcase_comparisons`) with conflict resolution, Golden Suite merging, UAT cycle push, and multi-sheet `.xlsx` / `.md` / template-filled export.
2. **Pillar 2 — Air-Gapped Translation Studio:** Delivers project-scoped glossary CRUD/CSV/JSON import-export (`translation_glossary`), persisted job history & jailed output artifacts (`translation_jobs`), SSE streaming text translation with markdown/code/URL/placeholder/DNT shielding, format-preserving `.docx`/`.xlsx`/`.md`/`.txt`/`.csv`/`.pdf`/`.pptx` translation (preserving Excel formulas vs neutralizing LLM-emitted formula strings per CWE-1236), DMS document translation enforcing `sources._enforce_doc_access(..., approved_only=is_trainee)` and linking via `translation_source_ref` for staleness tracking, plus honest deterministic offline fallback (`local_offline_glossary`).
3. **Pillar 3 — Dynamic Uploaded Template Hub & `template_markdown` Bug Fix:** Extends Master DB `document_templates` in place with 13 idempotent columns preserving all 14 seeded `__global__` builtin templates, adds jailed binary template upload/parse/schema-extraction/CRUD/atomic `set-default`/clone/format-preserving render-export (`.docx` split-run safe, `.xlsx` style & formula safe, `.md`/`.txt`/`.csv`), and **fixes the verified silent `template_markdown` drop bug** across all 5 functions and 7 internal call sites in `src/projectbrain/ai/runtime_settings.py` + `src/projectbrain/server/routes/pm.py`.

### Key Architecture Decisions
- **Reuse `qa_uat.router` instead of adding a duplicate `/qa` router file:** Keeps all `/qa/*` endpoints, `_authorize_qa()`, `_handle_domain_error()`, and `_check_read_only()` centralized in `server/routes/qa_uat.py` (prefix `/qa`).
- **Mount new routers via `_V31_OPTIONAL_ROUTER_SPECS` in `server/api.py`:** Matches existing repo convention (`docs_governance`, `doc_scope`, `ba`, `qa_uat`, `learning`, `portal`, `onboarding_hub`). Because `templates.py` declares `APIRouter(prefix="/templates", tags=["templates"])` and `translate.py` declares `APIRouter(prefix="/translate", tags=["translate"])`, `_include_optional_v31_routers()` mounts them verbatim at line 356 without altering existing route registrations.
- **Consolidate new UI styles in `style.css` (Wave 4 single owner):** Avoids adding new `<link rel="stylesheet">` tags in `index.html` and automatically inherits the existing `test_css_zero_decorative_keyframes_balanced_braces_and_no_external_urls` gate in `tests/test_ges_ui_cleanup.py`.
- **Keep `PERSONA_CAPABILITIES` dict keys unchanged:** Map `"tester"` → `"qc"` through `_PRESET_ALIASES["tester"] = "qc"` in `gateway/presets.py` and a small `_normalize_persona_alias()` helper in `server/routes/auth.py`. Does NOT add `"tester"` as a duplicate key in `PERSONA_CAPABILITIES`, preventing regressions in existing IAM tests asserting `sorted(PERSONA_CAPABILITIES.keys())`.
- **Zero-race Wave 1 macro guard compatibility:** Wave 1 engines (`template_hub.py`, `qc_compare.py`, `translator.py`) define a tiny local `_assert_no_office_macros(filename, data)` wrapper that delegates to `security_guards.validate_no_office_macros` when present (added in Wave 2 `BUILD-AI-TPL-FIX`) and falls back to the identical extension + ZIP `vbaProject.bin` check, allowing Wave 1 engines to execute and unit-test standalone before Wave 2.
- **Keep `i18n.js` owned exclusively by Wave 4 (`BUILD-UI-COPILOT-AND-I18N`):** Wave 3 frontend modules (`qc_compare.js`, `translator_studio.js`, `template_hub.js`) remain strictly disjoint and use a lightweight local `t(vi, en, ja)` helper backed by `window.PBI18n?.getLocale()`.
- **Every build task owns `<= 5` files** and sibling tasks inside every `parallel_group` own **strictly disjoint** files.

### Spec-to-Plan File Path Reconciliation Table
| Spec §2 Path | Final Plan Path | Rationale |
|---|---|---|
| `graphify_engine/template_engine.py` | `src/projectbrain/graphify_engine/template_hub.py` | Matches domain noun & Wave 1 task contract |
| `server/routes/templates_hub.py` | `src/projectbrain/server/routes/templates.py` | Matches clean REST noun (`/templates/*`) |
| `server/routes/translation.py` | `src/projectbrain/server/routes/translate.py` | Matches clean REST noun (`/translate/*`) |
| `server/routes/qa_compare.py` | Extended in `src/projectbrain/server/routes/qa_uat.py` | Single `/qa` router owner; reuses `_authorize_qa` |
| `static/modules/translation_studio.js` | `src/projectbrain/server/static/modules/translator_studio.js` | Pairs cleanly with `window.PBTranslatorStudio` |
| `static/modules/translation_studio.css` & `template_hub.css` | Appended cleanly to `src/projectbrain/server/static/style.css` | Single CSS owner in Wave 4; zero extra `<link>` tags; covered by `test_ges_ui_cleanup.py` |
| `docs_governance.py` compat | `server/routes/docs_governance.py` (no edit to `graphify_engine/doc_governance.py`) | Keeps `BUILD-TPL-ROUTES` strictly disjoint; `SELECT *` already returns new columns |

---

## 2. Uncommitted-Diff Preservation Rules (Live Working Tree Snapshot)

> [!WARNING]
> Live `git status -s` on `develop-ges` currently shows **31 modified tracked files** and **7 untracked files** (note: 8 more than the 23 originally cited in spec §3.3). **Do NOT revert, reformat, run `git checkout`/`git restore`, or drop any existing hunk.**

### 2.1 Existing Modified Files Touched by This Plan (10 files — Strictly Additive Minimal Hunks)
| File | Live `git diff --stat` | Allowed Hunk Scope |
|---|---|---|
| `src/projectbrain/core/db.py` | `+119/-?` | Add 4 table names to `_PROJECT_ROOT_TABLES` (after line 108); add `_ensure_template_hub_columns_on_conn` call right after line 594 |
| `src/projectbrain/core/tenant_manager.py` | `+73/-?` | Add 4 tables + indexes to `_V2_PROJECT_ROOT_STATEMENTS` (line 828); add `_TEMPLATE_HUB_COLUMNS`, `_ensure_template_hub_columns_{sqlite,pg,on_conn}`, call at line 1879, module wrapper near line 5719; blob dir cleanup in `drop_project_database` (line 3449) |
| `src/projectbrain/ai/runtime_settings.py` | `+708/-?` | Add optional `template_markdown=None, template_schema=None` kwargs to 5 functions (lines 2488, 3711, 4438, 4934, 5326) and forward at 7 internal call sites (4481, 4513, 4522, 4601, 4698, 5068, 5205) |
| `src/projectbrain/server/api.py` | `+3/-?` | Append `("templates", "", "templates")` and `("translate", "", "translate")` to `_V31_OPTIONAL_ROUTER_SPECS` (line 287) |
| `src/projectbrain/server/routes/pm.py` | `+841/-?` | Add `template_id: Optional[str] = None` to `PMDocRequest` (line 135); resolve template by `template_id` / `template_key` / project default in `_prepare_pm_doc_context` (line 2181); pass `template_schema` alongside `template_markdown` at lines 2657 & 2822; emit `template_applied` |
| `src/projectbrain/server/security_guards.py` | `+40/-?` | Add `MACRO_OFFICE_EXTENSIONS` & `validate_no_office_macros(filename, data)` + hook inside `validate_upload_bytes` (line 322) + export in `__all__` |
| `src/projectbrain/server/static/app.js` | `+24/-?` | Add 3 `ROUTES` entries (`/app/qa/compare`, `/app/translate`, `/app/templates`) near line 765; map `tester` alias where role checked if needed |
| `src/projectbrain/server/static/index.html` | `+7` | Add 3 sidebar `<a>` links (`btnTabQcCompare`, `btnTabTranslate`, `btnTabTemplates`) and 3 `<section class="tab-content">` hosts (`qcCompareTab`, `translationStudioTab`, `templateHubTab`) |
| `src/projectbrain/server/static/modules/pm_copilot.js` | `+438/-?` | Dynamic template loader (merging `/templates` into `PM_DOC_TEMPLATES`), `template_id` forwarding in Tab 2 & Tab 3, "Save as Member Set" & template-native export buttons |
| `src/projectbrain/server/static/style.css` | `+1478/-?` | Append dedicated scoped CSS sections (`.qcc-*`, `.trs-*`, `.tph-*`) at EOF only; zero `@keyframes`, zero `animation:`, zero external URLs, balanced `{}` |

### 2.2 Untouched Active Modified & Untracked Files (Must Remain Intact & Green)
- **21 untouched modified files:** `.env.example`, `core/vector_store.py`, `graphify_engine/doc_build_runner.py`, `graphify_engine/doc_scope_engine.py`, `graphify_engine/doc_versioning.py`, `graphify_engine/workspace_guard.py`, `memory/decay.py`, `memory/hsg.py`, `server/routes/doc_build.py`, `server/routes/sources.py`, `server/static/modules/admin_gateway_console.js`, `doc_build_panel.js`, `doc_hub.js`, `doc_server_picker.js`, `pm_team_workbench.js`, `workflow_studio.css`, `utils/chunking.py`, `utils/doc_parser.py`, `tests/test_fallback_mcp.py`, `tests/test_ges_unified_doc_build.py`, `tests/test_v31_contracts_and_guards.py`.
- **7 untouched untracked files:** `docs/specs/qc_compare_translation_templates.spec.md`, `graphify_engine/doc_cross_project.py`, `graphify_engine/doc_fts.py`, `server/routes/doc_cross_project.py`, `tests/test_cross_project_doc_import.py`, `tests/test_rag_context_and_accuracy.py`, `tests/test_search_performance_5k.py`.

---

## 3. Exact Database Migration & Dual-Dialect Contracts (Migration `021`)

### 3.1 Migration File: `src/projectbrain/migrations/021_qc_compare_translation_templates.sql`
Pure ANSI DDL compatible verbatim with SQLite 3 and PostgreSQL 16 (no `AUTOINCREMENT`, `JSONB`, `SERIAL`, or `TIMESTAMPTZ`).

```sql
-- Migration 021: QC Multi-Member Compare, Translation Studio & Template Hub
-- Dual-dialect ANSI DDL for SQLite 3 and PostgreSQL 16.
-- Note: 13 additive columns on Master DB `document_templates` are applied
-- idempotently via tenant_manager._ensure_template_hub_columns_on_conn().

CREATE TABLE IF NOT EXISTS qc_testcase_sets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    source_id TEXT NOT NULL DEFAULT '__default__',
    title TEXT NOT NULL,
    author_member TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'upload',        -- upload | ai_generated | uat_cycle | merged_golden
    source_filename TEXT DEFAULT '',
    source_ref TEXT DEFAULT '',
    template_id TEXT,
    testcases_json TEXT NOT NULL DEFAULT '[]',
    testcase_count INTEGER NOT NULL DEFAULT 0,
    header_mapping_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qc_tc_sets_proj_branch
    ON qc_testcase_sets(project_id, branch, created_at);
CREATE INDEX IF NOT EXISTS idx_qc_tc_sets_member
    ON qc_testcase_sets(project_id, author_member);

CREATE TABLE IF NOT EXISTS qc_testcase_comparisons (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    source_id TEXT NOT NULL DEFAULT '__default__',
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed',          -- completed | resolving | merged | pushed_uat
    similarity_threshold REAL NOT NULL DEFAULT 0.65,
    match_strategy TEXT NOT NULL DEFAULT 'hybrid_deterministic',
    members_json TEXT NOT NULL DEFAULT '[]',
    summary_metrics_json TEXT NOT NULL DEFAULT '{}',
    clusters_json TEXT NOT NULL DEFAULT '[]',
    resolutions_json TEXT NOT NULL DEFAULT '{}',
    merged_set_id TEXT,
    target_cycle_id TEXT,
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qc_cmp_proj_branch
    ON qc_testcase_comparisons(project_id, branch, created_at);
CREATE INDEX IF NOT EXISTS idx_qc_cmp_status
    ON qc_testcase_comparisons(project_id, status);

CREATE TABLE IF NOT EXISTS translation_glossary (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_term TEXT NOT NULL,
    target_term TEXT NOT NULL DEFAULT '',
    source_lang TEXT NOT NULL DEFAULT 'auto',
    target_lang TEXT NOT NULL DEFAULT 'vi',
    do_not_translate INTEGER NOT NULL DEFAULT 0,
    context_note TEXT NOT NULL DEFAULT '',
    domain_role TEXT NOT NULL DEFAULT 'general',       -- technical_spec | business_pm | qa_testcase | general
    case_sensitive INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL DEFAULT 'system',
    updated_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, source_lang, target_lang, source_term, domain_role)
);
CREATE INDEX IF NOT EXISTS idx_trans_glossary_lookup
    ON translation_glossary(project_id, source_lang, target_lang, is_active);

CREATE TABLE IF NOT EXISTS translation_jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    source_id TEXT NOT NULL DEFAULT '__default__',
    input_type TEXT NOT NULL,                          -- text | file | dms_doc
    source_lang TEXT NOT NULL DEFAULT 'auto',
    detected_source_lang TEXT,
    target_lang TEXT NOT NULL,
    tone_preset TEXT NOT NULL DEFAULT 'technical_spec',
    glossary_terms_applied INTEGER NOT NULL DEFAULT 0,
    source_filename TEXT DEFAULT '',
    source_doc_key TEXT,
    source_doc_version TEXT,
    saved_doc_key TEXT,
    saved_doc_version TEXT,
    output_mode TEXT NOT NULL DEFAULT 'replace',       -- replace | bilingual_side_by_side | markdown
    output_format TEXT NOT NULL DEFAULT 'md',          -- md | txt | csv | docx | xlsx | pptx
    output_artifact_key TEXT DEFAULT '',
    output_sha256 TEXT DEFAULT '',
    output_size_bytes BIGINT NOT NULL DEFAULT 0,
    source_char_count INTEGER NOT NULL DEFAULT 0,
    translated_char_count INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 1,
    continuations_used INTEGER NOT NULL DEFAULT 0,
    provider_used TEXT NOT NULL DEFAULT '',
    model_used TEXT NOT NULL DEFAULT '',
    fallback_reason TEXT,
    is_partial_offline INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'completed',          -- queued | running | completed | partial | failed
    error_detail TEXT,
    source_preview TEXT NOT NULL DEFAULT '',
    translated_preview TEXT NOT NULL DEFAULT '',
    warnings_json TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trans_jobs_proj_created
    ON translation_jobs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_trans_jobs_doc
    ON translation_jobs(project_id, source_doc_key, source_doc_version);
```

### 3.2 Triple Registration + Idempotent Master DB Column Upgrader (`INV-DB-01..05`)
1. **`src/projectbrain/core/db.py`:**
   - Append to `_PROJECT_ROOT_TABLES` (after `"project_living_pages"` at line 108):
     `"qc_testcase_sets"`, `"qc_testcase_comparisons"`, `"translation_glossary"`, `"translation_jobs"`.
   - Right after line 594 (`tenant_manager._ensure_workspace_and_build_columns_on_conn(c, self.is_postgres)`), call:
     `tenant_manager._ensure_template_hub_columns_on_conn(c, self.is_postgres)`.
2. **`src/projectbrain/core/tenant_manager.py`:**
   - Append the 4 `CREATE TABLE IF NOT EXISTS` statements + 7 `CREATE INDEX IF NOT EXISTS` statements above verbatim to `_V2_PROJECT_ROOT_STATEMENTS` (starting at line 828).
   - Define `_TEMPLATE_HUB_COLUMNS: Tuple[Tuple[str, str], ...]`:
     1. `("format_type", "TEXT NOT NULL DEFAULT 'markdown'")`
     2. `("category", "TEXT NOT NULL DEFAULT 'general'")`
     3. `("original_filename", "TEXT DEFAULT ''")`
     4. `("file_storage_key", "TEXT DEFAULT ''")`
     5. `("file_sha256", "TEXT DEFAULT ''")`
     6. `("file_size_bytes", "BIGINT NOT NULL DEFAULT 0")`
     7. `("schema_json", "TEXT NOT NULL DEFAULT '{}'")`
     8. `("sample_preview_md", "TEXT NOT NULL DEFAULT ''")`
     9. `("is_default", "INTEGER NOT NULL DEFAULT 0")`
     10. `("is_active", "INTEGER NOT NULL DEFAULT 1")`
     11. `("version", "INTEGER NOT NULL DEFAULT 1")`
     12. `("tags_json", "TEXT NOT NULL DEFAULT '[]'")`
     13. `("updated_by", "TEXT NOT NULL DEFAULT 'system'")`
   - Add methods on `TenantDatabaseManager` mirroring `_ensure_workspace_and_build_columns_{sqlite,pg,on_conn}` (lines 2256–2298):
     - `_ensure_template_hub_columns_sqlite(self, conn: sqlite3.Connection) -> None` — checks `self._sqlite_table_columns(conn, "document_templates")`; if non-empty, executes `ALTER TABLE document_templates ADD COLUMN ...` for missing cols, then `CREATE INDEX IF NOT EXISTS idx_doc_tpl_default ON document_templates(project_id, target_persona, doc_role, is_default)`.
     - `_ensure_template_hub_columns_pg(self, cur: Any) -> None` — executes `ALTER TABLE IF EXISTS document_templates ADD COLUMN IF NOT EXISTS ...` via `_adapt_ddl_for_postgres()`, checks table exists in `information_schema.tables`, then creates `idx_doc_tpl_default`.
     - `_ensure_template_hub_columns_on_conn(self, conn: Any, is_pg: bool) -> None`.
   - Call `self._ensure_template_hub_columns_on_conn(conn, is_pg=is_pg)` inside `ensure_master_catalog()` (after line 1879).
   - Export module-level wrapper `def _ensure_template_hub_columns_on_conn(conn: Any, is_pg: bool) -> None:` next to line 5717.
   - Inside `drop_project_database()` (line 3449, where `"document_templates"` is already deleted): best-effort remove project-jailed blob directories `<PB_TEMPLATES_DIR>/<slug>` and `<PB_TRANSLATION_ARTIFACTS_DIR>/<slug>` (defaulting to `<cwd>/.projectbrain/template_blobs` and `<cwd>/.projectbrain/translation_blobs`), using `resolve_project_jailed_path`-safe slug check and ignoring missing directories.

### 3.3 Jailed Blob Storage Env Vars
| Env Var | Default | Purpose |
|---|---|---|
| `PB_TEMPLATES_DIR` | `.projectbrain/template_blobs` | Uploaded binary templates (`<uuid4_hex><ext>`, flat per project) |
| `PB_TRANSLATION_ARTIFACTS_DIR` | `.projectbrain/translation_blobs` | Translated artifact files (`<uuid4_hex><ext>`, flat per project) |
| `PB_TEMPLATE_MAX_MB` | `15` | Max upload size for `/templates/upload` (capped by `PB_MAX_UPLOAD_MB`) |
| `PB_TRANSLATE_MAX_MB` | `25` | Max upload size for `/translate/file` |
| `PB_COMPARE_MAX_MB` | `15` | Max upload size per file on `/qa/testcase-sets/upload` & `/qa/compare` |
| `PB_TRANSLATE_CHUNK_CHARS` | `3000` | Semantic chunk size target for `translator.py` |

---

## 4. Exact Backend Module & API Contracts

### 4.1 Wave 1 Pure Engines

#### A. `src/projectbrain/graphify_engine/template_hub.py`
- **Exceptions:** `TemplateHubError(Exception)`, `TemplateValidationError(TemplateHubError)`, `TemplateNotFoundError(TemplateHubError)`, `TemplatePermissionError(TemplateHubError)`
- **Constants:**
  - `ALLOWED_TEMPLATE_EXTENSIONS = frozenset({".docx", ".xlsx", ".md", ".txt", ".csv"})`
  - `VALID_CATEGORIES = frozenset({"pm", "ba", "qc", "tech_lead", "general"})`
  - `FORMAT_BY_EXT = {".docx": "docx", ".xlsx": "xlsx", ".md": "markdown", ".txt": "txt", ".csv": "csv"}`
- **Key Functions:**
  - `get_templates_blob_root() -> Path`
  - `extract_template_schema(filename: str, data: bytes, *, sheet_name: Optional[str] = None, header_row: Optional[int] = None) -> Tuple[Dict[str, Any], str, List[str]]` — returns `(schema_json, sample_preview_md, warnings)`. Handles `.xlsx` header-row auto-detection (top 15 rows scoring EN/VI/JA canonical header matches), merged ranges, formulas flag, column widths; `.docx` headings + tables + split-run `{{vars}}`; `.md`/`.txt` headings + `{{vars}}`; `.csv` delimiter sniff (BOM/`,`/`;`/`\t`) + UTF-8-SIG/CP932/CP1252 fallback + headers.
  - `list_hub_templates(project_id: Optional[str] = None, *, category: Optional[str] = None, doc_role: Optional[str] = None, format_type: Optional[str] = None, target_persona: Optional[str] = None, include_global: bool = True, active_only: bool = True, q: Optional[str] = None) -> List[Dict[str, Any]]`
  - `get_hub_template(template_id: str, *, project_id: Optional[str] = None) -> Dict[str, Any]` (enforces `__global__` or matching `project_id`; raises `TemplateNotFoundError` otherwise)
  - `resolve_effective_template(project_id: Optional[str], *, template_id: Optional[str] = None, template_key: Optional[str] = None, target_persona: Optional[str] = None, doc_role: Optional[str] = None) -> Optional[Dict[str, Any]]` (priority: `template_id` > `template_key` > active project `is_default=1`)
  - `upload_template_file(project_id: str, filename: str, data: bytes, *, title: str, template_key: Optional[str] = None, target_persona: str = "ba", category: str = "ba", doc_role: str = "spec", description: str = "", tags: Optional[List[str]] = None, is_default: bool = False, sheet_name: Optional[str] = None, header_row: Optional[int] = None, actor_username: str = "system", actor_role: str = "collaborator") -> Tuple[Dict[str, Any], List[str]]` — validates size, `validate_upload_bytes`, `_assert_no_office_macros`, writes jailed blob via `resolve_project_jailed_path(root, proj, key, allow_subdirs=False)`, upserts row (incrementing `version` on update), atomically toggles `is_default` inside `atomic_txn()`, blocks non-admin `__global__` mutations.
  - `create_markdown_template(...) -> Dict[str, Any]`
  - `update_hub_template(template_id: str, patch: Dict[str, Any], *, project_id: Optional[str] = None, actor_username: str = "system", actor_role: str = "collaborator") -> Dict[str, Any]` — blocks non-admin edit of `is_builtin=1` (`TemplatePermissionError`), increments `version`, handles `is_default` atomically.
  - `set_default_template(template_id: str, project_id: str, *, target_persona: Optional[str] = None, doc_role: Optional[str] = None, actor_username: str = "system", actor_role: str = "collaborator") -> Dict[str, Any]` — `with atomic_txn():` clears siblings for `(proj, eff_persona, eff_doc_role)` and sets target `is_default=1`.
  - `clone_template(template_id: str, target_project_id: str, new_template_key: str, *, new_title: Optional[str] = None, actor_username: str = "system") -> Dict[str, Any]` — copies row + jailed binary blob into `target_project_id` with `is_builtin=0`, `is_default=0`, `version=1`.
  - `delete_hub_template(template_id: str, *, project_id: Optional[str] = None, actor_role: str = "collaborator") -> Dict[str, Any]` — rejects `is_builtin=1` with `TemplatePermissionError("builtin_template_protected")`, deletes DB row, best-effort removes jailed blob.
  - `read_template_bytes(template: Dict[str, Any]) -> Tuple[bytes, str, str]` — returns `(content_bytes, media_type, filename)`.
  - `render_template_export(template: Dict[str, Any], *, title: str = "", variables: Optional[Dict[str, Any]] = None, markdown_content: str = "", rows: Optional[List[Dict[str, Any]]] = None, sections: Optional[Dict[str, str]] = None, output_format: str = "native") -> Tuple[bytes, str, str]` — delegates to:
    - `render_docx_template(...)` (handles `{{var}}` split across multiple XML runs in paragraphs/tables/headers/footers, preserving run 0 formatting, clearing tail runs; inserts rows cloning style attributes)
    - `render_xlsx_template(...)` (loads workbook `data_only=False`, writes starting at `data_start_row` without clobbering formula summary rows or merged non-anchor cells, maps keys by `canonical_field` → exact header → normalized EN/VI/JA header, applies `sanitize_spreadsheet_cell()` to **every** written string)
    - `render_markdown_template(...)` (substitutes `{{vars}}`, injects sections, runs `strip_external_markdown_images()`)
    - `render_csv_template(...)` (exact template headers, `sanitize_spreadsheet_cell()` on every cell)
  - `format_template_prompt_block(template_markdown: Optional[str], template_schema: Optional[Dict[str, Any]], *, nonce: str) -> str` — builds nonce-wrapped mandatory structure block after `strip_prompt_injection_delimiters()`.
  - `format_template_record(row: Dict[str, Any], *, include_body: bool = False) -> Dict[str, Any]` — strips raw OS paths, parses `variables_json`/`tags_json`/`schema_json`, returns `schema_summary`.

#### B. `src/projectbrain/graphify_engine/qc_compare.py`
- **Exceptions:** `QcCompareError(Exception)`, `QcCompareValidationError(QcCompareError)`, `QcCompareNotFoundError(QcCompareError)`
- **Constants:**
  - `MULTILINGUAL_HEADER_ALIASES: Dict[str, Tuple[str, ...]]` — exact EN/VI/JA dictionary from spec §5.1.
  - `PRIORITY_NORMALIZATION: Dict[str, str]` (`critical/urgent/khẩn/緊急` → `P0`, `high/cao/高` → `P1`, `medium/trung bình/中` → `P2`, `low/thấp/低` → `P3`).
  - `MIN_COMPARE_SOURCES = 2`, `MAX_COMPARE_SOURCES = 20`, `MAX_SET_TESTCASES = 2000`.
- **Key Functions:**
  - `normalize_header_token(raw: str) -> str` (Unicode NFKC, lowercase, strip diacritics, collapse whitespace/newlines)
  - `detect_canonical_header_map(headers: Sequence[str]) -> Dict[int, str]`
  - `parse_testcase_file(filename: str, data: bytes, *, author_member: str, sheet_name: Optional[str] = None, header_row: Optional[int] = None) -> Tuple[List[Dict[str, Any]], Dict[str, str], List[str]]` — supports `.xlsx`, `.csv` (BOM/delimiter sniff/UTF-8-SIG→CP932→CP1252), `.json`, `.md` (markdown tables or numbered headings), `.docx` (tables). Validates `validate_upload_bytes` + `_assert_no_office_macros`.
  - `normalize_testcase_item(raw: Dict[str, Any], *, author_member: str, source_row_index: int = 0) -> Optional[Dict[str, Any]]` (canonical schema per spec §4.4; skips completely empty rows, synthesizes title from first step with warning if title missing)
  - `compare_testcase_sources(sources: List[Dict[str, Any]], *, similarity_threshold: float = 0.65, match_strategy: str = "hybrid_deterministic", use_llm_tiebreak: bool = False, llm_caller: Optional[Callable] = None) -> Dict[str, Any]` — **order-invariant** union-find clustering (sort normalized keys deterministically before union); `case_id` match requires `title_sim >= 0.40` (prevents sequential `TC-01` collisions); hybrid score `S = 0.55*title_sim + 0.25*expected_sim + 0.20*steps_sim` where `*_sim = 0.5*SequenceMatcher + 0.5*token_jaccard`; within-member dup threshold `0.88`; cluster classification `consensus` / `conflict` / `unique` / `duplicate` with `field_diffs[]`; returns `members`, `summary_metrics` (`agreement_score`, `pairwise_overlap`, `member_coverage`, `priority_distribution`, counts), `clusters`, `warnings`.
  - CRUD & Persistence (project-root tables):
    - `save_testcase_set(...) -> Dict[str, Any]`
    - `list_testcase_sets(project_id, *, branch=None, author_member=None, source_type=None, limit=50) -> List[Dict[str, Any]]`
    - `get_testcase_set(project_id, set_id) -> Dict[str, Any]`
    - `delete_testcase_set(project_id, set_id) -> bool`
    - `save_comparison(...) -> Dict[str, Any]`
    - `list_comparisons(project_id, *, branch=None, status=None, limit=50) -> List[Dict[str, Any]]` (omits heavy `clusters_json`)
    - `get_comparison(project_id, comparison_id) -> Dict[str, Any]`
    - `apply_comparison_resolutions(project_id, comparison_id, resolutions: List[Dict[str, Any]], *, actor_username: str) -> Dict[str, Any]`
    - `merge_comparison_golden_suite(project_id, comparison_id, *, merged_title: Optional[str] = None, include_unanimous: bool = True, include_unique: bool = True, default_conflict_strategy: str = "highest_priority", push_to_cycle_id: Optional[str] = None, actor_username: str = "system") -> Dict[str, Any]` — atomic status transition + `qc_testcase_sets` row (`source_type='merged_golden'`) + optional `qc_uat.add_uat_execution()` push.
    - `delete_comparison(project_id, comparison_id) -> bool`
  - Export:
    - `export_comparison_xlsx(comparison: Dict[str, Any], *, template: Optional[Dict[str, Any]] = None, include_merged_only: bool = False) -> bytes` — multi-sheet (`Summary`, `Overlap Matrix`, `Conflicts`, `Coverage Gaps`, `Merged Suite`) OR delegates to `template_hub.render_xlsx_template()` when uploaded QC template provided. All data cells pass `sanitize_spreadsheet_cell()`.
    - `export_comparison_markdown(comparison: Dict[str, Any], *, include_merged_only: bool = False) -> str`

#### C. `src/projectbrain/graphify_engine/translator.py`
- **Exceptions:** `TranslatorError(Exception)`, `TranslatorValidationError(TranslatorError)`, `TranslatorNotFoundError(TranslatorError)`
- **Constants:**
  - `SUPPORTED_LANG_CODES = frozenset({"auto", "vi", "en", "ja", "ko", "zh"})`
  - `BCP47_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")`
  - `TONE_PRESETS = ("technical_spec", "business_pm", "qa_testcase", "natural_general")`
  - `ALLOWED_TRANSLATE_EXTENSIONS = frozenset({".docx", ".xlsx", ".md", ".txt", ".csv", ".pdf", ".pptx"})`
  - `MAX_TEXT_CHARS = 200_000`, `MAX_GLOSSARY_IMPORT_ROWS = 5000`
- **Key Functions:**
  - `get_translation_artifacts_root() -> Path`
  - `validate_lang_code(code: str, *, allow_auto: bool = False) -> str`
  - `detect_source_language(text: str) -> str` (lightweight script/diacritic heuristic: Hiragana/Katakana→`ja`, Hangul→`ko`, CJK-only→`zh`, Vietnamese diacritics→`vi`, else `en`)
  - **Shielding & Glossary:**
    - `shield_protected_spans(text: str, *, dnt_terms: Sequence[Dict[str, Any]] = ()) -> Tuple[str, Dict[str, str]]` — shields fenced code blocks, inline code, URLs, HTML comments, `{{placeholders}}`, and `do_not_translate=1` glossary terms (longest-first, Unicode-aware boundary) with `[[PB_KEEP_N]]` / `[[PB_DNT_N]]`.
    - `restore_protected_spans(text: str, token_map: Dict[str, str]) -> Tuple[str, List[str]]` — returns `(restored_text, missing_tokens)`.
    - `match_glossary_terms(project_id: str, text: str, *, source_lang: str, target_lang: str, domain_role: str = "general") -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]` — returns `(dnt_terms, translatable_terms)` with DNT strictly overriding translatable terms & longest-phrase-first ordering.
    - `chunk_text_semantically(text: str, *, max_chars: Optional[int] = None) -> List[str]` (splits on headings → blank lines → sentences → hard boundary fallback, default `PB_TRANSLATE_CHUNK_CHARS=3000`).
    - `apply_offline_glossary_fallback(text: str, translatable_terms: Sequence[Dict[str, Any]]) -> Tuple[str, int]` — deterministic longest-first substitution without fabricating fake translations.
  - **Core Translation:**
    - `translate_text(project_id: str, text: str, *, source_lang: str = "auto", target_lang: str = "vi", tone_preset: str = "technical_spec", use_glossary: bool = True, preserve_markdown: bool = True, domain_role: str = "general", llm_caller: Optional[Callable] = None, provider_used: str = "", model_used: str = "") -> Dict[str, Any]` — handles chunking, nonce-wrapped prompt (`strip_prompt_injection_delimiters`), auto-continuation (max 2), mid-stream LLM failure partial fallback (`status="partial"`), `strip_external_markdown_images()`, `placeholder_restore_fallback` warning if any token missing, honest `local_offline_glossary` degradation (`INV-OFF-02`).
    - `translate_text_stream(...) -> AsyncIterator[Dict[str, Any]]` — yields `{"event": "meta"|"delta"|"done"|"error", ...}`.
    - `translate_file_bytes(project_id: str, filename: str, data: bytes, *, source_lang: str = "auto", target_lang: str = "vi", tone_preset: str = "technical_spec", output_mode: str = "replace", use_glossary: bool = True, translate_headers: bool = True, strict: bool = False, llm_caller: Optional[Callable] = None, ...) -> Dict[str, Any]` — format-preserving translators for:
      - `.docx` (paragraphs, nested tables, headers/footers; `replace` or `bilingual_side_by_side`)
      - `.xlsx` (skip numbers/dates/bools/formulas `cell.data_type=='f'`; only write top-left anchor of merged cells; sanitize sheet names `<=31` chars deduped; neutralize **any** LLM-emitted string starting with `=`, `+`, `-`, `@`, `\t`, `\r` via `sanitize_spreadsheet_cell()` while keeping original formulas untouched!)
      - `.md` / `.txt` (shielding + semantic chunks)
      - `.csv` (preserve delimiter/quoting + CWE-1236)
      - `.pdf` (`pdfplumber` with `pypdf` fallback; warns `pdf_extracted_markdown_mode`, and `pdf_no_extractable_text_ocr_required` for image-only PDFs or `422` when `strict=true`)
      - `.pptx` (slides, text frames, tables, speaker notes; `replace` or `markdown`)
    - Persists output artifact into `PB_TRANSLATION_ARTIFACTS_DIR/<project_slug>/<uuid4_hex><ext>` via `resolve_project_jailed_path(..., allow_subdirs=False)` and inserts/updates `translation_jobs`.
  - **Glossary & Job CRUD:**
    - `list_glossary_terms(...)`, `upsert_glossary_term(...)`, `update_glossary_term(...)`, `delete_glossary_term(...)`
    - `import_glossary_file(project_id, filename, data, *, actor_username) -> Dict[str, Any]` (`.csv`/`.json`, UTF-8, NUL rejection, max 5,000 rows)
    - `export_glossary_bytes(project_id, *, fmt: str = "csv") -> Tuple[bytes, str, str]` (`.csv` CWE-1236 sanitized or `.json`)
    - `create_translation_job(...)`, `list_translation_jobs(...)`, `get_translation_job(...)`, `read_job_artifact_bytes(project_id, job_id) -> Tuple[bytes, str, str]`

### 4.2 Wave 2 AI Bugfix, Security Guards & Alias (`BUILD-AI-TPL-FIX`)
1. **`src/projectbrain/ai/runtime_settings.py`:**
   - Add `template_markdown: Optional[str] = None, template_schema: Optional[Dict[str, Any]] = None` to:
     - `synthesize_local_pm_doc(...)` (line 2488) — when supplied, deterministically renders retrieved memories/graph nodes under parsed template headings/tables/columns (`INV-OFF-01`).
     - `_build_pm_doc_prompt(...)` (line 3711) — injects nonce-wrapped `MANDATORY OUTPUT STRUCTURE` block via `strip_prompt_injection_delimiters()` (lazy-calling `template_hub.format_template_prompt_block` with clean inline fallback if import unavailable).
     - `run_pm_doc_generation(...)` (line 4438) — forwards both kwargs to `synthesize_local_pm_doc` (lines 4481, 4522, 4601, 4698) and `_build_pm_doc_prompt` (line 4513).
     - `_stream_rag_or_doc(...)` (line 4934) — forwards both kwargs to `_build_pm_doc_prompt` (line 5068) and `synthesize_local_pm_doc` (line 5205).
     - `run_pm_doc_generation_stream(...)` (line 5326) — forwards both kwargs to `_stream_rag_or_doc`.
2. **`src/projectbrain/server/routes/pm.py`:**
   - Add `template_id: Optional[str] = None` to `PMDocRequest` (line 135).
   - In `_prepare_pm_doc_context()` (line 2181), resolve `tpl_row` via `template_hub.resolve_effective_template(base_proj, template_id=req.template_id, template_key=eff_key, target_persona=eff_persona, doc_role=req.doc_role)` (falling back to existing `_load_document_template()` if lookup errors).
   - Parse `template_schema` dict safely from `(tpl_row or {}).get("schema_json")` and pass **both** `"template_markdown"` and `"template_schema"` inside `_filter_supported_kwargs(...)` at lines 2646–2659 (`/generate-doc`) and 2810–2824 (`/generate-doc/stream`).
   - Add `"template_applied": {"id": ..., "template_key": ..., "title": ..., "format_type": ..., "version": ...} | None` to `/generate-doc` response and `/generate-doc/stream` `meta` & `done` events.
   - Update `_render_extended_local_pm_doc()` (line 1335) to preserve `template_markdown` heading structure cleanly when `provider_used == "local_rag"`.
3. **`src/projectbrain/server/security_guards.py`:**
   - Add `MACRO_OFFICE_EXTENSIONS: frozenset[str] = frozenset({".docm", ".xlsm", ".pptm", ".dotm", ".xltm", ".potm"})`.
   - Add `validate_no_office_macros(filename: str, data: bytes) -> None`: rejects any extension in `MACRO_OFFICE_EXTENSIONS` and inspects ZIP entries in `.docx`/`.xlsx`/`.pptx` rejecting any entry whose lowercase basename is `vbaproject.bin` or ends with `.bin` inside `word/`/`xl/`/`ppt/` macro paths (`HTTP 400`, `detail={"error": "macros_forbidden", "message": "Macro-enabled Office files are forbidden."}`).
   - Call `validate_no_office_macros(filename, raw)` inside `validate_upload_bytes()` (line 359 area, for `_OFFICE_ZIP_EXTENSIONS` and early-check before allowlist error message so macro uploads return clear `macros_forbidden`).
   - Export `MACRO_OFFICE_EXTENSIONS` and `validate_no_office_macros` in `__all__`.
4. **`src/projectbrain/gateway/presets.py`:**
   - Line 278: add `"tester": "qc"` to `_PRESET_ALIASES`.
5. **`src/projectbrain/server/routes/auth.py`:**
   - Add `_normalize_persona_alias(persona: str) -> str` delegating to `_PRESET_ALIASES` (`"tester"` → `"qc"`).
   - Apply at persona validation/lookup lines 858, 865, 2089, 2362, 2385, 2403, 3097 (keeping `PERSONA_CAPABILITIES` keys untouched!).
   - Note: `PERSONA_DEFAULT_ROUTES["qc"]` is already `"/app/qa/workbench"` (line 121).

### 4.3 Wave 2 REST Routers & RBAC Matrix

> **Global Security Rule:** Every route enforces `auth._require_capability(...)`, blocks `client` (`portal:only`) with HTTP `403`, enforces `INV-RBAC-02` (`kb_reader`, `doc_reader`, `auditor`, `trainee` cannot mutate), and sets safe download headers (`Content-Disposition: attachment; filename="<sanitized>"`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox`) on every file response.

#### A. `src/projectbrain/server/routes/templates.py` (`APIRouter(prefix="/templates", tags=["templates"])`)
| Method & Path | Role / Cap | Key Request Fields / Query | Status & Response |
|---|---|---|---|
| `GET /templates` | `reader` (non-client) | `project_id?`, `category?`, `doc_role?`, `format_type?`, `target_persona?`, `include_global=true`, `active_only=true`, `q?` | `200 {project_id, total, templates: [...]}` |
| `GET /templates/{template_id}` | `reader` (non-client) | `project_id?` | `200 {template: {...}}` (incl. `markdown_template`, `schema_json`, `sample_preview_md`); `404` |
| `POST /templates/upload` | `collaborator` + `doc:write` (`__global__`=`admin`) | multipart: `project_id`, `template_key?`, `title`, `target_persona="ba"`, `category="ba"`, `doc_role="spec"`, `description=""`, `tags_json="[]"`, `is_default=false`, `sheet_name?`, `header_row?`, `file` | `201 {template, schema_json, sample_preview_md, warnings}`; `400` (`macros_forbidden`/Zip-Slip/ext/size) |
| `POST /templates` | `collaborator` + `doc:write` (`__global__`=`admin`) | `CreateMarkdownTemplateRequest` | `201 {template}`; `400` |
| `PUT /templates/{template_id}` | `collaborator` + `doc:write` (`__global__`=`admin`) | `UpdateTemplateRequest` | `200 {template}`; `403` (`builtin_template_protected`); `404` |
| `POST /templates/{template_id}/set-default` | `collaborator` + `doc:write` (`__global__`=`admin`) | `SetDefaultTemplateRequest {project_id, target_persona?, doc_role?}` | `200 {template}`; atomic `INV-DB-04` |
| `POST /templates/{template_id}/clone` | `collaborator` + `doc:write` | `CloneTemplateRequest {project_id, new_template_key, new_title?}` | `201 {template}` |
| `GET /templates/{template_id}/download` | `reader` + `export:download` (non-client) | `project_id?` | `200` `StreamingResponse` (safe headers) |
| `POST /templates/{template_id}/render-export` | `reader` + `export:download` (non-client) | `RenderExportRequest {project_id, title?, variables?, markdown_content?, rows?, sections?, output_format="native"}` | `200` `StreamingResponse` (CWE-1236, safe headers); `400`/`404` |
| `DELETE /templates/{template_id}` | `collaborator` + `doc:write` (`__global__`=`admin`) | `project_id?` | `200 {status:"deleted", id}`; `403` (`builtin_template_protected`); `404` |

**Compatibility Sync (`src/projectbrain/server/routes/docs_governance.py`):**
- Add `_enrich_template_compat(item: Dict[str, Any]) -> Dict[str, Any]` inside `GET /dms/templates` (line 1261) returning all existing keys verbatim **plus** `format_type`, `category`, `is_default` (bool), `is_active` (bool), `version` (int), `schema_json` (dict), `tags` (list), `original_filename`, `file_size_bytes` (int) — never leaking `file_storage_key` or OS paths.

#### B. `src/projectbrain/server/routes/qa_uat.py` + `src/projectbrain/graphify_engine/qc_uat.py`
- **`qc_uat.py`:** Add optional `template_schema_prompt: Optional[str] = None` kwarg to `suggest_testcases_from_diff()` (line 1884); append nonce-wrapped directive when non-empty.
- **`qa_uat.py` Additive Updates on Existing Endpoints:**
  - `GenerateTestcasesRequest` (line 142): add `template_id: Optional[str] = None`, `template_key: Optional[str] = None`, `save_as_set: bool = False`, `set_title: Optional[str] = None`, `author_member: Optional[str] = None`. Resolve template (if given or project default for `(qc, test_plan)`), forward `template_schema_prompt`, optionally save `qc_testcase_sets`, return additive `template_applied` & `saved_set_id`.
  - `ExportTestcasesXlsxRequest` (line 163): add `template_id: Optional[str] = None`, `template_key: Optional[str] = None`, `include_extra_fields: bool = True`. If resolved template has `format_type == "xlsx"`, delegate to `template_hub.render_xlsx_template()`; else existing `_build_testcases_xlsx()`.
- **`qa_uat.py` New Endpoints (on existing `/qa` router):**
  - `GET /qa/testcase-sets`, `GET /qa/testcase-sets/{set_id}`, `POST /qa/testcase-sets` (`201`), `POST /qa/testcase-sets/upload` (`201` multipart), `DELETE /qa/testcase-sets/{set_id}`
  - `POST /qa/compare` (`201`, accepts JSON body **or** multipart `meta_json` + repeated `files` + `authors_json`, rate-limited when `use_llm_tiebreak=true`, enforces `2..20` sources)
  - `GET /qa/comparisons`, `GET /qa/comparisons/{comparison_id}`, `PATCH /qa/comparisons/{comparison_id}/resolutions`, `POST /qa/comparisons/{comparison_id}/merge`, `POST /qa/comparisons/{comparison_id}/export` (`xlsx`/`md`/template-filled, safe headers, CWE-1236), `DELETE /qa/comparisons/{comparison_id}`
  - Pydantic models: `CreateTestcaseSetRequest`, `CompareTestcasesRequest`, `PatchResolutionsRequest`, `MergeComparisonRequest`, `ExportComparisonRequest`.

#### C. `src/projectbrain/server/routes/translate.py` (`APIRouter(prefix="/translate", tags=["translate"])`)
- Rate limiter: dedicated `SlidingWindowRateLimiter` keyed by `(username_or_ip, "translate_text" | "translate_file")`, returning HTTP `429` with `Retry-After`.
- Pydantic models: `TranslateTextRequest`, `TranslateDmsDocRequest`, `GlossaryTermRequest`.
- Endpoints:
  - `POST /translate` (`reader` + `copilot:ask`, non-client; blocks `save_job=true` for `auditor`/`trainee`/`kb_reader`/`doc_reader`!)
  - `POST /translate/stream` (`text/event-stream` SSE: `meta` → `delta` → `done`/`error`, disconnect check via `await request.is_disconnected()`)
  - `POST /translate/file` (multipart; `.docx`/`.xlsx`/`.md`/`.txt`/`.csv`/`.pdf`/`.pptx`; `output_mode`: `replace`|`bilingual_side_by_side`|`markdown`; returns `job_id`, `download_url`, previews, warnings)
  - `POST /translate/dms-doc` (`reader` + `copilot:ask`; `save_as_doc=true` requires `collaborator` + `doc:write` and blocks restricted roles; calls `sources._enforce_doc_access(proj, req.doc_key, account=account, branch=req.branch, source_id=req.source_id, approved_only=is_trainee)` **before** reading content; when `save_as_doc=true`, calls `doc_versioning.ingest_document_versioned(..., language=req.target_lang, translation_source_ref=f"{req.doc_key}@{eff_src}:{resolved_ver}")`)
  - `GET /translate/jobs`, `GET /translate/jobs/{job_id}` (caller-scoped for `trainee`/`doc_reader`/`kb_reader`; all project jobs for `member`/`lead`/`admin`)
  - `GET /translate/jobs/{job_id}/download` (`reader` + `export:download`, jailed artifact read, safe headers)
  - `GET /translate/glossary`, `POST /translate/glossary` (`201`, `collaborator` + `doc:write`), `PUT /translate/glossary/{term_id}`, `DELETE /translate/glossary/{term_id}`, `POST /translate/glossary/import` (multipart `.csv`/`.json`), `GET /translate/glossary/export` (`csv`|`json`, CWE-1236, safe headers).
- LLM caller resolution reuses `qa_uat._resolve_qa_llm_caller` logic (or calls `runtime_settings.get_effective_ai_settings()` directly with clean offline fallback returning `(None, None)` when unreachable).

---

## 5. Exact Frontend Module & Navigation Contracts

### 5.1 New Modules (`window.PB*` Globals — Air-Gap, Zero-Animation, `PBWorkbench.escapeHTML`)
| File | Global Export | Exports | Route / Host Section |
|---|---|---|---|
| `src/projectbrain/server/static/modules/qc_compare.js` | `window.PBQcCompare` | `{ init, onActivate, mountEmbedded, openComparison, refreshSets }` | `/app/qa/compare` (`#qcCompareTab`) + embedded sub-tab inside `qc_workbench.js` |
| `src/projectbrain/server/static/modules/translator_studio.js` | `window.PBTranslatorStudio` | `{ init, onActivate, translateText, switchSubTab, refreshHistory }` | `/app/translate` (`#translationStudioTab`) |
| `src/projectbrain/server/static/modules/template_hub.js` | `window.PBTemplateHub` | `{ init, onActivate, loadTemplates, openUploadModal, previewTemplate }` | `/app/templates` (`#templateHubTab`) |

Each module registers via `PBWorkbench.registerTabHooks('<tabId>', onActivate)` and subscribes via `PBWorkbench.subscribeContext(...)`, matching `qc_workbench.js:1811–1834`. Zero inline `on*=` attributes; all listeners attached with `addEventListener`.

### 5.2 Existing Module Extensions
- **`modules/qc_workbench.js`:** Add `compare` to allowed `tabParam` list (line 1784), mount `window.PBQcCompare.mountEmbedded(...)` (lazy `import('./qc_compare.js')`) when `Compare` sub-tab active, add template selector in Diff-to-Testcase generator & export.
- **`modules/spec_studio.js`:** Render `format_type`, `is_default`, `version` badges from enriched `GET /dms/templates` (line 519), send `template_id` in `/pm/generate-doc` payload (line 588), add "Export Native Format" button invoking `POST /templates/{id}/render-export`.
- **`modules/pm_copilot.js`:** Fetch project templates from `GET /templates?project_id=...`, merge with `PM_DOC_TEMPLATES` fallback (line 471), send `template_id` in Tab 2 (`/pm/generate-doc/stream`, line 2891) and Tab 3 (`/qa/generate-testcases`, line 3043 & `/qa/export-testcases-xlsx`, line 3198), add "Export via Template" button in Tab 2 and "Save as Member Set" + template selector in Tab 3.
- **`modules/i18n.js`:** Add VI/EN/JA dictionary keys for promoted nav section (`quality_assurance`), Compare, Translation Studio, and Template Hub labels.
- **`modules/persona_nav.js`:**
  - Add `quality_assurance` section to `CORE_NAV_SECTIONS` (between `knowledge_base` and `automation`, `vi: 'Kiểm thử & Công cụ'`, `en: 'Quality & Tools'`) with items:
    `btnTabQcWorkbench`, `btnTabQcCompare`, `btnTabQcUat`, `btnTabQcRca`, `btnTabTranslate`, `btnTabTemplates`.
  - Remove `btnTabQcUat`, `btnTabQcWorkbench`, `btnTabQcRca` from `SECONDARY_NAV_ORDER` (leaving exact 6 items: `btnTabCompare`, `btnTabClientPortal`, `btnTabPmReleaseHub`, `btnTabBaWorkspace`, `btnTabBaRtm`, `btnTabBaSpecStudio`).
  - Update `PERSONA_META.qc.defaultRoute = '/app/qa/workbench'`; `SHORT_ROLE_LABELS.qc = { vi: 'QC / Tester', en: 'QC / Tester' }`; `PERSONA_META.qc.labels = { vi: 'Kiểm thử (QC / Tester)', en: 'QC / Tester' }`.
  - Normalize `'tester'` → `'qc'` inside `resolveEffectiveRole()`.
  - Keep `AUDITOR_ALLOWED_IDS`, `TRAINEE_ALLOWED_IDS`, `KB_READER_ALLOWED_IDS`, `DOC_READER_ALLOWED_IDS`, and `CLIENT_STANDALONE_ITEM` unchanged (`INV-RBAC-02`).
- **`index.html`:** Add 3 sidebar links (`btnTabQcCompare`, `btnTabTranslate`, `btnTabTemplates`) and 3 `<section class="tab-content">` hosts (`qcCompareTab`, `translationStudioTab`, `templateHubTab`).
- **`app.js`:** Add 3 `ROUTES` entries near line 765 (`/app/qa/compare`, `/app/translate`, `/app/templates`).
- **`style.css`:** Append `.qcc-*`, `.trs-*`, `.tph-*` utility classes cleanly at EOF (zero `@keyframes`, zero `animation:`, zero external URLs, balanced `{}`).
- **`tests/test_ges_ui_cleanup.py`:**
  - Update `SECONDARY_DRAWER_IDS` to the 6 remaining IDs (remove `btnTabQcUat`, `btnTabQcWorkbench`, `btnTabQcRca`).
  - Assert `"quality_assurance"` exists in `CORE_NAV_SECTIONS` and contains all 6 promoted/new IDs.
  - Assert `PERSONA_META.qc.defaultRoute === '/app/qa/workbench'` and `QC / Tester` label.
  - Add `modules/qc_compare.js`, `modules/translator_studio.js`, `modules/template_hub.js`, `modules/qc_workbench.js`, `modules/spec_studio.js` to `test_touched_js_files_pass_node_syntax_check`.

---

## 6. Parallel Execution DAG & Strictly Disjoint File Ownership

```mermaid
flowchart TD
    subgraph W1["Wave 1: WAVE1-FOUNDATION (4 Parallel Disjoint Slices)"]
        DB["BUILD-DB\n021 SQL + db.py + tenant_manager.py"]
        TPLE["BUILD-TPL-ENGINE\ngraphify_engine/template_hub.py"]
        QCE["BUILD-QC-COMPARE-ENGINE\ngraphify_engine/qc_compare.py"]
        TRE["BUILD-TRANSLATE-ENGINE\ngraphify_engine/translator.py"]
    end

    CP1["Checkpoint 1: Dual-dialect schema + pure engine imports clean"]

    subgraph W2["Wave 2: WAVE2-API-AND-AI (4 Parallel Disjoint Slices)"]
        AIFIX["BUILD-AI-TPL-FIX\nruntime_settings + pm + security_guards + presets + auth"]
        TPLR["BUILD-TPL-ROUTES\nroutes/templates.py + routes/docs_governance.py"]
        QCR["BUILD-QC-ROUTES\nroutes/qa_uat.py + graphify_engine/qc_uat.py"]
        TRR["BUILD-TRANSLATE-ROUTES\nroutes/translate.py"]
    end

    CP2["Checkpoint 2: Backend routers + template bugfix + RBAC/guards ready"]

    subgraph W3["Wave 3: WAVE3-WIRING-AND-UI (4 Parallel Disjoint Slices)"]
        WIRE["BUILD-API-WIRING\nserver/api.py"]
        UIQC["BUILD-UI-QC-COMPARE\nqc_compare.js + qc_workbench.js"]
        UITR["BUILD-UI-TRANSLATOR\ntranslator_studio.js"]
        UITPL["BUILD-UI-TEMPLATE-HUB\ntemplate_hub.js + spec_studio.js"]
    end

    CP3["Checkpoint 3: API mounted + standalone UI modules syntax-clean"]

    subgraph W4["Wave 4: WAVE4-SHELL-INTEGRATION (2 Parallel Disjoint Slices)"]
        SHELL["BUILD-UI-SHELL\nindex.html + app.js + persona_nav.js + style.css + test_ges_ui_cleanup.py"]
        COPI["BUILD-UI-COPILOT-AND-I18N\npm_copilot.js + i18n.js"]
    end

    CP4["Checkpoint 4: Full SPA integrated + UI cleanup tests pass"]

    subgraph S4["Stage 4: TEST-01..04 (Parallel Tests + Full Regression)"]
        T1["TEST-01\ntests/test_qc_compare.py"]
        T2["TEST-02\ntests/test_translator_studio.py"]
        T3["TEST-03\ntests/test_template_hub.py"]
        T4["TEST-04\nRegression + node --check + test_report.json"]
    end

    DB --> CP1
    TPLE --> CP1
    QCE --> CP1
    TRE --> CP1
    CP1 --> AIFIX
    CP1 --> TPLR
    CP1 --> QCR
    CP1 --> TRR
    AIFIX --> CP2
    TPLR --> CP2
    QCR --> CP2
    TRR --> CP2
    CP2 --> WIRE
    CP2 --> UIQC
    CP2 --> UITR
    CP2 --> UITPL
    WIRE --> CP3
    UIQC --> CP3
    UITR --> CP3
    UITPL --> CP3
    CP3 --> SHELL
    CP3 --> COPI
    SHELL --> CP4
    COPI --> CP4
    CP4 --> T1
    CP4 --> T2
    CP4 --> T3
    T1 --> T4
    T2 --> T4
    T3 --> T4
```

### Hybrid Execution Allocation & Security Locking
| Wave | Task ID | Files (Count) | Security-Sensitive? | Recommended Channel / Model |
|---|---|---|---|---|
| Wave 1 | `BUILD-DB` | 3 | Medium (schema/tenant isolation) | Channel B `invoke_subagent(Model="inherit")` (`gemini-4-helium`) or `lan/qwen4-coding` (`$0.00` non-security) |
| Wave 1 | `BUILD-TPL-ENGINE` | 1 | High (path jail, Zip/macro, CWE-1236) | Channel B `invoke_subagent(Model="pro")` (security/binary engine) |
| Wave 1 | `BUILD-QC-COMPARE-ENGINE` | 1 | Low (pure deterministic algo) | Channel C `lan/qwen4-coding` (`$0.00`) or Channel B `Model="inherit"` |
| Wave 1 | `BUILD-TRANSLATE-ENGINE` | 1 | High (LLM shielding, Excel formulas, jail) | Channel B `invoke_subagent(Model="pro")` |
| Wave 2 | `BUILD-AI-TPL-FIX` | 5 | **CRITICAL** (`security_guards.py`, `auth.py`, `presets.py`, `runtime_settings.py`) | **Rule 1 Locked: Channel B `invoke_subagent(Model="pro")` (NEVER OpenCode/Desktop)** |
| Wave 2 | `BUILD-TPL-ROUTES` | 2 | Medium (RBAC, upload, headers) | Channel B `invoke_subagent(Model="inherit")` |
| Wave 2 | `BUILD-QC-ROUTES` | 2 | Medium (RBAC, upload, export) | Channel B `invoke_subagent(Model="inherit")` |
| Wave 2 | `BUILD-TRANSLATE-ROUTES` | 1 | High (M9 DMS ACL, rate limit, SSE) | Channel B `invoke_subagent(Model="pro")` |
| Wave 3 | `BUILD-API-WIRING` | 1 | Low (2-line additive tuple) | Channel B `invoke_subagent(Model="inherit")` |
| Wave 3 | `BUILD-UI-QC-COMPARE` | 2 | Low (UI module + XSS escape) | Channel C `lan/qwen4-coding` (`$0.00`) or Channel B `Model="inherit"` |
| Wave 3 | `BUILD-UI-TRANSLATOR` | 1 | Low (UI module + SSE + XSS escape) | Channel C `lan/qwen4-coding` (`$0.00`) or Channel B `Model="inherit"` |
| Wave 3 | `BUILD-UI-TEMPLATE-HUB` | 2 | Low (UI module + XSS escape) | Channel C `lan/qwen4-coding` (`$0.00`) or Channel B `Model="inherit"` |
| Wave 4 | `BUILD-UI-SHELL` | 5 | Medium (nav/role clamping + CSP hygiene) | Channel B `invoke_subagent(Model="pro")` (5 files) |
| Wave 4 | `BUILD-UI-COPILOT-AND-I18N` | 2 | Low (additive dropdown & i18n keys) | Channel C `lan/qwen4-coding` (`$0.00`) or Channel B `Model="inherit"` |
| Stage 4 | `TEST-01..03` | 1 each | Low-Med | Channel C `opencode-go/hy4-flash` or Channel B `Model="inherit"` |
| Stage 4 | `TEST-04` | 0 (report) | Gate | Channel B `Model="inherit"` |

### Disjointness Proof Matrix (0 Overlaps Verified)
- **Wave 1 (`WAVE1-FOUNDATION`):** `migrations/021_*.sql`, `core/db.py`, `core/tenant_manager.py` ∩ `graphify_engine/template_hub.py` ∩ `graphify_engine/qc_compare.py` ∩ `graphify_engine/translator.py` = **∅**
- **Wave 2 (`WAVE2-API-AND-AI`):** `{runtime_settings.py, routes/pm.py, security_guards.py, gateway/presets.py, routes/auth.py}` ∩ `{routes/templates.py, routes/docs_governance.py}` ∩ `{routes/qa_uat.py, graphify_engine/qc_uat.py}` ∩ `{routes/translate.py}` = **∅**
- **Wave 3 (`WAVE3-WIRING-AND-UI`):** `{server/api.py}` ∩ `{qc_compare.js, qc_workbench.js}` ∩ `{translator_studio.js}` ∩ `{template_hub.js, spec_studio.js}` = **∅**
- **Wave 4 (`WAVE4-SHELL-INTEGRATION`):** `{index.html, app.js, persona_nav.js, style.css, test_ges_ui_cleanup.py}` ∩ `{pm_copilot.js, i18n.js}` = **∅**
- **Stage 4 (`TEST-01..04`):** `{test_qc_compare.py}` ∩ `{test_translator_studio.py}` ∩ `{test_template_hub.py}` ∩ `{read-only regression + docs/reports/test_report.json}` = **∅**

### 3-Stage Circuit Breaker Policy
- **Retry 0 (Primary):** Route per Hybrid Allocation table above (`lan/qwen4-coding` for eligible non-security `builder` slices, Channel B `inherit`/`pro` otherwise).
- **Stage 1 (`retry_count == 1`):** Exclusively AGY API — `invoke_subagent(Model="inherit")` (`gemini-4-helium`, `xhigh`) with narrowed failure trace & exact failing test.
- **Stage 2 (`retry_count == 2`):** Escalate to `invoke_subagent(Model="pro")` (`gemini-4-neon`, `high`) to resolve cross-file or contract defects.
- **Stage 3 (`retry_count == 3`):** Escalate to `invoke_subagent(Model="pro")` (`gemini-4-carbon`, `high`); if still failing, halt wave and escalate to Lead Orchestrator / human.

---

## 7. Detailed Task Breakdown & Acceptance Criteria

### Wave 1: `WAVE1-FOUNDATION` (Parallel)
- [ ] **`BUILD-DB`** (`migrations/021_qc_compare_translation_templates.sql`, `core/db.py`, `core/tenant_manager.py`) — Size: **M (3 files)**
  - **Acceptance Criteria:**
    - Migration `021` creates all 4 project-root tables & 7 indexes with pure ANSI DDL (`INV-DB-01`).
    - All 4 tables registered in `db._PROJECT_ROOT_TABLES` AND `tenant_manager._V2_PROJECT_ROOT_STATEMENTS` (`INV-DB-02`).
    - `_ensure_template_hub_columns_on_conn(conn, is_pg)` idempotently adds all 13 columns + `idx_doc_tpl_default` on SQLite & PG, preserves all 14 `__global__` builtin rows, called from `db.py:594` and `tenant_manager.py:1879` (`INV-DB-03`).
    - `drop_project_database()` cleans project-jailed blob directories best-effort (`INV-DB-05`).
  - **Verification:** `python3 -c "from projectbrain.core.db import db; db.connect(); db.run_migrations(); db.run_migrations()"` (twice, zero errors).
- [ ] **`BUILD-TPL-ENGINE`** (`graphify_engine/template_hub.py`) — Size: **S (1 file)**
  - **Acceptance Criteria:** Extracts `schema_json` for `.docx`/`.xlsx`/`.md`/`.txt`/`.csv`; jailed blob store via `resolve_project_jailed_path`; atomic `set_default_template()` inside `atomic_txn()`; builtin delete/edit protection; split-run `.docx` & style/formula-safe `.xlsx` rendering with CWE-1236; macro guard `_assert_no_office_macros()`.
  - **Verification:** `python3 -m py_compile src/projectbrain/graphify_engine/template_hub.py`.
- [ ] **`BUILD-QC-COMPARE-ENGINE`** (`graphify_engine/qc_compare.py`) — Size: **S (1 file)**
  - **Acceptance Criteria:** Multi-format parser (`.xlsx`/`.csv`/`.json`/`.md`/`.docx`) with EN/VI/JA header normalization, BOM/delimiter/encoding fallback, order-invariant union-find clustering (`TC-01` non-collision via `title_sim >= 0.40`), within-member dup detection, pairwise overlap matrix, agreement score, Golden Suite merge + optional UAT push, multi-sheet `.xlsx` & `.md` export (CWE-1236).
  - **Verification:** `python3 -m py_compile src/projectbrain/graphify_engine/qc_compare.py`.
- [ ] **`BUILD-TRANSLATE-ENGINE`** (`graphify_engine/translator.py`) — Size: **S (1 file)**
  - **Acceptance Criteria:** Glossary CRUD/CSV/JSON import-export (5,000-row cap, DNT precedence, longest-first Unicode matching), markdown/code/URL/placeholder shielding + restoration check, semantic chunking (`3000` chars + auto-continuation), format-preserving `.docx`/`.xlsx`/`.md`/`.txt`/`.csv`/`.pdf`/`.pptx` translation (original Excel formulas preserved; LLM formula strings neutralized via `sanitize_spreadsheet_cell()`), honest `local_offline_glossary` fallback & partial failure handling (`INV-OFF-02`).
  - **Verification:** `python3 -m py_compile src/projectbrain/graphify_engine/translator.py`.

#### Checkpoint 1: Foundation
- [ ] All 4 Wave 1 modules compile cleanly; double-running migration `021` on a temp SQLite DB succeeds with 14 builtin templates intact.

### Wave 2: `WAVE2-API-AND-AI` (Parallel; `depends_on: WAVE1-FOUNDATION`)
- [ ] **`BUILD-AI-TPL-FIX`** (`ai/runtime_settings.py`, `server/routes/pm.py`, `server/security_guards.py`, `gateway/presets.py`, `server/routes/auth.py`) — Size: **M (5 files)**
  - **Acceptance Criteria:**
    - `template_markdown` & `template_schema` accepted by all 5 functions and passed at all 7 internal call sites in `runtime_settings.py` (never dropped by `_filter_supported_kwargs` in `pm.py`); nonce-wrapped directive injected; `synthesize_local_pm_doc` obeys template headings deterministically (`INV-OFF-01`).
    - `PMDocRequest.template_id` added; project default resolution active; `template_applied` returned in sync & SSE `meta`/`done`.
    - `MACRO_OFFICE_EXTENSIONS` & `validate_no_office_macros()` reject `.docm`/`.xlsm`/`.pptm`/`.dotm`/`.xltm` and `vbaProject.bin` (`HTTP 400`, `error: "macros_forbidden"`).
    - `_PRESET_ALIASES["tester"] = "qc"` in `presets.py`; `_normalize_persona_alias()` active in `auth.py` without duplicating `PERSONA_CAPABILITIES` keys.
  - **Verification:** `.venv/bin/pytest tests/test_v31_contracts_and_guards.py tests/test_rag_context_and_accuracy.py tests/test_fallback_mcp.py -v`.
- [ ] **`BUILD-TPL-ROUTES`** (`server/routes/templates.py`, `server/routes/docs_governance.py`) — Size: **S (2 files)**
  - **Acceptance Criteria:** All 10 `/templates/*` endpoints implemented with RBAC (`INV-RBAC-02`, `INV-RBAC-03`), macro/Zip-Slip/size caps (`PB_TEMPLATE_MAX_MB`), safe download headers (`INV-SEC-05`), zero raw host paths; `GET /dms/templates` returns additive v2 typed metadata while preserving existing keys.
  - **Verification:** `python3 -m py_compile src/projectbrain/server/routes/templates.py src/projectbrain/server/routes/docs_governance.py`.
- [ ] **`BUILD-QC-ROUTES`** (`server/routes/qa_uat.py`, `graphify_engine/qc_uat.py`) — Size: **S (2 files)**
  - **Acceptance Criteria:** Optional `template_schema_prompt` in `qc_uat.suggest_testcases_from_diff`; additive `template_id`/`template_key`/`save_as_set`/`set_title`/`author_member` on `/qa/generate-testcases` & `/qa/export-testcases-xlsx`; all 12 new `/qa/testcase-sets*` & `/qa/compare*` routes implemented with RBAC, 2..20 source check, rate limit on `use_llm_tiebreak`, CWE-1236, safe download headers.
  - **Verification:** `.venv/bin/pytest tests/test_qa_uat_routes.py tests/test_qc_uat.py tests/test_qc_sanity_validator.py -v`.
- [ ] **`BUILD-TRANSLATE-ROUTES`** (`server/routes/translate.py`) — Size: **S (1 file)**
  - **Acceptance Criteria:** All 13 `/translate/*` endpoints implemented with `SlidingWindowRateLimiter` (`429` + `Retry-After`), SSE disconnect cancellation, `sources._enforce_doc_access(..., approved_only=is_trainee)` before reading DMS docs (`INV-SEC-06`), `doc_versioning.ingest_document_versioned(..., language=..., translation_source_ref=f"{doc_key}@{eff_src}:{resolved_ver}")`, caller-scoped job visibility for restricted roles, jailed `/download` with safe headers.
  - **Verification:** `python3 -m py_compile src/projectbrain/server/routes/translate.py`.

#### Checkpoint 2: API, AI & Security Guards
- [ ] Existing `test_qa_uat_routes.py`, `test_qc_uat.py`, `test_v31_contracts_and_guards.py`, `test_rag_context_and_accuracy.py`, and `test_fallback_mcp.py` pass without regressions.

### Wave 3: `WAVE3-WIRING-AND-UI` (Parallel; `depends_on: WAVE2-API-AND-AI`)
- [ ] **`BUILD-API-WIRING`** (`server/api.py`) — Size: **XS (1 file)**
  - **Acceptance Criteria:** `("templates", "", "templates")` and `("translate", "", "translate")` appended to `_V31_OPTIONAL_ROUTER_SPECS`; `create_app()` mounts `/templates/*` and `/translate/*`; `client` role remains blocked by default (`INV-RBAC-02`).
  - **Verification:** `python3 -c "from projectbrain.server.api import create_app; paths={r.path for r in create_app().routes}; assert '/templates/upload' in paths and '/translate/stream' in paths and '/qa/compare' in paths"`.
- [ ] **`BUILD-UI-QC-COMPARE`** (`static/modules/qc_compare.js`, `static/modules/qc_workbench.js`) — Size: **S (2 files)**
  - **Acceptance Criteria:** `window.PBQcCompare` implements upload/set/cycle/inline source picker, threshold slider, KPI strip, pairwise overlap matrix, side-by-side field-diff resolver, merge + UAT push + `.xlsx`/`.md`/template export; `qc_workbench.js` adds `Compare` sub-tab + template picker; zero inline `on*=`, zero CDN, zero animations, `escapeHTML` throughout.
  - **Verification:** `node --check src/projectbrain/server/static/modules/qc_compare.js && node --check src/projectbrain/server/static/modules/qc_workbench.js`.
- [ ] **`BUILD-UI-TRANSLATOR`** (`static/modules/translator_studio.js`) — Size: **S (1 file)**
  - **Acceptance Criteria:** `window.PBTranslatorStudio` implements 4 sub-tabs (Text SSE stream + offline banner, File replace/bilingual + download, DMS doc + ACL preview + save linked doc, Glossary CRUD/import/export + Job history); zero inline `on*=`, zero CDN, zero animations, `escapeHTML`.
  - **Verification:** `node --check src/projectbrain/server/static/modules/translator_studio.js`.
- [ ] **`BUILD-UI-TEMPLATE-HUB`** (`static/modules/template_hub.js`, `static/modules/spec_studio.js`) — Size: **S (2 files)**
  - **Acceptance Criteria:** `window.PBTemplateHub` implements filter bar, cards/table with badges, upload modal, schema inspector drawer, edit/clone/set-default/download/delete/test-render-export; `spec_studio.js` renders v2 template metadata + passes `template_id` + native format export button.
  - **Verification:** `node --check src/projectbrain/server/static/modules/template_hub.js && node --check src/projectbrain/server/static/modules/spec_studio.js`.

#### Checkpoint 3: API Wiring & Standalone UI Modules
- [ ] All Wave 3 JS modules pass `node --check`; OpenAPI routes expose `/templates/*`, `/translate/*`, `/qa/compare`, `/qa/testcase-sets`.

### Wave 4: `WAVE4-SHELL-INTEGRATION` (Parallel; `depends_on: WAVE3-WIRING-AND-UI`)
- [ ] **`BUILD-UI-SHELL`** (`static/index.html`, `static/app.js`, `static/modules/persona_nav.js`, `static/style.css`, `tests/test_ges_ui_cleanup.py`) — Size: **M (5 files)**
  - **Acceptance Criteria:**
    - `index.html` adds 3 sidebar links & 3 `<section>` hosts; `app.js` registers `/app/qa/compare`, `/app/translate`, `/app/templates`.
    - `persona_nav.js` promotes QC links + Translate + Templates into `CORE_NAV_SECTIONS` `quality_assurance`; `SECONDARY_NAV_ORDER` has exact 6 remaining IDs; `PERSONA_META.qc.defaultRoute = '/app/qa/workbench'`; `QC / Tester` label; `tester` normalized in `resolveEffectiveRole()`; restricted role sets unchanged.
    - `style.css` appends scoped classes only (balanced `{}` & zero `@keyframes`/`animation:`/`http(s)://`).
    - `tests/test_ges_ui_cleanup.py` updated per `INV-UI-04` and extended to `node --check` new JS files.
  - **Verification:** `.venv/bin/pytest tests/test_ges_ui_cleanup.py tests/test_ui_routing.py -v`.
- [ ] **`BUILD-UI-COPILOT-AND-I18N`** (`static/modules/pm_copilot.js`, `static/modules/i18n.js`) — Size: **S (2 files)**
  - **Acceptance Criteria:**
    - `pm_copilot.js` dynamically loads templates from `GET /templates?project_id=...`, sends `template_id` in Tab 2 & Tab 3, adds Tab 2 "Export via Template" and Tab 3 "Save as Member Set" + template-based Excel export.
    - `i18n.js` adds VI/EN/JA keys for `quality_assurance`, Compare, Translation Studio, and Template Hub.
  - **Verification:** `node --check src/projectbrain/server/static/modules/pm_copilot.js && node --check src/projectbrain/server/static/modules/i18n.js`.

#### Checkpoint 4: Full SPA Integration
- [ ] `tests/test_ges_ui_cleanup.py` and `tests/test_ui_routing.py` pass cleanly.

### Stage 4: Verification (`TEST-01..04`; `depends_on: WAVE4-SHELL-INTEGRATION`)
- [ ] **`TEST-01`** (`tests/test_qc_compare.py`) — Edge cases #1–#10, unit + API + full RBAC matrix + CWE-1236 + EN/VI/JA + order invariance + merge/UAT push + template-aware export.
- [ ] **`TEST-02`** (`tests/test_translator_studio.py`) — Edge cases #11–#20, text/SSE + shielding + DNT precedence + `.docx`/`.xlsx`/`.md`/`.txt`/`.csv`/`.pdf`/`.pptx` + formula preservation vs LLM neutralization + DMS ACL `403` + `translation_source_ref` staleness + offline/partial fallback + `429` rate limit.
- [ ] **`TEST-03`** (`tests/test_template_hub.py`) — Edge cases #21–#26, migration `021` idempotency + 14 builtins intact + upload/schema extraction + split-run `.docx` + `.xlsx` render + macro/Zip-Slip/XXE rejection + atomic `set-default` + builtin protection + spy-LLM `template_markdown`/`template_schema` bugfix (sync + stream + offline).
- [ ] **`TEST-04`** (Read-only execution + `docs/reports/test_report.json`) — Execute:
  ```bash
  .venv/bin/pytest \
    tests/test_qc_compare.py tests/test_translator_studio.py tests/test_template_hub.py \
    tests/test_ges_ui_cleanup.py tests/test_qa_uat_routes.py tests/test_qc_uat.py \
    tests/test_qc_sanity_validator.py tests/test_v31_contracts_and_guards.py \
    tests/test_ui_routing.py tests/test_ges_unified_doc_build.py tests/test_fallback_mcp.py \
    tests/test_rag_context_and_accuracy.py tests/test_search_performance_5k.py \
    tests/test_cross_project_doc_import.py -v
  ```
  Plus `node --check` on every new/modified `.js` file and `git diff --stat` audit confirming zero reverted hunks from §2.2.

---

## 8. Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Accidental hunk clobbering across 10 pre-modified files (`runtime_settings.py`, `pm.py`, `style.css`, `pm_copilot.js`, etc.) | High | Targeted `edit_file` hunks only; inspect `git diff` after each wave; never run `git checkout`/`restore`; `TEST-04` re-runs `test_rag_context_and_accuracy.py`, `test_ges_unified_doc_build.py`, `test_fallback_mcp.py`, `test_cross_project_doc_import.py`. |
| Unintended regression in `test_ges_ui_cleanup.py` or IAM tests | Medium | Keep `PERSONA_CAPABILITIES` dict keys unchanged (alias only); keep restricted sidebar sets unchanged; update `SECONDARY_DRAWER_IDS` atomically inside `BUILD-UI-SHELL`. |
| Excel/Word OOXML bombs, Zip-Slip, XXE, or hidden VBA macros | High | Enforce `validate_upload_bytes` + `validate_no_office_macros` (`vbaProject.bin` & `.docm`/`.xlsm`/`.pptm`) before touching `openpyxl`/`python-docx`; `resolve_project_jailed_path` on every disk read/write. |
| LLM emitting `=CMD|...` formula payloads into translated `.xlsx` | High | Preserve `=` formulas **strictly** when `source_cell.data_type == 'f'`; neutralize every LLM-returned string cell via `sanitize_spreadsheet_cell()` (`INV-SEC-03`). |
| PG vs SQLite DDL drift on `ALTER TABLE` or `ON CONFLICT` | Medium | Pure ANSI SQL in `021_*.sql`; `?` placeholders everywhere; Python idempotent upgrader checking `PRAGMA table_info` vs `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`; test double-run idempotency in `TEST-03` (and PG when `PG_TEST_URL` is configured). |
| Very large comparison/translation payloads exhausting memory or blocking event loop | Medium | Enforce `2..20` compare sources, `2000` cases/set, `200_000` text chars, `5000` glossary import rows, `PB_*_MAX_MB` caps; run CPU-bound Office parsing/rendering inside `asyncio.to_thread()`. |
| Missed call site in `runtime_settings.py` silent `template_markdown` drop | High | All 5 function signatures AND all 7 internal call sites (4481, 4513, 4522, 4601, 4698, 5068, 5205) explicitly listed and verified by spy-LLM test in `TEST-03`. |

---

## 9. Open Questions (Non-Blocking Defaults Applied)

1. **PDF Visual Layout Overlay:** Defaults to structured Markdown/DOCX extraction (`pdfplumber`/`pypdf`) with explicit UI warning `pdf_extracted_markdown_mode`. True visual PDF overlay requires a new dependency (`Ask First`).
2. **Trainee Sidebar Visibility for Translation Studio:** Defaults to keeping `TRAINEE_ALLOWED_IDS` unchanged in sidebar while permitting read-only non-persisting text translation via API (`copilot:ask`).
3. **Artifact Retention TTL:** Persisted `translation_jobs` binary artifacts stay inside the project jail until deleted or project dropped (matching `doc_blobs`). Follow-up retention cron can be scoped separately.
4. **LLM Semantic Tie-Break Default:** Multi-member comparison defaults to `hybrid_deterministic` (`use_llm_tiebreak=false`) for speed, order-invariance, and air-gap safety.

---

## 10. Definition of Done

- [ ] Migration `021` + triple registration + idempotent `document_templates` 13-column upgrader verified on double-run.
- [ ] All 5 `runtime_settings.py` signatures & 7 call sites + `pm.py` template resolution fixed and verified by spy-LLM tests (sync + stream + offline).
- [ ] All Pillar 1, 2, 3 REST endpoints implemented with exact RBAC, M9 DMS ACL, CWE-1236, Zip-Slip, macro blocking, and safe download headers.
- [ ] QC/Tester nav promoted (`quality_assurance` core section), `defaultRoute` = `/app/qa/workbench`, `tester` alias active, and Template Hub / Translation Studio / QC Compare UI modules wired cleanly.
- [ ] All 26 edge cases from spec §8 covered in `TEST-01..03` and passing in `TEST-04`, alongside all existing regression suites, `node --check`, balanced CSS, zero `@keyframes`/`animation:`, and zero CDN URLs.
- [ ] Zero regressions or reverted hunks in the 31 pre-existing modified + 7 untracked working-tree files.
