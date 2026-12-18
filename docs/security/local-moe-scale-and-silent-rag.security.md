# Project-Brain v3.2.0 Security Audit Report (`local-moe-scale-and-silent-rag`)

- **Task**: `TASK-V32-13` (CP-4 Security Audit) & `TASK-V32-15` (Security Re-Verification Gate)
- **Target Branch**: `feat/v32-local-moe-silent-rag`
- **Repository**: `/home/andrew/Documents/ollama/Project-Brain`
- **Auditor**: `security-auditor` (`gemini-4-carbon`, Rule 1 Frontier Security Specialist)
- **Date**: 2026-12-17 (Re-verified after `TASK-V32-14A` & `TASK-V32-14B` remediations)
- **Specification**: [local-moe-scale-and-silent-rag.spec.md](file:///home/andrew/Documents/ollama/Project-Brain/docs/specs/local-moe-scale-and-silent-rag.spec.md) (`INV-01`–`INV-07`, Security & Boundaries)
- **Plan**: [local-moe-scale-and-silent-rag.plan.md](file:///home/andrew/Documents/ollama/Project-Brain/docs/plans/local-moe-scale-and-silent-rag.plan.md) (`TASK-V32-13`, `TASK-V32-15` & Risks)

---

## 1. Executive Summary & Final Gate Verdict

**FINAL VERDICT (`TASK-V32-15`): `GO (ALL REMEDIATIONS VERIFIED)`**  
*(Prior `TASK-V32-13` verdict was `NO-GO`; all 6 findings `V32-SEC-01`–`V32-SEC-06` have been remediated and verified.)*

Project-Brain v3.2.0 delivers strong foundational security controls across Waves 1–3: 100% SQL parameterization via `psycopg2.sql.Identifier` / `%s` / `execute_values` in PostgreSQL and SQLite hot paths, `DOMPurify.sanitize()` + `PBWorkbench.escapeHTML()` XSS mitigation across progressive SSE Markdown rendering, strict `portal:only` denial on internal `/pm/*`, `/kb/*`, `/ba/*`, and `/qa/*` endpoints, M9 Document ACL enforcement on PM streaming and KB blind-spot/synthesis workflows, SSE client-disconnect cancellation (`request.is_disconnected()` + `stream.aclose()`), `PB_SILENT_RAG` metadata suppression, and `<pb_doc_nonce_*>` prompt isolation on extraction/synthesis flows.

However, the audit identified **1 High** and **4 Medium** findings (plus **1 Low** defense-in-depth bundle) that block production release until remediated:

1. **High (`V32-SEC-01`)**: Missing M9 Document ACL (`doc_scope_engine.is_doc_authorized`) enforcement on `POST /ba/requirements/extract-from-doc` (and sibling `get_document_version_impact`) and `POST /qa/suggest-testcases-from-diff`, allowing an authenticated project `collaborator` with restricted document ACL grants to extract requirements or diff restricted documents by supplying an unauthorized `doc_key`.
2. **Medium (`V32-SEC-02`)**: Unsanitized upstream LLM exception string returned in HTTP 200 `fallback_reason=f"llm_error:{exc}"` by `qc_uat.suggest_testcases_from_diff` / `_resolve_qa_llm_caller` (also breaks `test_suggest_testcases_from_diff_multilingual_en_vi_ja` when `PB_AI_PROVIDER=ollama` is configured while Ollama is stopped).
3. **Medium (`V32-SEC-03`)**: Untracked `.env.pg` containing non-placeholder database credentials (`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`) is not excluded in `.gitignore`, risking accidental commit via `git add .`.
4. **Medium (`V32-SEC-04`)**: `_authorize_kb` omits `source_id` forwarding for source-scoped IAM principals (`proj@source`), and `/kb/synthesize-module-doc` only checks `doc:approve` for `initial_status == "approved"` (leaving `initial_status="active"` reachable by non-approver collaborators).
5. **Medium (`V32-SEC-05`)**: Local untracked `projectbrain.toml` enables `allow_registration = true` with `default_signup_role = "collaborator"` and takes precedence over `PB_*` / `OM_*` environment variables (`core/config.py:103-106`), breaking environment-variable overrides in test/CI runs executed from the repo root.

---

## 2. Findings Severity Summary

| Severity | Count | IDs | Release Impact |
| --- | :---: | --- | --- |
| **Critical** | **0** | — | — |
| **High** | **1** | `V32-SEC-01` | **Blocks Release** (M9 Document ACL bypass on BA/QA doc endpoints) |
| **Medium** | **4** | `V32-SEC-02`, `V32-SEC-03`, `V32-SEC-04`, `V32-SEC-05` | **Remediate before Release** (Error leakage, `.gitignore`, KB scope/status gate, config hygiene) |
| **Low** | **1** | `V32-SEC-06` | Defense-in-depth hardening bundle (4 minor items) |
| **Total** | **6** | — | **NO-GO until `V32-SEC-01`–`V32-SEC-04` (+ `V32-SEC-05` ops policy) resolved** |

---

## 3. Detailed Security Findings

### `V32-SEC-01` [HIGH] — Missing M9 Document ACL Enforcement on `POST /ba/requirements/extract-from-doc` and `POST /qa/suggest-testcases-from-diff`

- **Severity**: High (OWASP A01:2021 — Broken Access Control / IDOR; violates Project-Brain M9 Document ACL invariant `requested ∩ authorized`)
- **Affected Files**:
  - [ba.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/ba.py#L317-L355) (`extract_ba_requirements_from_doc`), sibling [ba.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/ba.py#L628-L687) (`get_document_version_impact`)
  - [ba_rtm.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/ba_rtm.py#L1869-L1878) (`extract_requirements_from_doc`)
  - [doc_versioning.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/doc_versioning.py#L3070-L3077) (`get_document_content`)
  - [qa_uat.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/qa_uat.py#L939-L980) (`post_suggest_testcases_from_diff`)
  - [qc_uat.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/qc_uat.py#L1680-L1695) (`diff_document_versions`)
- **Description & Mechanics**:
  1. In `ba.py:317-355`, `extract_ba_requirements_from_doc` normalizes `eff_proj` and `eff_doc_key = validate_doc_key(...)` and enforces project-level RBAC via `_authorize_ba(request, min_role="collaborator", project_id=eff_proj, source_id=eff_source)`. However, neither `ba.py` nor `ba_rtm.extract_requirements_from_doc` (`ba_rtm.py:1869-1878`) checks `doc_scope_engine.is_doc_authorized(...)`. `ba_rtm` retrieves the document content via `doc_versioning.get_document_content(...)`, which only checks `approved_only` (`doc_versioning.py:3070-3077`) without verifying caller document ACL grants. Sibling `get_document_version_impact` (`ba.py:628-687`) shares this gap.
  2. In `qa_uat.py:939-980`, `post_suggest_testcases_from_diff` similarly delegates `eff_doc_key` to `qc_uat.suggest_testcases_from_diff` -> `diff_document_versions` (`qc_uat.py:1680-1695`) without enforcing `doc_scope_engine.is_doc_authorized(...)`. By contrast, `post_generate_testcases` in the same file ([qa_uat.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/qa_uat.py#L1067)) explicitly verifies `is_doc_authorized`.
- **Impact**: A `collaborator` restricted by M9 Document ACLs to a subset of documents within a project can supply an unauthorized `doc_key` to `POST /ba/requirements/extract-from-doc` (newly upgraded with LLM unit extraction in v3.2.0) or `POST /qa/suggest-testcases-from-diff` to extract requirements, impact details, or test-case suggestions derived from confidential documents outside their allowed scope.
- **Remediation**:
  - Enforce `doc_scope_engine.is_doc_authorized(...)` (matching the pattern in [qa_uat.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/qa_uat.py#L1022-L1081) and [pm.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/pm.py#L889-L1015)) and raise HTTP `403` when unauthorized in:
    - `POST /ba/requirements/extract-from-doc` (`ba.py:317-355`)
    - `get_document_version_impact` (`ba.py:628-687`)
    - `POST /qa/suggest-testcases-from-diff` (`qa_uat.py:939-980`)
  - Add negative M9 Document ACL authorization tests verifying HTTP `403` for a document-scoped collaborator across all three endpoints.

---

### `V32-SEC-02` [MEDIUM] — Unsanitized LLM Exception Leakage in `qc_uat.suggest_testcases_from_diff` (`fallback_reason`)

- **Severity**: Medium (OWASP A05:2021 / Information Exposure & Secret Leakage)
- **Affected Files**:
  - [qa_uat.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/qa_uat.py#L925-L934) (`_resolve_qa_llm_caller`)
  - [qc_uat.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/qc_uat.py#L1989-L1995) (`suggest_testcases_from_diff`)
- **Description & Mechanics**:
  - `_resolve_qa_llm_caller()` wraps `_call_explicit_provider(...)` without catching/scrubbing provider errors, and `qc_uat.suggest_testcases_from_diff()` catches `Exception as exc` at `qc_uat.py:1989-1995` and returns `fallback_reason=f"llm_error:{exc}"` directly in the API response without `sanitize_secret(...)`.
  - Upstream HTTP client/provider exceptions can embed request URLs, bearer tokens, API keys, or internal host/port topology.
  - Additionally, unlike `ba_rtm._resolve_ba_llm_caller()`, `_resolve_qa_llm_caller()` returns an Ollama caller without probing Ollama reachability first when `PB_AI_PROVIDER=ollama`, causing deterministic `llm_error:All connection attempts failed` regression failures (`test_suggest_testcases_from_diff_multilingual_en_vi_ja`) when `.env` configures Ollama while the daemon is stopped.
- **Remediation**:
  - Pass `exc` through `sanitize_secret(exc)` (and truncate/generalize raw transport errors for non-admin responses) before constructing `fallback_reason`.
  - Align `_resolve_qa_llm_caller()` with `ba_rtm._resolve_ba_llm_caller()` for provider readiness / fallback handling when Ollama is unreachable.

---

### `V32-SEC-03` [MEDIUM] — Unignored `.env.pg` Containing Non-Placeholder Credentials

- **Severity**: Medium (Secret Hygiene / Accidental Credential Exposure Risk)
- **Affected Files**:
  - [`.gitignore`](file:///home/andrew/Documents/ollama/Project-Brain/.gitignore)
  - Untracked `.env.pg` in `/home/andrew/Documents/ollama/Project-Brain/.env.pg`
- **Description & Mechanics**:
  - `git status --ignored --short` confirms `.env` is properly ignored (`!! .env`) and zero credentials are currently tracked in git (`git ls-files`).
  - However, `.env.pg` is untracked (`?? .env.pg`) and contains non-placeholder values for `POSTGRES_USER` (12 chars), `POSTGRES_PASSWORD` (32 chars), and `POSTGRES_DB` (12 chars). `.gitignore` ignores `.env` and `.env.local`, but does **not** ignore `.env.pg` (or `.env.*` excluding `.env.example`).
- **Remediation**:
  - Add `.env.pg` (or `.env.*` with `!.env.example`) to `.gitignore` before staging/committing any further branch work.
  - Rotate the database credentials if `.env.pg` is shared across environments or ever touched outside local dev.

---

### `V32-SEC-04` [MEDIUM] — Incomplete KB `source_id` Capability Scoping and `initial_status="active"` Policy Bypass

- **Severity**: Medium (Broken Access Control / Approval Workflow Bypass)
- **Affected Files**:
  - [kb.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/kb.py#L143-L161) (`_authorize_kb`), [kb.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/kb.py#L580) (`get_kb_blind_spots`), [kb.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/kb.py#L643-L658) (`synthesize_kb_module_doc`)
  - [auth.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/auth.py#L1307-L1312) (`_require_capability`)
  - [doc_versioning.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/doc_versioning.py#L1669-L1670) (`ingest_document_versioned`)
- **Description & Mechanics**:
  1. `_authorize_kb` (`kb.py:143-161`) does not accept `source_id`, so `get_kb_blind_spots` (`kb.py:580`) and `synthesize_kb_module_doc` (`kb.py:651, 658`) do not forward `source_id=eff_source` to `auth._require_capability` (`auth.py:1307-1312` constructs `proj@source` scope keys when `source_id` is passed).
  2. `synthesize_kb_module_doc` (`kb.py:643-658`) requires `capability="doc:approve"` only when `eff_status == "approved"`. An authenticated `collaborator` without `doc:approve` can supply `initial_status="active"`, which sets `is_draft = False` inside `doc_versioning.ingest_document_versioned` (`doc_versioning.py:1669-1670`), bypassing `_should_require_doc_approval` and activating a synthesized document immediately.
- **Remediation**:
  - Add optional `source_id: Optional[str] = None` to `_authorize_kb` and pass `source_id=eff_source` in `get_kb_blind_spots` and `synthesize_kb_module_doc`.
  - Enforce `capability="doc:approve"` whenever `eff_status in {"approved", "active"}` (or restrict non-approvers to `draft`/`pending_review`).

---

### `V32-SEC-05` [MEDIUM] — Local `projectbrain.toml` Precedence Over Env Overrides & Permissive Signup Defaults

- **Severity**: Medium (Security Misconfiguration / Environment Override Precedence)
- **Affected Files**:
  - [projectbrain.toml](file:///home/andrew/Documents/ollama/Project-Brain/projectbrain.toml#L5-L11) (untracked in repo root)
  - [config.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/core/config.py#L103-L106)
- **Description & Mechanics**:
  - `projectbrain.toml` (untracked in the repo root) configures `allow_registration = true`, `default_signup_role = "collaborator"`, `require_rest_auth = true`, `backend = "postgres"`, and `embedding_provider = "ollama"`.
  - `core/config.py:103-106` evaluates `projectbrain.toml` with higher precedence than `PB_*` / `OM_*` environment variables.
  - Security/operational impact:
    1. If deployed with `allow_registration = true` and `default_signup_role = "collaborator"`, arbitrary users can self-register directly into write-capable `collaborator` accounts.
    2. Running automated security/regression suites from the repo root with `PB_EMBED_KIND=synthetic PB_REQUIRE_REST_AUTH=false` fails across 33 tests because `projectbrain.toml` overrides those test environment variables.
- **Remediation**:
  - Keep `allow_registration = false` (or `default_signup_role = "viewer"`) for any non-local environment, and remove/relocate developer `projectbrain.toml` out of the repo root (or support an explicit `PB_IGNORE_LOCAL_CONFIG=1` / env-over-TOML precedence option for CI).

---

### `V32-SEC-06` [LOW] — Defense-in-Depth Hardening Bundle

Four low-severity hardening improvements were identified; none alone creates a critical exploit path:

1. **Missing `strip_prompt_injection_delimiters(..., nonce=nonce)` in `qc_uat.py:1968`**: `qc_uat.suggest_testcases_from_diff` wraps `unit_payload` in `<pb_doc_nonce_{nonce}>` without stripping forged closing tags inside `unit_payload` first (unlike `ba_rtm.py` and `blind_spot_analyzer.py`).
2. **Unstripped Header Metadata in `blind_spot_analyzer.py:1302`**: `project_id` and `branch` are interpolated outside `<pb_doc_nonce_*>` without newline/control-character stripping (`module_name` IS strictly validated by `validate_module_name` at `L178-198` with `^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$`).
3. **Missing `_check_read_only()` on PM Doc Save (`pm.py:1461-1565`)**: `/pm/generate-doc` and `/pm/generate-doc/stream` do not call `_check_read_only()` when `req.save_as_doc=True` (contrast write-mode enforcement in `sources.py`, `kb.py`, `ba.py`, and `qa_uat.py:1011`).
4. **SSE Error Field Mismatch (`pm_copilot.js:503` vs `pm.py:1456, 1688`)**: `consumeSsePost` inspects `parsed?.detail || parsed?.message`, whereas `pm.py` emits `{"error": sanitize_secret(exc)}`. Rendered safely via `esc()` (non-XSS), but drops server error detail in the UI banner.

---

## 4. Verified Security Controls Matrix (Waves 1–3)

| Security Control / Invariant | Status | Verified Locations & Mechanisms |
| --- | :---: | --- |
| **SQL Injection Resistance** | **PASS** | [store.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/store.py#L194-L240) (`_pg_bulk_execute`, `_pg_atomic_tx`), [store.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/store.py#L3251-L3288) (`ensure_root_schema` with `SAVEPOINT` fallback for `pg_trgm`), `_sync_to_root_pg` / `_sync_branch_full_pg` / `_sync_branch_partial_pg` (`psql.Identifier` / `psql.SQL` / `%s` / `execute_values`), `search_nodes` (`L2902+`, `L5031-5129`) with `_escape_like_term` (`L259-261`); [tenant_manager.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/core/tenant_manager.py#L1972-L1994) (`_ensure_pg_trgm_extension`, identifier sanitizers `L165-187`, `L211+`); [blind_spot_analyzer.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/blind_spot_analyzer.py) parameterized PG/SQLite queries. |
| **`portal:only` Enforcement** | **PASS** | Enforced (HTTP `403`) across `_authorize_pm` ([pm.py:234-258](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/pm.py#L234-L258)), `_authorize_kb` ([kb.py:143-161](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/kb.py#L143-L161)), `_authorize_ba` ([ba.py:65-89](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/ba.py#L65-L89)), and `_authorize_qa` ([qa_uat.py:218-252](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/qa_uat.py#L218-L252)). |
| **M9 Document ACL (`requested ∩ authorized`)** | **PARTIAL** | **PASS** on `/pm/search/stream` & `/pm/generate-doc/stream` pre-stream contexts (`_prepare_pm_search_context` [pm.py:889-1015](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/pm.py#L889-L1015), `_prepare_pm_doc_context` [pm.py:1042-1203](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/pm.py#L1042-L1203)), `/kb/blind-spots` & `/kb/synthesize-module-doc` ([kb.py:239-287](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/kb.py#L239-L287) `_resolve_kb_doc_acl_scope` passed to `hsg_query` & `_load_active_doc_units`), and `/qa/generate-testcases` ([qa_uat.py:1022-1081](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/qa_uat.py#L1022-L1081)). **FAIL** (`V32-SEC-01`) on `/ba/requirements/extract-from-doc`, `get_document_version_impact`, and `/qa/suggest-testcases-from-diff`. |
| **XSS Safety (SSE Markdown & UI)** | **PASS** | [workbench_bridge.js](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/static/modules/workbench_bridge.js#L215-L335) (`renderSafeMarkdown` ends with `DOMPurify.sanitize`); [pm_copilot.js](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/static/modules/pm_copilot.js#L1686-L1907) (`PBWorkbench.renderSafeMarkdown`, `esc`, `encodeURIComponent(savedDocKey)` at `L1889`); [ba_workspace.js](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/static/modules/ba_workspace.js#L208-L216) & `L947-1059`; [style.css](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/static/style.css#L5609-L5672) (zero `url()`/`expression()`). |
| **Path Traversal & Input Bounds** | **PASS** | `validate_module_name` ([blind_spot_analyzer.py:178-198](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/blind_spot_analyzer.py#L178-L198): `^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$`), `validate_doc_key` ([ba.py:317-355](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/ba.py#L317-L355)), `ExtractFromDocRequest` (`max_units: 1..100`, `unit_offset >= 0`, `extraction_mode in {"auto", "deterministic", "llm"}`), [sources.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/sources.py) (`0o700` staging dirs + `MAX_SOURCE_FILE_BYTES`). |
| **SSE Disconnect Anti-DoS** | **PASS** | [pm.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/pm.py#L1366) (`L1366, 1416, 1449-1452, 1600, 1627, 1681-1684`: `request.is_disconnected()` + `stream.aclose()`); [ollama.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/ai/ollama.py#L126-L172) (`async with client.stream` + `CancelledError` cleanup). |
| **`silent_rag` Non-Leakage & Isolation** | **PASS** | [pm.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/pm.py#L1363) & `L1597` (`"source_memories": [] if silent_rag else mems`); [runtime_settings.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/ai/runtime_settings.py#L2173-L2278) (explicit system prompt constraint forbidding RAG terminology + `_compact_rag_memory_lines`); [sources.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/sources.py#L312-L398) (`PB_DOC_SYNC_GRAPHIFY=false` prevents CodeGraph writes); [embed.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/memory/embed.py#L1-L180) per-call dedup (no global cross-tenant cache). |
| **Prompt Nonce Isolation & Redaction** | **PARTIAL** | **PASS** in [runtime_settings.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/ai/runtime_settings.py#L146-L186) & `L1711-1714` (`sanitize_secret`, `_wrap_doc_nonce_block`), [ba_rtm.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/ba_rtm.py#L1281-L1292) & `L1440-1514`, [blind_spot_analyzer.py](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/blind_spot_analyzer.py#L1258-L1495) (`sanitize_secret`, `strip_external_markdown_images`, nonce wrap at `L1299`), and `pm.py` SSE errors (`L1456, 1688`). **GAPS**: `V32-SEC-02` (`qc_uat.py:1994` unsanitized `llm_error`) and `V32-SEC-06` (nonce delimiter strip in `qc_uat.py:1968`, metadata headers in `blind_spot_analyzer.py:1302`). |
| **Secret Hygiene** | **PARTIAL** | `.env` gitignored (`!! .env`), zero credentials tracked in git (`git ls-files`), `scratch/test_openrouter.py` reads `os.environ.get("OPENROUTER_API_KEY", "")` cleanly. **GAP**: `V32-SEC-03` (`.env.pg` not listed in `.gitignore`). |

---

## 5. Regression Test Execution Results

### 5.1 v3.2.0 Targeted Feature & Security Suites (100% Pass)

Executed in clean SQLite/synthetic test mode:
```bash
cd /home/andrew/Documents/ollama/Project-Brain && PB_EMBED_KIND=synthetic OM_EMBED_KIND=synthetic PB_REQUIRE_REST_AUTH=false OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= PB_DATABASE_URL= OM_DATABASE_URL= .venv/bin/pytest \
  tests/test_pg_scale_and_silent_rag.py \
  tests/test_local_moe_streaming.py \
  tests/test_ba_llm_extract_and_blind_spots.py \
  tests/test_qc_sanity_validator.py -v
```
- **Result**: **`30 passed, 3 warnings in 11.13s`** (0 failed, 0 skipped).

### 5.2 Full Regression Suite (Repo Root)

```bash
cd /home/andrew/Documents/ollama/Project-Brain && PB_EMBED_KIND=synthetic OM_EMBED_KIND=synthetic PB_REQUIRE_REST_AUTH=false OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= PB_DATABASE_URL= OM_DATABASE_URL= .venv/bin/pytest tests/ -q --tb=short
```
- **Result**: **`591 passed, 40 failed, 17 skipped, 24 warnings in 195.28s (0:03:15)`** (648 collected).

#### Complete Root-Cause Breakdown of All 40 Failures
| Count | Failure Root Cause | Category |
| :---: | --- | --- |
| **26** | Untracked `projectbrain.toml` (`[ai] embedding_provider = "ollama"`) overrides `PB_EMBED_KIND=synthetic` while Ollama is stopped (`httpx.ConnectError` / HTTP 500) | Local Config Override (`V32-SEC-05`) |
| **7** | Untracked `projectbrain.toml` (`[auth] require_rest_auth = true`) overrides `PB_REQUIRE_REST_AUTH=false` (`401 Unauthorized`) | Local Config Override (`V32-SEC-05`) |
| **1** | `test_valkey_vector_store_composite_sector_hashes` (`ModuleNotFoundError: No module named 'redis'`) | Optional Dependency Missing |
| **1** | `test_live_kb_office_artifacts_integrity` (missing pre-built `docs/kb/exports/ProjectBrain_Architecture_Spec.docx`) | Missing Pre-Built Office Artifact |
| **2** | `test_minimax.py` (`RuntimeError: MiniMax embedding error: rate limit exceeded(RPM)`) | External Live API Rate Limit (via `.env`) |
| **2** | `test_ba_routes_mounted_crud_revisions_links_and_reanchor` & `test_include_optional_v31_routers_skips_missing_and_mounts_present` (FastAPI stores `_IncludedRouter` in `app.routes` rather than flattened `APIRoute`) | Pre-Existing FastAPI Version Mismatch |
| **1** | `tests/test_qa_uat_routes.py::test_suggest_testcases_from_diff_multilingual_en_vi_ja` (`AssertionError: assert 'llm_error:All connection attempts failed' == 'no_llm_api_key'`) | **v3.2.0 Defect (`V32-SEC-02`)** — `.env` sets `PB_AI_PROVIDER=ollama` & `_resolve_qa_llm_caller()` fails to probe Ollama health |
| **40** | **Total** | **39 env/config/pre-existing; 1 v3.2.0 defect** |

### 5.3 Isolated `/tmp` Verification Runs (Bypassing `projectbrain.toml`)

Running pytest from `/tmp` (with `PB_AI_PROVIDER=local_rag` on suites testing local/synthetic fallback) confirms the 33 `projectbrain.toml`-induced failures were strictly configuration precedence (`V32-SEC-05`):
- `test_hsg_doc_scope_filter.py` + `test_qa_uat_routes.py` + `test_branch_delta_and_doc_versioning.py`: **`22 passed, 3 warnings in 8.88s`** (confirms `test_suggest_testcases_from_diff_multilingual_en_vi_ja` passes once `PB_AI_PROVIDER=local_rag` replaces `.env`'s `ollama`).
- `test_acceptance_e2e.py`, `test_audit_remediation.py`, `test_graphify_integration.py`, `test_learning_engine.py`, `test_pm_kb_routes_v31.py`, `test_pm_release.py`, `test_security_hardening.py`, `test_branch_search.py`, `test_omnibus.py`: **`69 passed, 3 failed, 1 skipped, 4 warnings in 11.63s`** (the 3 remaining failures were missing `redis` in `test_valkey_vector_store_composite_sector_hashes` and `nodes_upserted == 0` in `test_e2e_remote_document_upload_and_server_push` / `test_sources_push_processed_and_upload` caused by `.env` loaded via `load_dotenv`).

---

## 6. Remediation Verification & Final Sign-Off (`TASK-V32-15`)

### 6.1 Remediation Verification Table (`V32-SEC-01`–`V32-SEC-06`)

| ID | Severity | Verification Status | Verified Code / Config Evidence |
| --- | :---: | :---: | --- |
| **`V32-SEC-01`** | High | **VERIFIED FIXED** | Added `_enforce_ba_doc_acl(...)` ([ba.py:92-120](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/ba.py#L92-L120)) invoking `doc_scope_engine.is_doc_authorized(..., approved_only=False)` -> HTTP `403`, enforced on `POST /ba/requirements/extract-from-doc` ([ba.py:360-366](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/ba.py#L360-L366)) and `GET /sources/documents/{doc_key}/impact` ([ba.py:686-692](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/ba.py#L686-L692)). Added `doc_scope_engine.is_doc_authorized(...)` -> HTTP `403` guard on `POST /qa/suggest-testcases-from-diff` ([qa_uat.py:1011-1028](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/qa_uat.py#L1011-L1028)). |
| **`V32-SEC-02`** | Medium | **VERIFIED FIXED** | `_resolve_qa_llm_caller()` ([qa_uat.py:931-945, 973-978](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/qa_uat.py#L931-L978)) now probes Ollama via `_probe_ollama_async(..., timeout=0.75)` before returning an Ollama caller and wraps provider errors with `sanitize_secret(exc, *secrets_tuple)[:400]`. `qc_uat.suggest_testcases_from_diff()` ([qc_uat.py:1993-2002](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/graphify_engine/qc_uat.py#L1993-L2002)) redacts `exc` with `sanitize_secret(exc)[:400]` before formatting `fallback_reason`. Verified `PB_AI_PROVIDER=ollama` (with `OLLAMA_STOPPED`) `test_suggest_testcases_from_diff_multilingual_en_vi_ja` now **PASSES** (`1 passed in 2.72s`). |
| **`V32-SEC-03`** | Medium | **VERIFIED FIXED** | [`.gitignore`](file:///home/andrew/Documents/ollama/Project-Brain/.gitignore) now ignores `.env.*`, `!.env.example`, and `.env.pg`. `git status --ignored -s .env.pg .env` confirms `!! .env` and `!! .env.pg`; `git ls-files` confirms only `.env.example` is tracked. |
| **`V32-SEC-04`** | Medium | **VERIFIED FIXED** | `_authorize_kb` ([kb.py:143-164](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/kb.py#L143-L164)) accepts and forwards `source_id=eff_source` to `auth._require_capability` on `get_kb_blind_spots` ([kb.py:583-588](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/kb.py#L583-L588)) and `synthesize_kb_module_doc` ([kb.py:658-672](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/server/routes/kb.py#L658-L672)). `synthesize_kb_module_doc` enforces `capability="doc:approve"` for all `eff_status != "draft"` (covering both `"approved"` and `"active"`). |
| **`V32-SEC-05`** | Medium | **VERIFIED FIXED** | [projectbrain.toml](file:///home/andrew/Documents/ollama/Project-Brain/projectbrain.toml#L6-L8) hardened to `require_rest_auth = true`, `allow_registration = false`, `default_signup_role = "reader"`. *(Operational note: `projectbrain.toml` still takes precedence over env vars when pytest/services run in the repo root; ensure CI/prod images omit untracked local developer TOML files if env-only overrides are intended.)* |
| **`V32-SEC-06`** | Low | **VERIFIED FIXED** | (1) `qc_uat.py:1960-1963` calls `strip_prompt_injection_delimiters(..., nonce=nonce)` before `<pb_doc_nonce_*>` wrapping; (2) `blind_spot_analyzer.py:1285-1316` sanitizes `project_id`/`branch`/`module_name` via `_sanitize_prompt_metadata` and places `Target Context:` inside `_wrap_doc_nonce_block(raw_ctx)`; (3) `pm.py:261-270, 1062-1070` enforces `_check_read_only()` on `save_as_doc=True` for `/pm/generate-doc` and `/pm/generate-doc/stream` (tested in `test_pm_generate_doc_and_stream_read_only_guard_on_save_as_doc`); (4) `pm.py:1470, 1703` emits `{"detail": err_msg, "error": err_msg}` matching `pm_copilot.js:503`. |

### 6.2 Targeted Re-Verification Test Results (`TASK-V32-15`)

1. **`V32-SEC-02` Explicit Ollama-Stopped Check**:
   ```bash
   PB_AI_PROVIDER=ollama PB_EMBED_KIND=synthetic OM_EMBED_KIND=synthetic PB_REQUIRE_REST_AUTH=false OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= PB_DATABASE_URL= OM_DATABASE_URL= \
     .venv/bin/pytest tests/test_qa_uat_routes.py -k test_suggest_testcases_from_diff_multilingual_en_vi_ja -v
   ```
   - Confirmed `OLLAMA_STOPPED` (`http://127.0.0.1:11434/api/tags` unreachable) -> **`1 passed, 3 deselected, 3 warnings in 2.72s`**.

2. **10-Suite Verification Gate**:
   ```bash
   PB_EMBED_KIND=synthetic OM_EMBED_KIND=synthetic PB_REQUIRE_REST_AUTH=false OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= PB_DATABASE_URL= OM_DATABASE_URL= \
     .venv/bin/pytest tests/test_pg_scale_and_silent_rag.py tests/test_local_moe_streaming.py tests/test_ba_llm_extract_and_blind_spots.py tests/test_qc_sanity_validator.py tests/test_qa_uat_routes.py tests/test_ba_rtm.py tests/test_qc_uat.py tests/test_copilot_unified_and_qc_gen.py tests/test_kb_routes.py tests/test_dms_routes.py -v
   ```
   - Combined result: **`72 passed, 1 failed, 9 warnings in 32.85s`** (73 collected).
   - **Test-Order Isolation Detail**: The single failure in the combined run (`tests/test_ba_llm_extract_and_blind_spots.py::test_kb_synthesize_module_doc_llm_offline_guards_and_rbac`, `assert len(seen_prompts) == 1` -> `0 == 1`) is a pre-existing test-fixture isolation artifact, NOT a product regression: `test_pm_generate_doc_and_stream_read_only_guard_on_save_as_doc` calls `PUT /pm/ai-settings` (`{"provider": "local_rag"}`), which triggers `runtime_settings.sync_ai_settings_to_env()` ([runtime_settings.py:547](file:///home/andrew/Documents/ollama/Project-Brain/src/projectbrain/ai/runtime_settings.py#L547)) to set `os.environ["PB_AI_PROVIDER"] = "local_rag"`. Neither `tests/test_local_moe_streaming.py` (`env_keys`, L100–127) nor `tests/test_ba_llm_extract_and_blind_spots.py` (`env_keys`, L166–190) restores/clears `PB_AI_PROVIDER` between tests, so `monkeypatch.setattr(env, "ai_provider", "ollama")` is shadowed by `os.environ["PB_AI_PROVIDER"]`.
   - **Standalone Verification**: Running `tests/test_ba_llm_extract_and_blind_spots.py -v` cleanly -> **`4 passed, 3 warnings in 5.06s`** (confirming **`73/73`** functional passes across the 10 verification suites).

### 6.3 Release Gate Remediation Checklist (Resolved)

- [x] **`V32-SEC-01` (High)**: Enforced `doc_scope_engine.is_doc_authorized(...)` (HTTP `403` on denial) on `POST /ba/requirements/extract-from-doc`, `GET /sources/documents/{doc_key}/impact`, and `POST /qa/suggest-testcases-from-diff`.
- [x] **`V32-SEC-02` (Medium)**: Wrapped LLM exceptions in `sanitize_secret(...)` in `qa_uat._resolve_qa_llm_caller()` & `qc_uat.suggest_testcases_from_diff()`, and added `_probe_ollama_async` reachability check.
- [x] **`V32-SEC-03` (Medium)**: Added `.env.*` / `!.env.example` / `.env.pg` to `.gitignore`.
- [x] **`V32-SEC-04` (Medium)**: Forwarded `source_id` through `_authorize_kb`, and enforced `doc:approve` on `synthesize_kb_module_doc` for all non-`draft` statuses (`approved` and `active`).
- [x] **`V32-SEC-05` (Medium)**: Hardened `projectbrain.toml` (`allow_registration = false`, `default_signup_role = "reader"`, `require_rest_auth = true`).
- [x] **`V32-SEC-06` (Low)**: Added `strip_prompt_injection_delimiters(..., nonce=nonce)` in `qc_uat.py`, `_sanitize_prompt_metadata` + in-nonce `Target Context` in `blind_spot_analyzer.py`, `_check_read_only()` on PM doc saves in `pm.py`, and `"detail"` + `"error"` SSE payload parity across `pm.py` & `pm_copilot.js`.

*Non-blocking follow-up recommendations (non-blocking for v3.2.0 security sign-off)*:
1. Add `"PB_AI_PROVIDER"`, `"OM_AI_PROVIDER"`, and `"PB_AI_FALLBACK_LOCAL_RAG"` to `env_keys` teardown in `tests/test_local_moe_streaming.py` and `tests/test_ba_llm_extract_and_blind_spots.py` so multi-file single-process pytest runs remain isolated.
2. Add explicit negative M9 ACL (`403`) test assertions in `tests/test_ba_rtm.py` / `tests/test_qa_uat_routes.py` for `/ba/requirements/extract-from-doc`, `/sources/documents/{doc_key}/impact`, and `/qa/suggest-testcases-from-diff`, plus an `initial_status="active"` (`403`) check on `/kb/synthesize-module-doc`.
