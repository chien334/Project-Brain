# Security & Hardening Audit Report: Pillars 1, 2 & 3 (QC Compare, Translation Studio & Template Hub)

- **Stage**: Stage 6 (`workflow-security`) — Rule 1 Carbon Locked Deep Security Audit
- **Auditor**: `security-auditor` (`security-and-hardening`, read-only on application code)
- **Model Engine**: `gemini-4-carbon` (effort: `high`)
- **Audit Date**: December 25, 2026
- **Scope Target**: `/home/andrew/Documents/local-device/Project-Brain` (Pillars 1, 2, 3 backend engines, REST routes, DB/tenant layer, security guards, runtime AI settings, and SPA frontend modules)
- **Scope Integrity Digest (SHA-256 of 7 core files — initial audit)**: `daca60127059b0daba52352436188bdd6230af72f980dec4b00e04d25dccf6f1`
- **Re-Audit Scope Digest (SHA-256 of 9 core files — post-remediation)**: `d626c68fd4e6c122b5d54cba9bfa2ce0cb048d5878181290f2014ff0614ac22c`
- **Overall Verdict**: **`PASS`** *(Updated from initial `FAIL` after adversarial re-audit verified remediation of all `HIGH`, `MEDIUM`, and targeted `LOW` findings: `SEC-P123-01`..`06`, `SEC-P123-09`. Two residual non-blocking `LOW` backlog items remain: `SEC-P123-07`, `SEC-P123-08`.)*

---

## 1. Executive Summary

An adversarial, read-only source-code security audit was performed across all new and modified backend and frontend code supporting **Pillar 1 (QC Multi-Member Compare)**, **Pillar 2 (Air-Gapped Translation Studio)**, and **Pillar 3 (Dynamic Uploaded Template Hub)** against OWASP Top 10 (2021), OWASP Top 10 for LLM Applications (2025), and Project-Brain invariants (`INV-RBAC-01..03`, `INV-SEC-01..08`).

Most foundational controls are well implemented: SQL parameterization (`?` placeholders with quote-aware PostgreSQL translation), per-project filesystem path jails (`resolve_project_jailed_path(..., allow_subdirs=False)`), `drop_project_database()` symlink-safe blob cleanup, safe download headers (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox`), CWE-1236 formula neutralization across `.xlsx`/`.csv` exports and LLM-translated spreadsheet cells (while preserving original `data_type == 'f'` formulas), M9 DMS ACL enforcement before reading document content in `/translate/dms-doc`, nonce-wrapped prompt-injection fencing with delimiter/image stripping, rate limiting on `/translate/*` and LLM-backed `/qa/compare`, zero hardcoded secrets, and zero XSS / inline-handler sinks in the audited frontend modules (`script-src 'self'`, `escapeHTML`, `PBWorkbench.renderSafeMarkdown` + vendored `DOMPurify`).

However, the audit identified **two `HIGH`-severity Broken Access Control findings** that violate Project-Brain's core authorization and tenant-isolation invariants, resulting in a **`FAIL`** verdict:

1. **`SEC-P123-01` (`HIGH`)**: Non-admin `collaborator` accounts with `doc:write` can create or overwrite `__global__` and `is_builtin=1` templates through the legacy `/dms/templates` write endpoints (`POST /dms/templates`, `PUT /dms/templates`, `PUT /dms/templates/{template_key}`), because neither `routes/docs_governance.py` nor `doc_governance.upsert_template()` enforces admin-only checks for `__global__` or protects `is_builtin=1` rows.
2. **`SEC-P123-02` (`HIGH`)**: Non-admin accounts with `allowed_projects="*"` and restricted per-project memberships (e.g., `kb_reader` or `doc_reader` on Project B) can bypass tenant membership checks to **read, download, render-export, modify, or delete** Project B's templates via `/templates/{template_id}*` by omitting the optional `project_id` parameter.

Three `MEDIUM` findings were also identified: missing `/templates` and `/translate` prefixes in `server/api.py`'s central `rest_auth_middleware`, missing `uat:write` capability check on `POST /qa/generate-testcases` when `auto_add_to_cycle=true`, and incomplete OOXML macro detection in `validate_no_office_macros()` (Excel 4.0 macrosheets, relationship-linked VBA payloads, `[Content_Types].xml` macroEnabled declarations, and embedded macro-enabled OLE files).

---

## 2. Vulnerability Findings Summary

| Finding ID | Severity | OWASP / LLM Category | CWE | Invariant | Location | Status |
|---|---|---|---|---|---|---|
| **SEC-P123-01** | `HIGH` | A01:2021 Broken Access Control | CWE-863, CWE-285 | Builtin/`__global__` Protection | `routes/docs_governance.py:1374-1449`, `doc_governance.py:2075-2144` | **REMEDIATED (VERIFIED)** |
| **SEC-P123-02** | `HIGH` | A01:2021 Broken Access Control (IDOR) | CWE-639, CWE-863 | `INV-RBAC-02`, `INV-RBAC-03` | `routes/templates.py:561-869`, `template_hub.py:2521-2537` | **REMEDIATED (VERIFIED)** |
| **SEC-P123-03** | `MEDIUM` | A01:2021 / A05:2021 Misconfiguration | CWE-862, CWE-1188 | `INV-RBAC-01..02` (Defense-in-Depth) | `server/api.py:139-185, 1504-1680` | **REMEDIATED (VERIFIED)** |
| **SEC-P123-04** | `MEDIUM` | A01:2021 Broken Access Control | CWE-863 | `INV-RBAC-02` | `routes/qa_uat.py:1316-1325` | **REMEDIATED (VERIFIED)** |
| **SEC-P123-05** | `MEDIUM` | A04:2021 / A08:2021 Integrity Failures | CWE-434, CWE-506 | `INV-SEC-01`, `INV-SEC-02` | `server/security_guards.py:89-120, 349-456` | **REMEDIATED (VERIFIED)** |
| **SEC-P123-06** | `LOW` | A01:2021 / A05:2021 Info Exposure | CWE-200 | `INV-SEC-04` | `translator.py:3315, 3914`, `routes/translate.py:340-356, 1004, 1043, 1071` | **REMEDIATED (VERIFIED)** |
| **SEC-P123-07** | `LOW` | A04:2021 / LLM10:2025 Unbounded Consumption | CWE-770, CWE-799 | Rate Limiting | `routes/qa_uat.py:1206, 1303` | **OPEN (BACKLOG)** |
| **SEC-P123-08** | `LOW` | A04:2021 / A03:2021 Input Validation | CWE-400, CWE-1236 | `INV-SEC-02`, `INV-SEC-03` | `server/security_guards.py:304-322, 787-793` | **OPEN (BACKLOG)** |
| **SEC-P123-09** | `LOW` | A04:2021 / A09:2021 Validation & Logging | CWE-20, CWE-778 | Auditability & Boundary Hygiene | `qc_compare.py:1650`, `template_hub.py:3231, 3275`, `routes/qa_uat.py:1353-2213`, `routes/translate.py:802-805, 913-915` | **REMEDIATED (VERIFIED)** |
| **SEC-P123-10** | `INFO` | Operational & Architectural Notes | — | Production Config / Proxy Limits | `routes/templates.py:451-453, 537-538, 645-646`, Starlette multipart | **ADVISORY** |

---

## 3. Detailed Findings

### SEC-P123-01 (`HIGH`): Non-Admin Overwrite of `__global__` and `is_builtin=1` Templates via Legacy `/dms/templates` Routes

- **OWASP**: A01:2021 Broken Access Control (CWE-863, CWE-285)
- **Affected Files & Lines**:
  - `src/projectbrain/server/routes/docs_governance.py:1369-1439` (`_handle_upsert_template`, `POST /dms/templates`, `PUT /dms/templates`, `PUT /dms/templates/{template_key}`)
  - `src/projectbrain/graphify_engine/doc_governance.py:2075-2144` (`upsert_template`)
- **Evidence**:
  - The new `/templates/*` routes enforce `require_admin_if_global=True` and reject non-admin edits to `is_builtin=1` templates (`routes/templates.py:447, 533, 603-612, 641, 783-792`).
  - By contrast, the legacy `_handle_upsert_template()` in `routes/docs_governance.py:1369-1384` sets `scope_proj = None` when `req.project_id` is `"__global__"` (the default) and calls `_require_capability(request, min_role="collaborator", capability="doc:write", project_id=None)` without requiring `role == "admin"`.
  - Downstream, `doc_governance.upsert_template()` (`doc_governance.py:2112-2143`) executes `INSERT INTO document_templates ... ON CONFLICT (project_id, template_key) DO UPDATE SET title=..., target_persona=..., doc_role=..., description=..., markdown_template=..., variables_json=..., updated_at=...` with zero check for `project_id == "__global__"` or existing `is_builtin == 1`.
- **Security Impact**:
  - Any non-admin `collaborator` with `allowed_projects="*"` and `doc:write` (`developer`, `ba`, `qc`, `tech_lead`, `pm`) can create or overwrite arbitrary `__global__` and built-in templates used across **all** tenant projects, including modifying prompt templates injected into LLM document generation pipelines.
- **Recommended Remediation**:
  1. In `routes/docs_governance.py:_handle_upsert_template()`, pass `min_role="admin"` (or explicitly raise `HTTP 403`) whenever `is_global` is `True`.
  2. In `doc_governance.upsert_template()`, inspect any existing `(project_id, template_key)` row prior to upsert and reject non-admin writes when `proj == "__global__"` or `existing["is_builtin"] == 1`, or delegate directly to `template_hub.create_markdown_template()`.

---

### SEC-P123-02 (`HIGH`): Cross-Project Template IDOR & Membership Restriction Bypass When `project_id` Is Omitted

- **OWASP**: A01:2021 Broken Access Control / IDOR (CWE-639, CWE-863)
- **Affected Files & Lines**:
  - `src/projectbrain/server/routes/templates.py:561-577` (`GET /templates/{template_id}`)
  - `src/projectbrain/server/routes/templates.py:581-624` (`PUT /templates/{template_id}`)
  - `src/projectbrain/server/routes/templates.py:700-724` (`GET /templates/{template_id}/download`)
  - `src/projectbrain/server/routes/templates.py:728-759` (`POST /templates/{template_id}/render-export`)
  - `src/projectbrain/server/routes/templates.py:763-799` (`DELETE /templates/{template_id}`)
  - `src/projectbrain/graphify_engine/template_hub.py:2521-2537` (`get_hub_template`)
- **Evidence**:
  - All five endpoints accept `project_id: Optional[str] = None`.
  - When `project_id` is omitted, `scope_proj` is `None`. In `_authorize_templates()` (`routes/templates.py:204-212`), `auth._require_capability(..., project_id=None)` skips `resolve_project_auth_context()` (`routes/auth.py:1379-1400`) for accounts with `allowed_projects="*"` — which is the default for accounts whose per-project permissions are constrained through `project_memberships` (`kb_reader`, `doc_reader`, or non-member).
  - `template_hub.get_hub_template(template_id, project_id=None)` (`template_hub.py:2529-2535`) bypasses tenant scoping whenever `project_id is None`.
  - In `PUT /templates/{template_id}` (`routes/templates.py:615-621`) and `DELETE /templates/{template_id}` (`routes/templates.py:794-798`), the handler then forwards `project_id=existing.get("project_id")` (the victim project) directly to `update_hub_template()` / `delete_hub_template()` without re-checking the caller's membership or write restrictions on that project.
  - Note: Accounts with explicit `allowed_projects != "*"` are blocked with `403` (`omitted_project_id`), and `POST /templates/{id}/set-default` and `POST /templates/{id}/clone` require `req.project_id` and validate correctly.
- **Security Impact**:
  - A non-admin user holding `allowed_projects="*"` and restricted membership (e.g., `kb_reader`/`doc_reader`) on Project B can read, download, render-export, modify, or delete Project B's private templates by omitting `project_id` and supplying Project B's `template_id`.
- **Recommended Remediation**:
  1. Require `project_id` on all project-template endpoints (or accept omission strictly for `admin` / `__global__` templates).
  2. After resolving `existing`, whenever `existing["project_id"] != "__global__"`, re-run `_authorize_templates(request, min_role=..., capability=..., project_id=existing["project_id"], is_write=...)` so per-project `project_memberships` (`kb_reader`, `doc_reader`, or non-member) are enforced against the actual owning project.

---

### SEC-P123-03 (`MEDIUM`): `/templates` and `/translate` Missing from Central `rest_auth_middleware`

- **OWASP**: A01:2021 Broken Access Control / A05:2021 Security Misconfiguration (CWE-862, CWE-1188)
- **Affected Files & Lines**:
  - `src/projectbrain/server/api.py:139-175` (`_PROTECTED_REST_PREFIXES`, `_PROJECT_SCOPED_PREFIXES`)
- **Evidence**:
  - Neither `"/templates"` nor `"/translate"` appears in `_PROTECTED_REST_PREFIXES` (`server/api.py:139-161`) or `_PROJECT_SCOPED_PREFIXES` (`server/api.py:163-175`).
  - Route handlers in `routes/templates.py` and `routes/translate.py` do call `_authorize_templates()` and `_authorize_translate()` individually, preventing anonymous bypass when `PB_REQUIRE_REST_AUTH=true`. However, bypassing `rest_auth_middleware` disables:
    - Central `401` enforcement and `portal:only` allowlisting;
    - Central `allowed_projects` / `project_memberships` checks;
    - `request_username_ctx` / `request_role_ctx` / `request_persona_ctx` ContextVar propagation;
    - Fail-closed protection for any future endpoints added under `/templates` or `/translate`.
- **Recommended Remediation**:
  - Add `"/templates"` and `"/translate"` to both `_PROTECTED_REST_PREFIXES` and `_PROJECT_SCOPED_PREFIXES` in `server/api.py`.
  - Coordinate with `_READ_ONLY_POST_ROUTES` (or handle read-only translation POSTs with `save_job=false` explicitly) so internal `reader` accounts retain non-persisting text translation while `client` (`portal:only`), `save_job=true`, and `save_as_doc=true` remain blocked `403`.

---

### SEC-P123-04 (`MEDIUM`): Missing `uat:write` Capability Check on `POST /qa/generate-testcases` with `auto_add_to_cycle=true`

- **OWASP**: A01:2021 Broken Access Control (CWE-863)
- **Affected Files & Lines**:
  - `src/projectbrain/server/routes/qa_uat.py:1303-1335, 1653-1686` (`post_generate_testcases`)
  - Compare: `src/projectbrain/gateway/presets.py:199-214`, `routes/qa_uat.py:1048, 2598-2603`
- **Evidence**:
  - `post_generate_testcases` authorizes `capability="qa:run"` only (`routes/qa_uat.py:1312`).
  - When `req.auto_add_to_cycle` is `True` and `req.target_cycle_id` is provided (`routes/qa_uat.py:1653`), it calls `qc_uat.add_uat_execution()` directly without verifying `capability="uat:write"`.
  - In `gateway/presets.py:199-214`, the `developer` preset includes `qa:run` but **not** `uat:write` (whereas `post_uat_cycle_execution` at `qa_uat.py:1048` and `post_merge_comparison` at `qa_uat.py:2601` strictly enforce `uat:write`).
- **Security Impact**:
  - Accounts holding `qa:run` without `uat:write` (such as `developer`) can insert test execution records into UAT cycles.
- **Recommended Remediation**:
  - Mirror `post_merge_comparison` (`routes/qa_uat.py:2598-2603`): whenever `req.auto_add_to_cycle and str(req.target_cycle_id or "").strip()`, require `capability="uat:write"` via `_authorize_qa_mutation(request, project_id=req.project_id, capability="uat:write", source_id=req.source_id)`.

---

### SEC-P123-05 (`MEDIUM`): Incomplete OOXML Macro Detection Beyond Standard VBA Entry Names

- **OWASP**: A04:2021 Insecure Design / A08:2021 Software and Data Integrity Failures (CWE-434, CWE-506)
- **Affected Files & Lines**:
  - `src/projectbrain/server/security_guards.py:89-97, 332-360` (`MACRO_OFFICE_EXTENSIONS`, `validate_no_office_macros`)
  - Fallback mirrors: `template_hub.py:124`, `qc_compare.py:130`, `translator.py:293`
- **Evidence**:
  - Standard macro extensions (`.docm`, `.xlsm`, `.pptm`, `.dotm`, `.xltm`, `.potm`) and ZIP entries matching `vbaproject.bin`, `vbaprojectsignature.bin`, `vbadata.xml`, or `^(?:word|xl|ppt)/.*(?:vba|macros?).*\.bin$` are rejected with `400 macros_forbidden` **before** `openpyxl`/`python-docx`/`python-pptx` opens them.
  - However, filename-only inspection does not catch:
    1. **Excel 4.0 XLM macro sheets** (`xl/macrosheets/*.xml`, `xl/intlMacrosheets/*.xml`).
    2. **Renamed VBA parts** referenced via OOXML relationship types inside `_rels/*.rels` (`http://schemas.microsoft.com/office/2006/relationships/vbaProject` or `xlMacrosheet`).
    3. **`[Content_Types].xml` overrides** declaring `macroEnabled` MIME types inside a file renamed to `.docx`/`.xlsx`/`.pptx`.
    4. **Embedded macro-enabled Office objects** stored under `word/embeddings/`, `xl/embeddings/`, or `ppt/embeddings/` (e.g., nested `.docm`/`.xlsm` packages).
  - Additionally, calling `validate_no_office_macros()` standalone skips ZIP inspection if bytes do not begin with `b"PK\x03\x04"` (mitigated on upload routes because `validate_upload_bytes()` rejects non-`PK\x03\x04` Office files).
- **Recommended Remediation**:
  - Extend `validate_no_office_macros()` (and remove duplicated fallback logic) to:
    - Reject `xl/(?:intl)?macrosheets/` paths and embedded macro-enabled Office extensions under `embeddings/`.
    - Parse `[Content_Types].xml` and `*.rels` via `safe_parse_xml()` to block `macroEnabled` content types and `vbaProject` / `xlMacrosheet` / `xlIntlMacrosheet` relationship types.
    - Keep `validate_upload_bytes()` mandatory ahead of all parser calls (already enforced in all 3 upload pipelines).

---

### SEC-P123-06 (`LOW`): Internal `output_artifact_key` Exposed in Translation JSON Responses

- **OWASP**: A01:2021 / A05:2021 Information Exposure (CWE-200)
- **Affected Files & Lines**:
  - `src/projectbrain/graphify_engine/translator.py:3262` (`translate_file_bytes`)
  - `src/projectbrain/graphify_engine/translator.py:3808` (`_row_to_job_dict`)
  - `src/projectbrain/server/routes/translate.py:340-343` (`_strip_file_result`)
- **Evidence**:
  - Unlike Template Hub (`template_hub.py:640`, `routes/templates.py:48-53`, `routes/docs_governance.py:1236`), which omits `file_storage_key` from every response, `_strip_file_result()` only strips `output_bytes` and leaves `output_artifact_key` (flat `<uuid4_hex>.<ext>`, no OS directory path) in JSON from `POST /translate/file`, `GET /translate/jobs`, and `GET /translate/jobs/{job_id}`.
- **Recommended Remediation**:
  - Strip `output_artifact_key` from API responses in `routes/translate.py` (using a `has_artifact: bool` field alongside `download_url`).

---

### SEC-P123-07 (`LOW`): Missing Rate Limiting on LLM-Triggering QA Endpoints

- **OWASP**: A04:2021 Insecure Design / OWASP LLM10:2025 Unbounded Consumption (CWE-770, CWE-799)
- **Affected Files & Lines**:
  - `src/projectbrain/server/routes/qa_uat.py:1206` (`post_suggest_testcases_from_diff`)
  - `src/projectbrain/server/routes/qa_uat.py:1303` (`post_generate_testcases`)
- **Evidence**:
  - `/translate/*` (`translate_rate_limiter`) and `/qa/compare` when `use_llm_tiebreak=true` (`_compare_llm_rate_limiter` at `qa_uat.py:2475`) enforce sliding-window rate limits returning `429` + `Retry-After`.
  - `POST /qa/suggest-testcases-from-diff` and `POST /qa/generate-testcases` can invoke external/local LLMs when `use_llm=true`, but have no rate-limiter check.
- **Recommended Remediation**:
  - Apply `_compare_llm_rate_limiter.check_or_raise(...)` (or a dedicated QA generation limiter returning `429` + `Retry-After`) whenever `req.use_llm` is `True`.

---

### SEC-P123-08 (`LOW`): Fail-Open PDF Page Cap & CWE-1236 Edge-Case Hardening

- **OWASP**: A04:2021 / A03:2021 (CWE-400, CWE-1236)
- **Affected Files & Lines**:
  - `src/projectbrain/server/security_guards.py:304-322` (`_check_pdf_page_count`)
  - `src/projectbrain/server/security_guards.py:99, 787-793` (`sanitize_spreadsheet_cell`)
- **Evidence**:
  - `_check_pdf_page_count()` swallows all exceptions and sets `page_count = None`, allowing malformed/encrypted PDFs that fail `pypdf` parsing to skip the page-count cap.
  - `sanitize_spreadsheet_cell()` correctly prefixes leading `=`, `+`, `-`, `@`, `\t`, `\r` with `'`, meeting the spec baseline, but does not inspect leading ASCII/Unicode spaces before a trigger (e.g., `"  =..."`), leading `\n`, fullwidth `＝` (`\uff1d`), or leading `|` (legacy LibreOffice Calc / DDE trigger).
- **Recommended Remediation**:
  - Fail closed with `HTTP 400` on unexpected PDF parser failures (or strictly reject encrypted/corrupt PDFs when page caps are enforced).
  - Harden `sanitize_spreadsheet_cell()` to neutralize leading triggers after `lstrip(" \t\r\n\u00a0")` as well as `|` / `\uff1d` if targeting heterogeneous spreadsheet viewers.

---

### SEC-P123-09 (`LOW`): Input Validation & Audit Attribution Gaps

- **OWASP**: A04:2021 / A09:2021 Security Logging & Monitoring Failures (CWE-20, CWE-778)
- **Affected Files & Lines**:
  - `src/projectbrain/graphify_engine/qc_compare.py:1621-1626`: `float("nan") <= 0.0 or float("nan") > 1.0` evaluates to `False`, bypassing `similarity_threshold` bounds validation. Add `not math.isfinite(eff_threshold)`.
  - `src/projectbrain/graphify_engine/template_hub.py:3227-3298` (`delete_hub_template`): hardcodes `actor_username="system"` in `_emit_template_audit_safe()`, losing operator attribution on deletions. Pass `actor_username` from `routes/templates.py:794`.
  - `src/projectbrain/graphify_engine/qc_compare.py:2174` (`save_testcase_set`): stores caller-supplied `template_id` without verifying ownership in `project_id`/`__global__` (no read leak occurs because exports resolve via `template_hub.resolve_effective_template(proj, template_id=...)`).
  - `src/projectbrain/server/routes/translate.py:780` (`post_translate_dms_doc`): does not call `validate_doc_key()` explicitly on `req.doc_key` / `req.target_doc_key` (mitigated downstream by parameterized SQL and `doc_versioning.derive_doc_key()` slugging at `doc_versioning.py:788-803`).

---

### SEC-P123-10 (`INFO`): Deployment Configuration & Multipart Buffering Notes

- **Anonymous admin fallback in `routes/templates.py:451-453, 537-538, 645-646`**: Sets `actor["role"] = "admin"` when `target_proj == "__global__"` and `account is None`. Reachable **only** when `PB_REQUIRE_REST_AUTH=false` and no credential is supplied. Ensure production deployments enforce `PB_REQUIRE_REST_AUTH=true` (forced automatically when `is_odc_local_only()` is active).
- **Reverse-proxy upload body caps**: `_read_upload_bounded()` enforces byte caps in application code (`templates.py:359`, `translate.py:321`, `qa_uat.py:419`), but Starlette buffers `request.form()` / `UploadFile` before route logic runs. Maintain `client_max_body_size` limits in Nginx (`nginx/`) aligned with `PB_MAX_UPLOAD_MB`.
- **Original Excel formula preservation**: `_translate_xlsx_bytes()` (`translator.py:2212-2216, 2384-2387`) preserves pre-existing formulas (`data_type == 'f'` or leading `=`) in uploaded `.xlsx` files by design while neutralizing all LLM-translated strings.

---

## 4. Project-Brain Invariant & Checklist Verification Matrix

| Check Area | Invariant | Result | Evidence |
|---|---|---|---|
| `client` (`portal:only`) blocked `403` on `/qa/*`, `/translate/*`, `/templates/*` | `INV-RBAC-01` | **PASS** | Explicit `portal:only` / `persona == "client"` checks in `routes/qa_uat.py:331`, `routes/translate.py:182`, `routes/templates.py:217` (note `SEC-P123-03` for middleware defense-in-depth). |
| `auditor`, `trainee`, `kb_reader`, `doc_reader` blocked from mutations, `save_job=true`, `save_as_doc=true`, cross-user job reads/downloads | `INV-RBAC-02` | **FAIL** | Passed on `/qa/*` (save_as_set, compare, merge, mutations) and `/translate/*` (`_is_restricted_role`, `_scoped_job_creator` at `routes/translate.py:194-236`, `translator.py:3958-3960, 3989-3991`). **Failed** on `PUT/DELETE /templates/{id}` when `project_id` omitted (`SEC-P123-02`) and `POST /qa/generate-testcases` `auto_add_to_cycle=true` for non-`uat:write` collaborators (`SEC-P123-04`). |
| Cross-project IDOR isolation (sets, comparisons, glossary, jobs, templates) | `INV-RBAC-03` | **FAIL** | Passed on `qc_compare` (`WHERE id = ? AND project_id = ?`), `translator` glossary/jobs (`WHERE id = ? AND project_id = ?`), and `qc_uat`. **Failed** on `/templates/{template_id}*` when `project_id` is omitted by `allowed_projects="*"` users (`SEC-P123-02`). |
| Builtin & `__global__` template mutation protection | `INV-RBAC-02` | **FAIL** | Enforced on `/templates/*` (`routes/templates.py:447, 533, 603-612, 783-792`), **bypassed** on legacy `POST/PUT /dms/templates` (`SEC-P123-01`). |
| M9 DMS ACL enforcement before reading doc content in `/translate/dms-doc` | `INV-SEC-06` | **PASS** | `routes/translate.py:811-818` calls `sources._enforce_doc_access(..., approved_only=is_trainee)` BEFORE `_resolve_dms_doc_version` or `_load_full_dms_markdown`. |
| Macro rejection (`.docm`/`.xlsm`/`.pptm`, `vbaProject.bin`, macro `.bin`) before OOXML parsing | `INV-SEC-01` | **PARTIAL** | Standard extensions and VBA `.bin` paths blocked `400` pre-parse (`security_guards.py:332-360`); XLM macrosheets, rel-linked VBA, `[Content_Types].xml`, and embedded OLE macro files remain uninspected (`SEC-P123-05`). |
| Zip-Slip, symlinks, compression bombs, PDF page caps, bounded upload reads | `INV-SEC-02` | **PASS** *(Low note)* | `validate_zip_archive()` (`security_guards.py:182-301`) blocks absolute/drive paths, `..`, symlinks, entry caps, declared & streamed bomb ratios. Bounded reads in all 3 route modules. Corrupt PDF fails open (`SEC-P123-08`). |
| Path traversal & file jailing; no raw OS paths / storage keys exposed | `INV-SEC-04` | **PASS** *(Low note)* | `resolve_project_jailed_path(..., allow_subdirs=False)` enforced in `template_hub.py:553`, `translator.py:3211, 4018`, `routes/translate.py:926`. `drop_project_database()` blob cleanup (`tenant_manager.py:3641-3679`) checks symlinks and `is_relative_to(base_root)`. `file_storage_key` stripped everywhere; `output_artifact_key` still returned (`SEC-P123-06`). |
| CWE-1236 formula neutralization while preserving original `.xlsx` formulas | `INV-SEC-03` | **PASS** *(Low note)* | Verified on `qc_compare.py:2754-2986`, `qc_uat.py:766-835`, `template_hub.py:1800-1985, 2116-2121, 2169-2177`, and `translator.py:2355-2387, 2638-2652, 3762-3768`. Hardening note in `SEC-P123-08`. |
| Safe download headers (`attachment`, `nosniff`, `sandbox`) | `INV-SEC-05` | **PASS** | Verified in `routes/templates.py:270`, `routes/translate.py:266`, and `routes/qa_uat.py:436`. |
| 100% parameterized `?` SQL queries (SQLite + PG) | `INV-SEC-07` | **PASS** | Audited all SQL statements in `template_hub.py`, `qc_compare.py`, `translator.py`, `doc_governance.py`, `core/db.py`, and `core/tenant_manager.py`. Zero f-string interpolation of user values; quote-aware `? -> %s` translation verified in `core/db.py:604-617`. |
| Nonce-wrapped prompt fencing & external Markdown image stripping | `INV-SEC-07` | **PASS** | Verified in `template_hub.py:2365-2440`, `qc_compare.py:1546-1586`, `qc_uat.py:1964-2016`, `translator.py:1100-1155, 1374`, and `ai/runtime_settings.py:2690-2750, 4044-4047`. |
| Zero XSS sinks, inline handlers, `javascript:` URLs, & CSP compliance | `INV-SEC-08` | **PASS** | Audited all 9 frontend files (`qc_compare.js`, `translator_studio.js`, `template_hub.js`, `qc_workbench.js`, `spec_studio.js`, `pm_copilot.js`, `persona_nav.js`, `app.js`, `index.html`). Zero inline `on*=` attributes, zero inline `<script>`, zero `javascript:` URLs, zero `eval`/`new Function`/`document.write`/`outerHTML`. Markdown renders via `PBWorkbench.renderSafeMarkdown()` (`workbench_bridge.js:158-340`: HTML-escape → block images → `isSafeUrl()` → vendored `DOMPurify.sanitize()`). `app.js:5696, 5786, 5897` `insertAdjacentHTML` insert `escapeHTML()`-escaped badges only. Server sets `script-src 'self'` CSP (`server/api.py:265-282`). |
| Rate limiting on LLM-triggering routes (`429` + `Retry-After`) | `INV-SEC-08` | **PARTIAL** | Present on `/translate/*` (`translate_rate_limiter`) and `/qa/compare` LLM tie-break (`qa_uat.py:2475`); missing on `/qa/generate-testcases` and `/qa/suggest-testcases-from-diff` (`SEC-P123-07`). |
| Hardcoded secrets / credential leakage | — | **PASS** | Zero API keys, tokens, or private keys found in `src/projectbrain/`. `security_guards.py:687` reads `PB_SECRET_KEY` from env; `sanitize_secret()` masks LLM errors. |

---

## 5. Recommended Fix Order & Sign-Off

1. **P0 (Release Blockers — required to flip `FAIL` -> `PASS`)**:
   - Fix **`SEC-P123-01`**: Admin-gate `__global__` and protect `is_builtin=1` rows in `routes/docs_governance.py:_handle_upsert_template()` and `graphify_engine/doc_governance.py:upsert_template()`.
   - Fix **`SEC-P123-02`**: Re-authorize against `existing["project_id"]` (or mandate `project_id`) on `GET/PUT/DELETE /templates/{template_id}`, `GET /templates/{template_id}/download`, and `POST /templates/{template_id}/render-export`.
2. **P1 (Same Hardening Pass — Medium)**:
   - Fix **`SEC-P123-03`**: Register `"/templates"` and `"/translate"` in `server/api.py` `_PROTECTED_REST_PREFIXES` and `_PROJECT_SCOPED_PREFIXES`.
   - Fix **`SEC-P123-04`**: Enforce `capability="uat:write"` when `auto_add_to_cycle=true` on `POST /qa/generate-testcases`.
   - Fix **`SEC-P123-05`**: Expand `validate_no_office_macros()` to check XLM macrosheets, `[Content_Types].xml`, `*.rels` macro relationships, and embedded macro-enabled Office packages.
3. **P2 (Defense-in-Depth — Low)**:
   - Remediate **`SEC-P123-06`** (`output_artifact_key`), **`SEC-P123-07`** (QA LLM rate limit), **`SEC-P123-08`** (PDF fail-closed + formula whitespace/pipe hardening), and **`SEC-P123-09`** (`math.isfinite`, deletion audit actor, `validate_doc_key`, `template_id` ownership check).
4. **Verification**: Add targeted regression tests covering legacy `/dms/templates` global/builtin write denials, omitted-`project_id` cross-project template access denials for `allowed_projects="*"` restricted members, `developer` `auto_add_to_cycle=true` denial (`403`), XLM/rels macro fixture rejections (`400 macros_forbidden`), and `NaN` threshold rejection (`400`).

## 6. Post-Remediation Re-Audit Addendum (December 25, 2026)

Re-verification was performed directly against the patched source files (read-only) alongside the reported 13-file regression suite result in `docs/reports/test_report.json` (`218/218` passed, `0` failed, incl. `11` new security & P1 regression tests).

| Finding ID | Re-Audit Status | Verified Remediation Evidence | Residual / Defense-in-Depth Note |
|---|---|---|---|
| **SEC-P123-01** (`HIGH`) | **VERIFIED CLOSED** | `routes/docs_governance.py:1374-1449` blocks restricted roles/personas/memberships (`client`, `auditor`, `trainee`, `kb_reader`, `doc_reader`, `portal:only`), rejects non-admin writes when `project_id == "__global__"` (`global_template_admin_only`), and queries existing `is_builtin` flag to block non-admin overwrites (`builtin_template_protected`). | Defense-in-depth `INFO`: `doc_governance.upsert_template()` itself (`doc_governance.py:2075-2144`) still relies on route-layer enforcement; add a service-layer guard if internal Python callers are introduced later. |
| **SEC-P123-02** (`HIGH`) | **VERIFIED CLOSED** | `routes/templates.py:561-580` defines `_reauthorize_for_resolved_template()`, invoked on all 5 `{template_id}` routes (`GET`, `PUT`, `GET /download`, `POST /render-export`, `DELETE` at lines `599, 633, 757, 793, 840`). When `actual_proj != "__global__"` and `scope_proj != actual_proj`, caller is re-authorized against the actual owning project's membership/capabilities (and `account`/`actor` updated on `PUT`/`DELETE`). Non-admin `__global__` and `is_builtin` protections remain enforced. | None. Passing mismatched `project_id` returns `404`; omitting `project_id` for an unauthorized project returns `403`. |
| **SEC-P123-03** (`MEDIUM`) | **VERIFIED CLOSED** | `server/api.py:139-185` adds `"/templates"` and `"/translate"` to both `_PROTECTED_REST_PREFIXES` and `_PROJECT_SCOPED_PREFIXES`. `_is_read_only_translate_or_template_post()` (`server/api.py:1504-1522`) allows non-persisting internal `reader` POSTs only for `/templates/{id}/render-export`, `/translate` & `/translate/stream` (`save_job` falsy), and `/translate/dms-doc` (`save_as_doc` and `save_job` falsy), failing closed if `json_payload` is missing. `has_portal_only` (`client`) runs before the `reader` branch and blocks all `/templates/*` and `/translate/*` routes `403`. | None. |
| **SEC-P123-04** (`MEDIUM`) | **VERIFIED CLOSED** | `routes/qa_uat.py:1316-1325` computes `has_auto_add = bool(req.auto_add_to_cycle and str(req.target_cycle_id or "").strip())` and calls `_authorize_qa_mutation(request, project_id=req.project_id, capability="uat:write", source_id=req.source_id)`, blocking `developer` (and any account lacking `uat:write`) with `403`. | None. |
| **SEC-P123-05** (`MEDIUM`) | **VERIFIED CLOSED** | `server/security_guards.py:98-120, 349-456` now blocks `xl/(?:intl)?macrosheets/`, embedded macro-enabled Office packages & macro `.bin` files under `embeddings/`, `[Content_Types].xml` declaring `macroenabled|vbaproject`, and `*.rels` referencing `vbaProject|xlMacrosheet|xlIntlMacrosheet`. Metadata XML reads are capped at 2 MiB (`_MAX_OFFICE_MACRO_XML_BYTES`, failing closed `400 invalid_office_xml`) and parsed via `safe_parse_xml()` (`defusedxml`, no DTD/entities). | Minor non-blocking `INFO`: strip leading `./` from `low` before matching `^xl/` / `^(?:word|xl|ppt)/` (currently mitigated by basename, `[Content_Types].xml`, and `*.rels` checks). |
| **SEC-P123-06** (`LOW`) | **VERIFIED CLOSED** | `translator.py:3315, 3914` exposes `has_artifact` instead of `output_artifact_key`, and `routes/translate.py:340-356, 1004, 1043, 1071` strips `output_artifact_key` from `POST /translate/file`, `POST /translate/dms-doc`, `GET /translate/jobs`, and `GET /translate/jobs/{job_id}`. | None. |
| **SEC-P123-09** (`LOW`) | **VERIFIED CLOSED** | `qc_compare.py:1650` checks `not math.isfinite(eff_threshold)`; `template_hub.py:3231, 3275` & `routes/templates.py:864` propagate `actor_username` into deletion audit logs; `routes/qa_uat.py:1353-1355, 1777-1779, 2166-2168, 2211-2213` validate `template_id` ownership against `proj`; `routes/translate.py:802-805, 913-915` explicitly run `validate_doc_key()` on `doc_key` and `target_doc_key`. | None. |
| **SEC-P123-07** (`LOW`) | **OPEN (BACKLOG)** | Not modified in this pass; QA LLM generation endpoints remain without sliding-window rate limits. | Track in next hardening sprint. |
| **SEC-P123-08** (`LOW`) | **OPEN (BACKLOG)** | Not modified in this pass; `_check_pdf_page_count()` remains fail-open on corrupt PDFs and `sanitize_spreadsheet_cell()` covers baseline prefixes `("=", "+", "-", "@", "\t", "\r")`. | Track in next hardening sprint. |

### Updated Invariant Status
- `INV-RBAC-01` (client `portal:only` block): **PASS**
- `INV-RBAC-02` (restricted roles, builtin/`__global__`, `uat:write`): **PASS**
- `INV-RBAC-03` (cross-project IDOR isolation): **PASS**
- `INV-SEC-01` (macro / OOXML pre-parse blocking): **PASS**
- `INV-SEC-02` (Zip-Slip / bombs / bounded reads): **PASS** *(Low backlog: `SEC-P123-08`)*
- `INV-SEC-03` (CWE-1236 formula neutralization & formula preservation): **PASS** *(Low backlog: `SEC-P123-08`)*
- `INV-SEC-04` (path jailing & storage key hiding): **PASS**
- `INV-SEC-05` (safe download headers): **PASS**
- `INV-SEC-06` (M9 DMS ACL pre-read enforcement): **PASS**
- `INV-SEC-07` (SQL parameterization, prompt fencing, image stripping): **PASS**
- `INV-SEC-08` (XSS/CSP, rate limiting): **PASS** *(Low backlog: `SEC-P123-07`)*

---

## Sign-Off Signature

- **Initial Audit Verdict**: `FAIL` (`2 HIGH`, `3 MEDIUM`, `4 LOW`, `1 INFO`)
- **Re-Audit Verdict**: **`PASS`** (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, `2 LOW` backlog, `1 INFO`)
- **Release Approved**: **`YES`** (All release blockers and `MEDIUM` findings verified closed; `docs/reports/test_report.json` confirms `218/218` tests passing)
- **Application Code Modified by Auditor**: **`NO`** (Read-only audit)
- **Re-Audit Scope Digest (SHA-256, 9 core files)**: `d626c68fd4e6c122b5d54cba9bfa2ce0cb048d5878181290f2014ff0614ac22c`
