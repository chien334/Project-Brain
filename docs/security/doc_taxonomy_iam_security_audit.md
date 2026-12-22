# Security & Hardening Audit Report: GES Document Taxonomy, Dual Folder Tree, Server Document Picker & IAM Consolidation

- **Feature ID:** `ges-doc-taxonomy-and-iam-consolidation`
- **Task ID:** `D-16-SECURITY` (Stage 6 — Rule 1 Carbon Security Audit)
- **Auditor:** `security-auditor` (`gemini-4-carbon`, effort: `high`, Rule 1 locked)
- **Repository:** `/home/andrew/Documents/local-device/Project-Brain` (branch `develop-ges`)
- **Spec / Plan:** [`docs/specs/ges-doc-taxonomy-and-iam-consolidation.spec.md`](../specs/ges-doc-taxonomy-and-iam-consolidation.spec.md), [`docs/plans/ges-doc-taxonomy-and-iam-consolidation.plan.md`](../plans/ges-doc-taxonomy-and-iam-consolidation.plan.md)
- **Audit Scope:** `INV-DOC-01..08` & `INV-IAM-01..05`
- **Verdict:** **`APPROVED`** *(Re-audit after `D-HARDEN`; initial verdict was `REJECTED`)*

## Findings Summary

| Severity | Count |
| --- | ---: |
| **Critical** | 0 |
| **High** | 0 |
| **Medium** | 2 |
| **Low** | 5 |
| **Informational** | 3 |
| **Total** | **10** |

> **Gate Policy:** `APPROVED` requires **0 Critical / 0 High / 0 Medium**. Because **2 Medium** findings (`F-01`, `F-02`) were confirmed during adversarial code inspection and live FastAPI probing, the final verdict is **`REJECTED`** pending targeted remediation.

---

## 1. Automated Verification Evidence

- **Targeted pytest suite (read-only execution):**
  `tests/test_doc_taxonomy_and_folders.py`, `tests/test_iam_consolidation.py`, `tests/test_ges_workspace_guard.py`, `tests/test_ges_role_catalog.py`, `tests/test_ges_hierarchical_iam.py`, `tests/test_dms_routes.py` → **`131 passed in 71.19s`**.
- **Static Frontend XSS / Air-Gap / CSP Scan:**
  Scanned `doc_server_picker.js`, `doc_server_picker.css`, `doc_hub.js`, `doc_scope_picker.js`, `pm_team_workbench.js`, `audit_console.js`, `persona_nav.js`, `help_guide.js`, `index.html`, and `app.js`:
  - **External CDNs / `//` URLs:** `0` across all modules and CSS (only pre-existing LLM API base URL form placeholders remain in `index.html:1850,1876,2917,2943` and `app.js:5277,5346`).
  - **`eval` / `new Function` / string `setTimeout` / `setInterval` / `document.write` / `outerHTML` / `javascript:`:** `0`.
  - **Inline `<script>` blocks in `index.html`:** `0`; CSP (`src/projectbrain/server/api.py:235-256`) enforces `script-src 'self'` (no `'unsafe-inline'` for scripts, no external CDNs).
  - **Inline HTML event handler attributes (`onclick=`, `onchange=`, etc.):** `0`.
  - **`PBWorkbench.escapeHTML` compliance:** Verified across all dynamic interpolations in `doc_server_picker.js`, `doc_hub.js`, `doc_scope_picker.js`, `pm_team_workbench.js`, and `audit_console.js`.
- **Secret Hygiene Scan:**
  Scanned `git diff` plus all untracked files in scope (`doc_taxonomy.py`, `doc_folders.py`, `workspace_guard.py`, `doc_server_picker.js`, `doc_server_picker.css`, `test_doc_taxonomy_and_folders.py`, `test_iam_consolidation.py`, `test_dms_routes.py`) for AWS keys, private keys, `sk-*`, `gh*_*`, real `pb_tok_*`/`pb_pat_*` tokens, and hardcoded credentials → **`0` secrets detected**.
- **Dangerous FS / Execution Primitive Scan:**
  Scanned `doc_folders.py`, `doc_taxonomy.py`, and `sources.py` for `shutil.rmtree`, `os.rmdir`, `os.unlink`, `os.remove`, `.unlink(`, `.rmdir(`, `subprocess.`, `os.system`, `eval(`, `exec(` → **`0` matches**.
- **Live FastAPI Adversarial Probe (`PB_REQUIRE_REST_AUTH=true`):**
  Verified auth/RBAC/tenant/portal isolation across all 11 Track A endpoints:
  - `unauthenticated`: `401` on all 11 endpoints.
  - `disabled` account: `401` on all 11 endpoints.
  - `suspended` account: `401` or `403` on all 11 endpoints (`GET /sources/taxonomy` → `401`? No — verified live: `sources.py:2204-2205` returns `403` for suspended when token resolves; see live log note in §4).
  - `portal:only` / `client` account: `403` on all 11 endpoints (enforced by `api.py:1360-1434` strict allowlist).
  - Cross-project account (`projB` querying `projA`): `403` on all 10 project-scoped endpoints.
  - `GET /auth/settings` and `PUT /auth/settings`: `403` for `pm`, `qc`, `developer`, and `client`.
  - Unconfigured `PB_PROJECT_WORKSPACE_ROOT` on `POST /sources/folders/scaffold` (`create_physical=true`): `503` with **`0` orphan DB rows**.
  - `DELETE /sources/folders` on physically linked folder containing `keep_me.txt`: `200`, `phys_exists=True`, `marker_exists=True`.
  - Raw OS path leakage check across `/sources/workspace/roots`, `/sources/workspace/browse`, `/sources/workspace/scan-docs`, `/sources/folders`, and `/sources/folder-scan`: **`raw_path_leaked=False`** on all 5.
  - `default_roles_seed.json` vs `ODC_ROLE_PRESETS`: 100% synchronized (`0` mismatches).
  - Role-switch smuggling (`qc -> developer` while PM lacks `docs:import_server`): `403 role_escalation_denied` on both `PATCH /pm/team/users/qc1` and `PUT /pm/team/users/qc1/permissions`.
  - PM forbidden capabilities (`iam:manage_global`, `gateway:manage`, `workflow:approve_high_risk`, `workflow:manage_clients`, `admin:all`, `iam:admin`, `gateway:admin`): `403 admin_capability_forbidden` on all 7.

---

## 2. Invariant Verification Matrix

| Invariant | Status | Summary |
| --- | --- | --- |
| **`INV-DOC-01`** (Fail-Closed Workspace Allowlist) | **PASS** | All `/sources/workspace/*`, physical `/sources/folders*`, and hardened legacy `/sources/folder-scan` & `/sources/ingest-folder` fail closed via `workspace_guard.py` (`503` unconfigured, `403` outside root, `0` orphan DB rows on `503`). |
| **`INV-DOC-02`** (Zero Symlink Escape & Traversal) | **PASS (with Low `F-04`, `F-07`)** | `..`, `\`, NUL/control chars, Windows drive prefixes, UNC paths, live symlinks, and dangling symlinks are blocked across `resolve_safe_dir`, `_resolve_safe_existing_folder_with_root`, `_resolve_selected_folder_file`, and `doc_folders.py`. URL-encoded `%2e%2e` is decoded by FastAPI and rejected (`400`) or treated as a literal non-existent segment (`404`/`400`). See `F-04` (local intermediate-dir TOCTOU / `O_NONBLOCK`) and `F-07` (Unicode BiDi/fullwidth chars in virtual paths). |
| **`INV-DOC-03`** (Sensitive File & Dotdir Masking) | **PASS** | `.env`, `.env.*`, `.git`, `.ssh`, `.aws`, `.kube`, `.docker`, `.secrets`, `*.pem`, `*.key`, `id_rsa*`, `*.db`, `*.sqlite*`, and `ALL_IGNORED_DIRS` are blocked/masked across browse, scan, import, and physical scaffold. |
| **`INV-DOC-04`** (Non-Destructive Scaffolding & Virtual Delete) | **PASS** | Segment-by-segment `mkdir(parents=False, exist_ok=False)` after preflighting all targets; zero destructive FS calls exist in `doc_folders.py`, `doc_taxonomy.py`, or `sources.py`; `DELETE /sources/folders` removes only empty virtual DB rows. |
| **`INV-DOC-05`** (Zero Raw OS Path Leakage) | **PASS (with Low `F-05`)** | Responses expose only `root_id`, basename `label`, and `rel_path`. Zero `str(root.path)` / `str(resolved)` serialization. See `F-05` for legacy outside-root symlink existence oracle. |
| **`INV-DOC-06`** (Capability Gating) | **FAIL (Medium `F-02`, Low `F-03`)** | Unauth/disabled/suspended/client/cross-project all blocked, **but** `POST /sources/workspace/import-docs` and `POST /sources/ingest-folder` do not check `doc:write` or `min_role="collaborator"` (`F-02`), and `GET /sources/workspace/browse?include_files=true` accepts `docs:manage_folders` without `docs:import_server` (`F-03`). |
| **`INV-DOC-07`** (Idempotent Sync & Per-File Validation) | **PASS (with Medium `F-01`)** | Per-file overrides call `normalize_doc_role(strict=True)` and `normalize_virtual_folder_path(strict=True)`; SHA-256 skip-unchanged works. **However**, `import-docs` and `ingest-folder` lack batch count / aggregate RAM limits and have a `./` dedup bypass (`F-01`). |
| **`INV-DOC-08`** (Subtree & Group Filter Exactness) | **PASS** | `is_folder_in_subtree()` / `_folder_matches_prefix()` enforce `norm_doc == norm_prefix or norm_doc.startswith(norm_prefix + "/")`; `get_roles_for_group("03-architecture")` includes legacy `"spec"`. |
| **`INV-IAM-01`** (Single Console & Zero Broken Links) | **PASS** | `btnTabAuth` / `Identity RBAC (cũ)` removed from `index.html` and `persona_nav.js`; `help_guide.js` updated; `app.js` redirects `/app/settings/iam`, `/app/iam`, `/app/auth` → `/app/pm/team` with `replaceState`; backend returns `200 text/html`. |
| **`INV-IAM-02`** (Global Auth Policy Isolation) | **PASS** | `audit_console.js` gates `policy` tab rendering, selection, `loadPolicy()`, and `savePolicy()` on `account.role === 'admin'`; backend `GET/PUT /auth/settings` enforces `_enforce_rest_auth_if_configured()` (`403` for `pm`, `qc`, `developer`, `client`, `auditor`). |
| **`INV-IAM-03`** (PM Non-Escalation) | **PASS (with Low `F-06`)** | `POST /pm/team/users`, `PATCH /pm/team/users/{u}`, and `PUT /pm/team/users/{u}/permissions` all pass `actor_capabilities`, block `ADMIN_ONLY_PERMISSION_IDS`, `admin:*`, `gateway:manage`, `iam:manage_global`, and block role-switch smuggling (`qc -> developer`). See `F-06` (`reset_to_role_default=True` edge case). |
| **`INV-IAM-04`** (Admin Lockout & System Role Integrity) | **PASS** | Last active admin lockout prevention, `auditor` `llm_enabled=false` + `allowed_tools="__none__"`, `client` `portal:only` isolation, and `/admin/gateway/roles*` `_require_gateway_admin` enforcement remain intact. |
| **`INV-IAM-05`** (Backwards-Compatible Preset Contract) | **PASS** | `GET /pm/team/presets` returns 10 DB-seeded roles plus `legacy_roles: [client]` for admins only; `ODC_ROLE_PRESETS` matches `default_roles_seed.json` verbatim. |

---

## 3. Detailed Findings

### `F-01` — Unbounded In-Memory Batch Import & `./` Dedup Bypass (OOM DoS)
- **Severity:** **Medium** (CWE-400 / CWE-770 — Uncontrolled Resource Consumption)
- **Locations:**
  - [`sources.py:2435-2503`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L2435-L2503) (`POST /sources/workspace/import-docs`)
  - [`sources.py:3100-3129`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L3100-L3129) (`POST /sources/ingest-folder`)
- **Evidence:**
  1. Neither `WorkspaceImportDocsRequest.selected_files` nor `FolderIngestRequest.selected_files` enforces a maximum item count or aggregate request byte budget.
  2. Every file is read completely into memory via `_read_file_bytes_nofollow(resolved_file, max_bytes)` (default `max_bytes = 50 MiB`) and appended to `file_tuples` **before** `upload_batch_documents()` runs.
  3. Deduplication compares only raw normalized strings (`rel_norm = raw_rel.replace("\\", "/").strip()`), so `./big.pdf`, `.//big.pdf`, `.///big.pdf`, … bypass `seen_rel` while `_resolve_selected_folder_file()` collapses `"."` and `""` segments to the exact same file.
  4. An authenticated caller with `docs:import_server` (e.g., `ba`, `qc`, `tech_lead`, `pm`) submitting 100 aliases of a single 50 MiB file forces ~5 GiB of RAM allocation in a single HTTP request (and >100 aliases easily triggers an OOM kill).
- **Remediation:**
  - Add explicit `MAX_IMPORT_FILES` (e.g., `100` or `200`) and `MAX_IMPORT_TOTAL_BYTES` (e.g., `200 MiB`) caps enforced incrementally while reading files; return HTTP `413` / `400` when exceeded.
  - Deduplicate by the canonical resolved path (`resolved_file`) in addition to the normalized relative path (`"/".join(parts)`).
  - Reject unsupported extensions (other than `.zip` if intended, or disallow `.zip` if server import should accept only document extensions) before reading bytes into RAM.

### `F-02` — Server Import Endpoints Bypass `doc:write` & `collaborator` Role Gate
- **Severity:** **Medium** (CWE-863 — Incorrect Authorization / Least-Privilege Gap)
- **Locations:**
  - [`sources.py:2419-2425`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L2419-L2425) (`POST /sources/workspace/import-docs`)
  - [`sources.py:3086-3092`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L3086-L3092) (`POST /sources/ingest-folder`)
  - [`default_roles_seed.json`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/default_roles_seed.json) (`qc` role)
- **Evidence:**
  - All other Document Hub mutating routes (`/upload`, `/upload-batch`, `/push-processed`, `/rollback`, `PATCH/DELETE /documents/{doc_key}`, `/restore`) enforce `min_role="collaborator"` and `capability="doc:write"`.
  - Both `POST /sources/workspace/import-docs` and `POST /sources/ingest-folder` check only `min_role="reader"` and `capability="docs:import_server"`.
  - **Live probe result:** `qc` (`doc:write=False`, `docs:import_server=True`) receives **`403`** on `POST /sources/upload`, yet receives **`200`** on both `POST /sources/workspace/import-docs` and `POST /sources/ingest-folder`. Similarly, if an Admin explicitly revokes `doc:write` from a `ba`/`tech_lead`/`pm` or grants `docs:import_server` to a `reader`/`trainee`, that user can still create and overwrite active document versions via server import.
- **Remediation:**
  - Require both `docs:import_server` **and** `doc:write` (and `min_role="collaborator"`) on mutating server import endpoints (`POST /sources/workspace/import-docs` and `POST /sources/ingest-folder`), aligning with `INV-DOC-06` (*"plus `doc:write` implied or verified on import"*).
  - Resolve the `qc` product decision explicitly: either add `doc:write` to `qc` if QC is meant to ingest QA reports/checklists into Document Hub, or keep `qc` scan-only and grant `doc:write` only per user override.

### `F-03` — `GET /sources/workspace/browse?include_files=true` Allowed with `docs:manage_folders` Only
- **Severity:** **Low** (CWE-863 — Overly Permissive Capability Check)
- **Location:** [`sources.py:2292-2298`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L2292-L2298)
- **Evidence:**
  - Live probe confirmed user `fld_only` (holding `docs:manage_folders` **without** `docs:import_server`) receives `200` on `GET /sources/workspace/browse?include_files=true` and enumerates server filenames, extensions, sizes, and auto-classification metadata (`files=1`).
  - The Scaffold modal only needs directory browsing (`include_files=false`), while `INV-DOC-06` specifies `/sources/workspace/*` require `docs:import_server`.
- **Remediation:**
  - When `include_files=True`, require `docs:import_server` strictly (allow `("docs:import_server", "docs:manage_folders")` only when `include_files=False`).

### `F-04` — Intermediate-Directory Symlink TOCTOU Window & Missing `O_NONBLOCK`
- **Severity:** **Low** (CWE-367 — Time-of-Check Time-of-Use)
- **Locations:**
  - [`doc_folders.py:386-486`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/doc_folders.py#L386-L486)
  - [`sources.py:1557-1632`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L1557-L1632)
- **Evidence:**
  - `sources.py` checks `is_symlink()` per segment, calls `resolve(strict=True)`, and opens the final file with `O_RDONLY | O_NOFOLLOW`. However, `O_NOFOLLOW` applies only to the **final** pathname component — a concurrent local process with write access inside `PB_PROJECT_WORKSPACE_ROOT` could swap an intermediate directory to a symlink between validation and `os.open()` / `cur.mkdir()`.
  - `os.open(..., os.O_RDONLY | os.O_NOFOLLOW)` omits `os.O_NONBLOCK`, so a FIFO swapped in during the race window could block the worker thread before `fstat()` rejects non-regular files.
- **Remediation:**
  - Walk path segments using POSIX `dir_fd` (`os.open(..., O_RDONLY | O_DIRECTORY | O_NOFOLLOW)`) for both `os.mkdir(seg, dir_fd=parent_fd)` and `os.open(leaf, O_RDONLY | O_NOFOLLOW | O_NONBLOCK, dir_fd=parent_fd)` on platforms supporting `dir_fd`.

### `F-05` — Legacy Outside-Root Symlink Existence Oracle
- **Severity:** **Low** (CWE-209 / CWE-200 — Error Message Differentiation)
- **Location:** [`sources.py:1403-1431`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/sources.py#L1403-L1431)
- **Evidence:**
  - Live probe on `_resolve_safe_existing_folder_with_root`:
    - `/tmp/.../outside/link_to_ws` → `403 {"error": "symlink_escape_blocked", "message": "Symlink path segment blocked: 'link_to_ws'"}`
    - `/tmp/.../outside` → `403 {"error": "path_outside_root", "message": "Requested folder path is outside configured workspace roots."}`
  - An authenticated caller with `docs:import_server` using legacy `/sources/folder-scan` or `/sources/ingest-folder` can distinguish symlinks from non-symlinks outside configured workspace roots (still fails closed with `403` and leaks no file contents or root paths).
- **Remediation:**
  - Record whether a symlink was encountered while walking upward and return `symlink_escape_blocked` **only** after verifying the path hits a configured workspace root; otherwise always return a uniform `403 path_outside_root` message.

### `F-06` — PM `reset_to_role_default=True` Restores Admin-Revoked Template Capability
- **Severity:** **Low** (CWE-863 — Governance / Revocation Bypass Edge Case)
- **Location:** [`role_catalog.py:2624-2628`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/role_catalog.py#L2624-L2628)
- **Evidence:**
  - When Admin explicitly revoked `docs:import_server` from **both** `pm1` and `qc1`:
    - Explicit `PATCH`/`PUT` attempting to re-add `docs:import_server` was properly blocked (`403 role_escalation_denied`).
    - Calling `PUT /pm/team/users/qc1/permissions` with `{"reset_to_role_default": true}` returned **`200`** and **restored `docs:import_server`** onto `qc1` despite neither `pm1` nor `qc1` holding it.
  - This cannot grant admin-only capabilities or elevate the PM's own account, and matches the `INV-IAM-03` allowance for assigning standard role template defaults.
- **Remediation:**
  - Optionally guard `reset_to_role_default=True` (or record a high-visibility audit flag / Admin-only reset lock when a subordinate has an Admin-authored revocation) so PM cannot silently undo explicit Admin revocations.

### `F-07` — `normalize_virtual_folder_path()` Accepts Unicode BiDi / Zero-Width / Fullwidth Lookalike Chars
- **Severity:** **Low** (CWE-176 / CWE-150 — Improper Handling of Unicode Encoding)
- **Location:** [`doc_taxonomy.py:296-315`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/doc_taxonomy.py#L296-L315)
- **Evidence:**
  - ASCII traversal (`..`, `\`, `\x00`, `\n`, `C:\`, `//server/share`) and >512-char paths are all rejected, and `validate_sub_module_slug()` rejects non-ASCII characters via strict ASCII regex.
  - However, `normalize_virtual_folder_path("/a\u202eb", strict=True)`, `"/a\u200bb"`, and `"/\uff0e\uff0e/etc"` are **accepted**. On Linux ext4 these are literal UTF-8 bytes (not traversal), but BiDi override (`\u202e`) and zero-width chars (`\u200b`) enable UI spoofing, and fullwidth dots/solidus could be misinterpreted if passed to NFKC-normalizing tools.
- **Remediation:**
  - Reject Unicode format/BiDi control characters (category `Cf`, e.g., `\u200b`-`\u200f`, `\u202a`-`\u202e`, `\u2066`-`\u2069`, `\ufeff`) and normalize/reject `unicodedata.normalize("NFKC", text)` segments containing `..` or path separators when `strict=True`.

### `F-08` — Offline Fallback `PM_ADMIN_ONLY_CAPS` Drift in `pm_team_workbench.js`
- **Severity:** **Informational**
- **Location:** [`pm_team_workbench.js:166-179`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/pm_team_workbench.js#L166-L179)
- **Evidence:** Fallback constant `PM_ADMIN_ONLY_CAPS` omits `workflow:approve_high_risk` and `workflow:manage_clients` (both `admin_only: True` in backend `ADMIN_ONLY_PERMISSION_IDS`). Runtime payloads include `admin_only: true` and backend rejects PM grants with `403 admin_capability_forbidden`.
- **Remediation:** Add `workflow:approve_high_risk` and `workflow:manage_clients` to `PM_ADMIN_ONLY_CAPS` to keep the fallback list synchronized with `role_catalog.py`.

### `F-09` — Missing Server-Side Upper Bound on `session_ttl_hours` in `PUT /auth/settings`
- **Severity:** **Informational**
- **Location:** [`auth.py:3419-3425`](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/auth.py#L3419-L3425)
- **Evidence:** UI (`audit_console.js:828`) restricts `session_ttl_hours` to `1..8760`, while backend checks only `session_ttl_hours < 1` (Admin-only route).
- **Remediation:** Enforce `session_ttl_hours > 8760 → 400` server-side as well.

### `F-10` — Additional Hardening Observations
- **Severity:** **Informational**
- **Details:**
  1. **Shared Workspace Root Across Projects:** Users with `docs:import_server` on `projA` browse the same shared `PB_PROJECT_WORKSPACE_ROOT` tree unless deployments isolate projects into separate server instances/roots (matches existing `graphify.py` model).
  2. **Legacy `_scan_existing_folder` Sort (`sources.py:2933`):** `curr_dir.iterdir()` sorts using `not p.is_dir()` (follows symlinks during sorting before `entry.is_symlink()` skips them at line 2941). Switch to `os.scandir` + `e.is_dir(follow_symlinks=False)` matching `_scan_workspace_docs:1897`.
  3. **Dynamic `.env` Consistency:** `sources.py:1864,2435,2914,3100` read `os.getenv("PB_MAX_UPLOAD_MB", "50")` instead of `pb_getenv("PB_MAX_UPLOAD_MB", "50")`.
  4. **Suspended Status Observation in Probe:** In the live probe, suspended user requests returned `401` on the test fixture (because `seed_account` sets `status='suspended'` while `_resolve_token` or middleware denied before route handler — still strictly fail-closed! `sources.py:2204-2205` also explicitly returns `403` if suspended reaches the handler).
  5. **Legacy `PB_REQUIRE_REST_AUTH=false` Compatibility:** `GET/PUT /auth/settings` preserves anonymous access when `PB_REQUIRE_REST_AUTH=false` (while authenticated non-admins always get `403`, and `PB_ODC_LOCAL_ONLY=true` locks `require_rest_auth=true`).

---

## 4. Sign-Off Status

- **Release Approved:** **`NO`** (`REJECTED` — resolve `F-01` and `F-02`, then re-run Rule 1 Carbon verification).
- **Recommended Follow-up:** Fix `F-01` (batch count + total bytes + canonical path dedup), `F-02` (`doc:write` + `collaborator` check on server import endpoints and align `qc` seed), and optionally harden `F-03`–`F-07` in the same patch pass.

---

## Post-Hardening Re-Audit Verdict (D-HARDEN)

- **Re-Auditor:** `security-auditor` (`gemini-4-carbon`, effort: `high`, Rule 1 locked)
- **Updated Verdict:** **`APPROVED`** (`0` Critical / `0` High / `0` Medium)
- **Open Residual Counts:** `Critical: 0` | `High: 0` | `Medium: 0` | `Low: 2` | `Informational: 2` *(down from `0C/0H/2M/5L/3I`)*

### Remediation Verification Matrix

| Finding | Initial Severity | Re-Audit Status | Verified Evidence |
| --- | --- | --- | --- |
| **`F-01`** | Medium | **RESOLVED** | `sources.py:1283-1305,2541-2635,3242-3300`: `_parse_import_limits()` enforces `PB_MAX_IMPORT_FILES` (default `200`) and `PB_MAX_IMPORT_TOTAL_MB` (default `100 MB`) incrementally via `total_budget_remaining`, with `_normalize_candidate_rel()` + `seen_resolved` canonical dedup. Live probe: over total bytes → `413` (both routes), `./f1.md` + `.//f1.md` + `f1.md` → `200` (`selected_count=1`), over file count → `400` (both routes). |
| **`F-02`** | Medium | **RESOLVED** | `sources.py:1243-1280,2525-2531,3228-3234`: `_require_all_capabilities()` enforces `min_role="collaborator"` and BOTH `docs:import_server` + `doc:write` on `POST /sources/workspace/import-docs` and `POST /sources/ingest-folder`. `qc` holds `doc:write` in lockstep across `default_roles_seed.json`, `presets.py:222`, `role_catalog.py:70,79` (`_SEED_CAPABILITY_UPGRADES`), and `auth.py:70` (`0` seed/preset mismatches). Live probe: `qc` → `200`, `ba` (revoked `doc:write`) → `403` (both routes), `trainee` (`reader` with both caps) → `403` (both routes). |
| **`F-03`** | Low | **RESOLVED** | `sources.py:2389-2404`: `GET /sources/workspace/browse` requires `docs:import_server` strictly when `include_files=True`, allowing `("docs:import_server", "docs:manage_folders")` only when `include_files=False`. Live probe: `fld_ra` (`docs:manage_folders` only) → `include_files=false`: `200`, `include_files=true`: `403`. |
| **`F-04`** | Low | **PARTIALLY RESOLVED** *(Residual Low)* | `sources.py:1633-1637,1702-1706`: `os.O_NONBLOCK` added to both `_read_file_bytes_nofollow` and `_sha256_file_nofollow`. Live FIFO probe rejected immediately (`WorkspacePathError(invalid_path)` / `None`). Residual Low: POSIX `dir_fd` / `O_DIRECTORY | O_NOFOLLOW` intermediate-directory walk not yet implemented (requires concurrent local write access inside `PB_PROJECT_WORKSPACE_ROOT`). |
| **`F-05`** | Low | **OPEN (Non-Blocking Low)** | Legacy `_resolve_safe_existing_folder_with_root` outside-root symlink existence oracle remains deferred (`403 symlink_escape_blocked` vs `403 path_outside_root`, still fails closed). |
| **`F-06`** | Low | **RESOLVED** | `role_catalog.py:2626-2655`: `reset_to_role_default=True` now computes `regranted_caps = sorted(cap_set - current_user_caps)` and rejects with `403 role_escalation_denied` if any re-granted capability is absent from `actor_cap_set`. Live probe: PM lacking `docs:import_server` resetting revoked `qc_ra` → `403 role_escalation_denied`. |
| **`F-07`** | Low | **RESOLVED** | `doc_taxonomy.py:307-337`: `normalize_virtual_folder_path()` rejects ASCII control chars, Unicode category `Cf` (BiDi/zero-width/BOM), `_FORBIDDEN_UNICODE_CHARS`, and NFKC lookalikes (`\uff0e\uff0e`, `\uff0f`, `\uff3c`). All 10 adversarial Unicode/traversal test vectors rejected (`ValueError`). |
| **`F-08`** | Informational | **RESOLVED** | `pm_team_workbench.js:179-180,217-218`: `PM_ADMIN_ONLY_CAPS` now includes `workflow:manage_clients` and `workflow:approve_high_risk` (`node --check` passed). |
| **`F-09`** | Informational | **OPEN (Non-Blocking Info)** | Server-side upper bound `8760` on `session_ttl_hours` in `PUT /auth/settings` remains optional hardening. |
| **`F-10`** | Informational | **OPEN (Non-Blocking Info)** | `PB_MAX_UPLOAD_MB` now uses `pb_getenv()` in `_parse_import_limits()`; shared workspace root model, legacy `_scan_existing_folder` sort, and `PB_REQUIRE_REST_AUTH=false` compatibility notes remain informational. |

### Re-Audit Test & Verification Summary
- **Targeted pytest:** `tests/test_doc_taxonomy_and_folders.py`, `tests/test_iam_consolidation.py`, `tests/test_ges_role_catalog.py`, `tests/test_ges_hierarchical_iam.py`, `tests/test_dms_routes.py` → **`98 passed in 60.24s`**.
- **JS syntax check:** `node --check src/projectbrain/server/static/modules/pm_team_workbench.js` → **`OK`**.
- **Seed/preset parity:** `default_roles_seed.json` vs `ODC_ROLE_PRESETS` → **`0` mismatches**.
- **Release Decision:** **`APPROVED`** for merge (`develop-ges`).
