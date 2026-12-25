# Code Review Sign-Off: QC/Tester Re-Enablement & Multi-Member Test Case Compare, Translation Studio, and Dynamic Uploaded Template Hub

- **Feature ID:** `qc_compare_translation_templates`
- **Reviewer:** `code-reviewer` (`code-review-and-quality`)
- **Spec:** [qc_compare_translation_templates.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/qc_compare_translation_templates.spec.md)
- **Plan:** [qc_compare_translation_templates.plan.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/qc_compare_translation_templates.plan.md)
- **Test Report:** [test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/test_report.json) (218/218 passing after remediation — 61 new + 157 regression; 2 pre-existing/env failures in separate `test_qa_uat_routes.py` run verified non-regression)
- **Git HEAD SHA:** `0eca7a4db4896ac1ea51fe0a938b78ef2575e9b7`
- **Verdict:** `APPROVED` *(re-verified after all 4 P1 findings + key P2 items remediated; see Re-Verification Addendum below)*
- **Ready for Security Audit:** `YES`

---

## Executive Summary

All three requested pillars (QC/Tester nav promotion + multi-member EN/VI/JA comparison, air-gapped Translation Studio with glossary + format preservation + DMS ACL/staleness, and Dynamic Uploaded Template Hub + `template_markdown`/`template_schema` silent-drop fix) are substantially implemented, cleanly styled, air-gap compliant, and backed by 50 new passing tests plus 157 passing regression tests. Dual-dialect DDL, `?` placeholder discipline, CWE-1236 sanitization, VBA macro blocking, safe download headers, XSS escaping, and uncommitted-diff preservation all passed inspection.

However, this review issues **`CHANGES_REQUESTED`** due to **4 concrete `P1` defects**:
1. **Cross-project tenant isolation bypass** on 5 `/templates/*` endpoints when `project_id` is omitted by a wildcard-allowed account (`allowed_projects="*"`) governed by per-project `project_memberships`.
2. **Non-atomic partial push** in `merge_comparison_golden_suite()` when pushing merged test cases to a UAT cycle fails mid-loop.
3. **Streamed vs. final document divergence** in `pm_generate_doc_stream()` for extended local RAG doc types, plus **silent template drop** on invalid/missing explicit `template_id` in both `pm.py` and `qa_uat.py`.
4. **Lost-update race** in `apply_comparison_resolutions()` (read-modify-write outside `_project_root_txn()`).

Zero `P0` issues were found. Several `P2` maintainability, performance, and test-gap items are listed below for cleanup.

---

## 5-Axis Assessment

### 1. Correctness & Spec Alignment — **CHANGES REQUESTED (see P1-2, P1-3, P1-4)**
- **`runtime_settings.py` `template_markdown` / `template_schema` bugfix:** **PASS.** Verified in all 5 functions (`synthesize_local_pm_doc`:2755, `_build_pm_doc_prompt`:3999, `run_pm_doc_generation`:4743, `_stream_rag_or_doc`:5281, `run_pm_doc_generation_stream`:5686) and all 7 internal forwarding sites, with nonce-wrapped `<pb_template_schema_nonce_*>` prompt injection fencing and spy-LLM regression tests in `tests/test_template_hub.py:1260-1520`.
- **`tester -> qc` alias & QC nav promotion:** **PASS.** `gateway/presets.py:280` maps `"tester": "qc"` without duplicating `PERSONA_CAPABILITIES` keys; `server/routes/auth.py:138-142` normalizes via `_normalize_persona_alias()`; `persona_nav.js` promotes all 6 `quality_assurance` items out of `#gesMoreNavList`, restores `PERSONA_META.qc.defaultRoute` to `'/app/qa/workbench'`, labels `QC / Tester`, and keeps `SECONDARY_NAV_ORDER` at the exact 6 remaining items.
- **Multi-member compare order-invariance & multilingual headers:** **PASS.** `qc_compare.py` canonically sorts `prepped_sources` and all `entries` before deterministic union-find clustering, guards sequential `TC-01` ID collisions with `CASE_ID_MIN_TITLE_SIM`, disambiguates duplicate `author_member` labels, and classifies `consensus`/`conflict`/`unique`/`duplicate` accurately.
- **Format-preserving translation & DMS integration:** **PASS.** `translator.py` preserves Excel formulas (`data_type == 'f'`) untouched while applying `sanitize_spreadsheet_cell()` to every translated string, skips merged non-anchors, handles `.docx`/`.xlsx`/`.md`/`.txt`/`.csv`/`.pdf`/`.pptx`, shields code/URLs/placeholders/DNT terms, and integrates `sources._enforce_doc_access(..., approved_only=is_trainee)` + `translation_source_ref` staleness tracking in `routes/translate.py:809-915`.
- **Template upload & native render-export:** **PASS** functionally (`.docx` split-run XML replacement, `.xlsx` style/width/freeze-pane/formula-shift preservation, CWE-1236, macro & Zip-Slip rejection, atomic `is_default` toggle).
- **Defects blocking approval:** See **P1-1**, **P1-2**, **P1-3**, **P1-4** below.

### 2. Architecture & Dual-Dialect DB Safety — **PASS with P1-1 & P1-4**
- **ANSI DDL (`021_qc_compare_translation_templates.sql`):** **PASS.** Uses pure ANSI types (`TEXT`, `INTEGER`, `BIGINT`, `REAL`, `PRIMARY KEY`, `UNIQUE(...)`) with zero `AUTOINCREMENT`, `JSONB`, `SERIAL`, or `TIMESTAMPTZ`.
- **Triple registration:** **PASS.** All 4 project-root tables (`qc_testcase_sets`, `qc_testcase_comparisons`, `translation_glossary`, `translation_jobs`) appear in `migrations/021_qc_compare_translation_templates.sql`, `core/db.py:109-112`, and `core/tenant_manager.py:1379-1495`.
- **Idempotent Master DB column upgrader:** **PASS.** `tenant_manager._ensure_template_hub_columns_{sqlite,pg,on_conn}` (`tenant_manager.py:2425-2472`) adds all 13 additive columns + `idx_doc_tpl_default`, invoked from both `db.py:599` and `ensure_master_catalog`.
- **PG DDL adaptation & `?` placeholders:** **PASS.** Zero `%s` SQL in any new/feature query paths (remaining `%s` hits in `core/db.py:533,573` and `core/tenant_manager.py:2458,2765,3519,3594,4717,4739,4752,5508,5515,5524` are pre-existing raw psycopg2 PG-only paths).
- **`atomic_txn()` usage:** **PARTIAL.** `template_hub.py` uses `atomic_txn()` consistently for all multi-row/default-toggle writes; `qc_compare.py` uses `_project_root_txn()` in `merge_comparison_golden_suite()` (lines 2643-2685), but omits it around `apply_comparison_resolutions()` (**P1-4**) and the UAT push loop (**P1-2**). `translator.py` uses per-row `db.commit()` directly (see **P2-1** & **P2-5**).
- **Drop project cleanup:** **PASS.** `tenant_manager.py:3640-3679` safely cleans project-jailed template/translation blob directories with slug sanitization and `is_relative_to()` / symlink checks.

### 3. Edge Cases & Error Handling — **PASS with P1-2, P1-3 & P2-2**
- **Graceful offline fallback:** **PASS.** `translator.py` degrades honestly to `local_offline_glossary` with `is_partial_offline=True` and `fallback_reason`. `runtime_settings.py` renders templates deterministically offline (`synthesize_local_pm_doc`).
- **Mid-stream SSE cancellation & partial errors:** **PASS** on backend (`translate.py:678` checks `request.is_disconnected()`, `translator.py` marks mid-file LLM drops as `status="partial"`, `is_partial_offline=True`, `partial_llm_failure_chunks`, and `translator_studio.js:707,858` uses `AbortController` + handles `cancelled` state). Note **P2-2** regarding uncancelled `run_coroutine_threadsafe` futures on timeout/disconnect.
- **Empty/malformed inputs & security validation:** **PASS.** Bounded upload readers (`_read_upload_bounded`), `validate_upload_bytes()`, `validate_no_office_macros()` (`.docm`/`.xlsm`/`.pptm`/`.dotm`/`.xltm`/`.potm` + `vbaProject.bin`), CWE-1236 formula neutralization, `SlidingWindowRateLimiter` (`429`), safe download headers (`nosniff`, `CSP: sandbox`).
- **Concurrency (`asyncio.to_thread`):** **PASS.** Heavy Office I/O and comparison work are offloaded via `asyncio.to_thread()` (`translate.py`: 4 sites, `templates.py`: 3 sites, `qa_uat.py`: 8 sites).

### 4. Maintainability & Uncommitted-Diff Preservation — **PASS with P2-3**
- **Uncommitted-diff preservation:** **PASS.** Live `git status --short` (63 entries total) confirms all 21 untouched pre-existing modified files and all 7 untouched pre-existing untracked files from Plan §2.2 remain intact (zero reverts/clobbers). Additional untracked file `tests/test_fts5_and_search_dedup.py` belongs to the parallel search workstream.
- **Modularity & duplication:** See **P2-3** (3x duplicated `_assert_no_office_macros`, 2x duplicated `MULTILINGUAL_HEADER_ALIASES`, 2x duplicated `_normalize_project_id`/`_ensure_project_root_tables`, and 6 new files exceeding 1,900–4,068 lines).

### 5. Frontend & Air-Gap Contract Compliance — **PASS (with P2-4 note)**
- **XSS escaping (`escapeHTML`):** **PASS.** All 3 new modules escape interpolated values via `PBWorkbench.escapeHTML()`, and `translator_studio.js:725` uses `PBWorkbench.renderSafeMarkdown()` for rendered Markdown preview.
- **Zero inline `on*=` handlers:** **PASS.** `0` inline event handlers across all 10 checked HTML/JS files.
- **Zero CDN URLs:** **PASS.** `0` external CDN asset URLs (only pre-existing API base URL placeholder/defaults in AI Settings inputs/forms: `index.html:1999,2025,2952,2978`, `app.js:5380,5449`).
- **Balanced CSS & zero decorative animations:** **PASS.** `style.css` has `1965` `{` / `1965` `}`, `0` `@keyframes`, `0` active `animation:` rules (only `animation: none !important`). Runtime-injected `<style>` blocks in `qc_compare.js` (`91/91`, `0` kf, `0` anim) and `translator_studio.js` (`61/61`, `0` kf, `0` anim) are also balanced and animation-free (though see **P2-4** on consolidation into `style.css`). Pre-existing `qc_workbench.js:1864` (`flowNetwork?.fit({ animation: true })`) was not introduced by this diff.
- **`PBWorkbench` lifecycle hooks:** **PASS.** `qc_compare.js:1960-1962`, `translator_studio.js:2651-2655`, and `template_hub.js:2099-2101` all cleanly wire `registerTabHooks` and `subscribeContext` with active-tab visibility gating.
- **JS syntax gate:** **PASS.** `9/9` JS files pass `node --check` per `test_report.json`.

---

## Findings (Severity-Tagged)

### P1 — Required Before Merge / Stage 6 Sign-Off

#### **P1-1 [Security / Tenant Isolation] Cross-project template read, download, render, update & delete when `project_id` is omitted**
- **Locations:**
  - `src/projectbrain/server/routes/templates.py:562-579` (`get_template_route`)
  - `src/projectbrain/server/routes/templates.py:582-624` (`update_template_route`, line 611)
  - `src/projectbrain/server/routes/templates.py:701-726` (`download_template_route`)
  - `src/projectbrain/server/routes/templates.py:729-761` (`render_export_template_route`)
  - `src/projectbrain/server/routes/templates.py:764-800` (`delete_template_route`, line 796)
  - Supporting behavior: `src/projectbrain/server/routes/auth.py:1344-1379` & `src/projectbrain/graphify_engine/template_hub.py:2521-2537`
- **Root Cause:** All 5 endpoints accept `project_id: Optional[str] = None`. When a user with `allowed_projects="*"` (governed by per-project `project_memberships`, e.g., excluded from Project B or `kb_reader`/`doc_reader` on Project B) omits `project_id`:
  1. `_authorize_templates(..., project_id=None, require_admin_if_global=False)` calls `auth._require_capability(..., project_id=None)`, which skips `resolve_project_auth_context()` (`auth.py:1379`) and validates only global base role (`reader`/`collaborator`).
  2. `template_hub.get_hub_template(template_id, project_id=None)` (`template_hub.py:2532`) skips the `row_proj != req_proj` filter when `project_id is None`, returning any project's private template.
  3. `update_template_route` (`:611`) and `delete_template_route` (`:796`) then forward `project_id=existing.get("project_id")` into `template_hub`, permitting unauthorized modification or deletion of Project B's non-builtin template (while `GET`, `/download`, `/render-export` leak Project B's template metadata, schema, and binary bytes).
  *(Note: `clone_template_route` at lines 684-685 correctly scopes `get_hub_template` to `target_proj` for non-admins; project-scoped accounts with `allowed_projects != "*"` are blocked at `auth.py:1344`.)*
- **Remedy (Make authorization boundary explicit):**
  1. After loading `existing = template_hub.get_hub_template(template_id, project_id=scope_proj)`, derive `actual_proj = existing.get("project_id") or "__global__"`.
  2. For non-admin callers: if `actual_proj != "__global__"`, re-invoke `_authorize_templates(request, min_role=..., capability=..., project_id=actual_proj, is_write=..., require_admin_if_global=False)` (or simply require non-empty `project_id` on single-template routes unless caller is `admin`).
  3. Add negative regression tests in `tests/test_template_hub.py` using an `allowed_projects="*"` collaborator lacking membership (or holding `kb_reader`/`doc_reader`) on Project B and omitting `project_id` across all 5 routes.

#### **P1-2 [Correctness / Atomicity] Partial UAT execution push on mid-loop failure in `merge_comparison_golden_suite()`**
- **Location:** `src/projectbrain/graphify_engine/qc_compare.py:2643-2718`
- **Root Cause:** Lines `2643-2685` atomically insert `qc_testcase_sets` (`merged_golden`) and update `qc_testcase_comparisons` to `status='merged'` inside `_project_root_txn(proj)`. However, lines `2692-2713` iterate `qc_uat.add_uat_execution(...)` **outside** the transaction with no rollback, idempotency guard, or partial-failure metadata. If item `k` fails, the comparison stays `status='merged'` with `merged_set_id` set while only `k-1` executions were written; retrying `POST /qa/comparisons/{id}/merge` duplicates both the `merged_golden` set and the previously pushed UAT executions.
- **Remedy:** Push executions inside the same transaction (pass ambient connection / helper into `qc_uat`), OR record partial progress and enforce idempotency by skipping/reusing existing `merged_set_id` and keying pushed executions on `(cycle_id, test_intent_id)` / comparison reference.

#### **P1-3 [Correctness / Streaming Consistency & Silent Fallback] Streamed vs. final doc divergence & silent drop of invalid explicit `template_id`**
- **Locations:**
  - `src/projectbrain/server/routes/pm.py:2241-2285` (`_prepare_pm_doc_context`)
  - `src/projectbrain/server/routes/pm.py:2796-2808` (`pm_generate_doc`) & `:2975-2987` (`pm_generate_doc_stream`)
  - `src/projectbrain/server/routes/qa_uat.py:1345-1375` (`post_generate_testcases`)
- **Root Cause:**
  - **(a) Stream/final mismatch (`pm.py:2975-2987`):** When `provider_used == "local_rag"` and `eff_key not in _CORE_LOCAL_RAG_DOC_TYPES` (e.g., `srs`, `brd`, `api_contract`, `test_plan`), `run_pm_doc_generation_stream()` streams `delta` chunks from `runtime_settings.synthesize_local_pm_doc()` (`_render_local_pm_doc_with_template`), and then the `done` event overwrites `document` with `_render_extended_local_pm_doc()`. Streamed preview and final saved/returned document do not match.
  - **(b) Silent fallback on explicit invalid `template_id` (`pm.py:2241-2285`, `qa_uat.py:1345-1375`):** When a caller explicitly supplies `template_id` (or `template_key`) that does not exist, is inactive, or belongs to another project, `resolve_effective_template()` returns `None` and exceptions are swallowed into `tpl_row = None` (or logged only). Generation proceeds with `template_loaded: false, template_applied: null` instead of failing fast with `404` (`template_not_found`) — inconsistent with `post_export_comparison()` (`qa_uat.py:2672`), which correctly raises `TemplateNotFoundError`.
- **Remedy:**
  - **(a)** Unify offline local-RAG rendering behind a single code path (skip `_render_extended_local_pm_doc()` when `tpl_row` already drove `synthesize_local_pm_doc()`, or render `_render_extended_local_pm_doc()` before streaming `delta` chunks).
  - **(b)** When `req.template_id` is explicitly supplied and resolves to `None`, raise `TemplateNotFoundError` (`HTTP 404`) rather than silently dropping the requested template.

#### **P1-4 [Correctness / Concurrency] Lost-update race in `apply_comparison_resolutions()`**
- **Location:** `src/projectbrain/graphify_engine/qc_compare.py:2393-2494`
- **Root Cause:** `apply_comparison_resolutions()` reads `comp = get_comparison(proj, comparison_id)` outside any transaction, mutates `clusters` & `res_map` in memory, and writes back with bare `db.execute(...)` + `db.commit()` (line 2494). Two QC leads resolving different clusters concurrently can silently overwrite each other's resolutions.
- **Remedy:** Execute the `SELECT` → merge → `UPDATE` inside `with _project_root_txn(proj):` (using `FOR UPDATE` on PostgreSQL / `BEGIN IMMEDIATE` on SQLite if available).

---

### P2 — Recommended Improvements (Non-Blocking Follow-Up)

- **P2-1 [Performance] Per-row `db.commit()` inside `import_glossary_file()`** — `src/projectbrain/graphify_engine/translator.py:3430,3580-3679`. Importing up to 5,000 CSV/JSON rows triggers up to 5,000 individual SQLite WAL commits/fsyncs. Batch inserts/upserts in a single transaction using savepoints (or chunked batches of 200 rows) for per-row error isolation.
- **P2-2 [Performance / Cancellation] Uncancelled threadpool futures on timeout/disconnect** — `src/projectbrain/server/routes/translate.py:458-463` (`fut.result(timeout=180)`) and `src/projectbrain/server/routes/qa_uat.py:2485-2487` (`fut.result(timeout=30.0)`). Wrap with `except Exception: fut.cancel(); raise` so timed-out provider calls do not keep executing in the event loop after the worker thread exits.
- **P2-3 [Maintainability / Duplication & File Size]**
  - `_assert_no_office_macros()` is duplicated in `template_hub.py:465`, `qc_compare.py:536`, and `translator.py:269` even though `security_guards.validate_no_office_macros()` is now canonical.
  - `MULTILINGUAL_HEADER_ALIASES` is duplicated verbatim in `qc_compare.py:141` and `template_hub.py:143` — extract to a shared module (e.g., `graphify_engine/header_aliases.py`).
  - `_normalize_project_id` / `_ensure_project_root_tables` are duplicated in `qc_compare.py:626,646` and `translator.py:320,343`.
  - Six new modules significantly exceed the ~1,000-line modularity threshold: `translator.py` (4,068 lines), `template_hub.py` (3,314 lines), `qc_compare.py` (3,134 lines), `translator_studio.js` (2,697 lines), `template_hub.js` (2,143 lines), `qc_compare.js` (1,984 lines). Consider splitting parsers/renderers/stores/sub-tab views in a dedicated follow-up refactor.
- **P2-4 [UI Consistency] Runtime-injected `<style>` tags vs. Plan §1 CSS consolidation** — `qc_compare.js:232` (`12,216` bytes, 91 rules) and `translator_studio.js:496` (`7,178` bytes, 61 rules) inject `<style>` elements at runtime rather than placing styles in `style.css` like `template_hub.js`. Both are brace-balanced and zero-animation, but moving them into `style.css` ensures `tests/test_ges_ui_cleanup.py` scans them uniformly.
- **P2-5 [Dead Code & Minor Hygiene]**
  - `src/projectbrain/graphify_engine/translator.py:1593-1595`: dead `if preserve_markdown: pass` stub — remove or implement the intended check.
  - `src/projectbrain/server/routes/translate.py:710`: `save_job: bool = Form(default=True)` causes restricted roles (`trainee`/`auditor`/`kb_reader`/`doc_reader`) to receive HTTP `403` unless they explicitly pass `save_job=false` (safe default; document clearly in OpenAPI/UI hint).
  - `src/projectbrain/graphify_engine/translator.py:3430,3529,3568,3928` & `qc_compare.py:2186,2267,2330,2713,2745`: single-statement `db.commit()` calls work cleanly today; adopting `_project_root_txn()` / `atomic_txn()` uniformly keeps rollback semantics consistent.
  - `src/projectbrain/server/static/modules/pm_copilot.js:1591,2105`: checks `PBWorkbench.navigateTo` before falling back to `navigate`; prune the unused branch after confirming the canonical `workbench_bridge.js` export.
- **P2-6 [Test Verification Gap] Live PostgreSQL 16 test run & cross-project omitted-`project_id` test** — `test_report.json` shows SQLite-only execution (`PG_TEST_URL` not run) and notes `tests/test_template_hub.py` does not test omitted `project_id` on `/templates/{id}` routes with wildcard-allowed accounts governed by `project_memberships`. Add that test alongside P1-1 and run PG 16 migration/integration tests in CI before production cutover.

---

## Verification Evidence Audited
- `docs/reports/test_report.json`: 207/207 passing (50 new feature tests + 157 regression tests), 9/9 `node --check` pass, 0 inline handlers, 0 CDN URLs, `style.css` balanced (`1965/1965`), 0 `@keyframes`.
- Separate `tests/test_qa_uat_routes.py` run: 2 passed, 2 pre-existing/env failures (`:169` pre-existing on `HEAD`; `:444` host `minimax_key` populated) — confirmed not caused by this diff.
- Git preservation: `21/21` untouched pre-modified files + `7/7` untouched untracked files from Plan §2.2 verified intact via `git status --short`.
- No application code was modified during this review.

---

## Sign-Off Signature (Initial Pass — Superseded by Re-Verification Below)
- **Sign-Off Hash:** `0eca7a4db4896ac1ea51fe0a938b78ef2575e9b7`
- **Initial Verdict:** `CHANGES_REQUESTED` (4 P1 defects identified)

---

## Re-Verification Addendum (Post-Remediation Pass)

- **Re-Verification Result:** **`APPROVED`**
- **Test Evidence:** [test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/test_report.json) (`TEST-05-REGRESSION`, `2026-12-25T04:42:57Z`): **218/218 passed, 0 failed, 0 skipped** across 13 files (`61` new feature tests incl. `11` added P1/security regression tests + `157` existing regression tests), `9/9` JS `node --check` pass, `65` total `git status --short` entries (original uncommitted baseline preserved).

### P1 & Security Remediation Verification Matrix
| Finding | Verified Code Location | Status | Regression Test |
|---|---|---|---|
| **P1-1** Cross-project template isolation (omitted `project_id`) | `server/routes/templates.py:561-581` (`_reauthorize_for_resolved_template`) invoked on `GET` (`:599`), `PUT` (`:635`), `GET /download` (`:754`), `POST /render-export` (`:789`), and `DELETE` (`:835`); re-authorizes against owning `project_id` and updates `account`/`actor` on writes | **FIXED** | `tests/test_template_hub.py:2014` |
| **P1-2** Partial push / retry duplication in `merge_comparison_golden_suite()` | `graphify_engine/qc_compare.py:2695-2827`: reuses/updates existing `merged_set_id` inside `_project_root_txn(proj)`, skips already-pushed `test_intent_id` rows via `existing_intent_ids`, tracks `skipped_executions_count`, and transitions `status='pushed_uat'` inside `_project_root_txn(proj)` after loop succeeds *(see residual P2-7 below)* | **FIXED** | `tests/test_qc_compare.py:1674` |
| **P1-3a** `local_rag` SSE `delta` vs `done.document` divergence | `server/routes/pm.py:2839-2845` (sync) & `:3022-3039` (stream): skips `_render_extended_local_pm_doc()` when `_has_local_rag_template(tpl_row, template_schema)` is true, and stream additionally guards `and not "".join(streamed_chunks).strip()` (emitting extended render as a `delta` when empty) | **FIXED** | `tests/test_template_hub.py:2217` |
| **P1-3b** Silent fallback on invalid/foreign explicit `template_id` | `server/routes/pm.py:2262-2291` & `server/routes/qa_uat.py:1353-1367,1789-1792,2166-2168,2707-2718`: fail fast with HTTP `404` (`template_not_found`) on missing, inactive, or foreign-project explicit `template_id` | **FIXED** | `tests/test_template_hub.py:2217`, `tests/test_qc_compare.py:1915` |
| **P1-4** Lost-update race in `apply_comparison_resolutions()` | `graphify_engine/qc_compare.py:2420-2525`: `SELECT ... [FOR UPDATE on PG]` → merge → `UPDATE` executed atomically inside `with _project_root_txn(proj):` | **FIXED** | `tests/test_qc_compare.py:1748` |
| **Bonus (P2-1)** Glossary CSV/JSON import batch txn | `graphify_engine/translator.py:3780-3803`: validates all rows up front and executes all upserts inside one `with _project_root_txn(proj):` block (replaces up to 5,000 individual WAL commits) | **FIXED** | `tests/test_translator_studio.py` |
| **Bonus (P2-2)** Future cancellation on timeout/error | `server/routes/translate.py:478-482` (`except BaseException: fut.cancel(); raise`) & `server/routes/qa_uat.py:2519-2527` (`TimeoutError` & incomplete `Exception` cancel) | **FIXED** | Verified by inspection |
| **Bonus (SEC)** `auto_add_to_cycle` `uat:write`, `math.isfinite`, `output_artifact_key` redaction, `validate_doc_key` | `qa_uat.py:1316-1324`, `qc_compare.py:1650`, `translate.py:341-359,1045,1072`, `translate.py:802-805,913-915` | **FIXED** | `test_qc_compare.py:1854,1915`, `test_translator_studio.py:1802,1862` |

### Remaining Non-Blocking P2 Notes (Follow-Up Backlog)
- **P2-3** (duplication of `_assert_no_office_macros`, `MULTILINGUAL_HEADER_ALIASES`, `_normalize_project_id`/`_ensure_project_root_tables` + large module decomposition), **P2-4** (runtime `<style>` consolidation into `style.css`), **P2-5** (dead `preserve_markdown` stub / `navigateTo` check / `save_job` default doc note), and **P2-6** (live PostgreSQL 16 CI execution) remain tracked as non-blocking follow-ups.
- **P2-7 [New Minor Note]** `graphify_engine/qc_compare.py:2786-2797`: `existing_intent_ids` deduplicates strictly by bare `test_intent_id` (`case_id`). If two distinct non-colliding `unique` clusters both retain `TC-01` (Edge Case #1), a retry after partial push could skip the second `TC-01`. Keying dedupe on `(test_intent_id, title)` (and adding pushed IDs to the set inside the loop) avoids that edge case.

### Final Sign-Off Signature
- **Sign-Off Hash:** `0eca7a4db4896ac1ea51fe0a938b78ef2575e9b7`
- **Final Verdict:** `APPROVED`
- **Ready for Security Audit:** `YES` — proceed to Stage 6 (`workflow-security`) on `gemini-4-carbon`
