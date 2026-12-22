# Phase 1 Security Audit Report — Live Graph Builder & Server Source Picker

- **Audit Task**: `P1-14` (`security-auditor`, Rule 1 Locked — AGY Carbon)
- **Phase / Feature**: Phase 1 — `ges-live-graph-and-workflows` (Trụ cột A: UI Server Source Picker + Live Build SSE + Progressive Graph Viewer)
- **Target Repository**: `/home/andrew/Documents/local-device/Project-Brain`
- **Audit Date**: `2026-12-21`
- **Scope Mode**: Static source audit + targeted read-only dynamic verification (`.venv/bin/python`) + DLP secret scan + Git/Nginx/CSP verification
- **Source of Truth**: `docs/specs/ges-live-graph-and-workflows.spec.md` (`INV-WF-01`..`INV-WF-12`), `docs/reports/phase1_test_report.json` (59/59 Phase 1 tests & 286/286 regression tests passing)

---

## Executive Security Verdict

> **Verdict: `APPROVED`** *(Approved for Phase 1 Pilot Gate 4 — **0 CRITICAL**, **0 HIGH**, **2 MEDIUM**, **8 LOW**, **8 INFO**)*

All **9 Phase 1-applicable security invariants** pass core enforcement with zero critical or high-severity vulnerabilities, zero committed secrets, strict RBAC fail-closed authorization (even when `PB_REQUIRE_REST_AUTH=false`), verified dual-dialect SQL safety, verified header-only SSE auth (`fetch()` + Bearer header, no `EventSource`, no query tokens), and vendored `vis-network.min.js` v10.3.1 with `unpkg.com` removed.

**Tracked Follow-Up Conditions** (recommended before broad production cutover / Phase 3 exit):
1. **`P1-SEC-01` (MEDIUM)** — Reject `_HIDDEN_SENSITIVE_DIRS` and `IGNORED_DIRS` (e.g., `.kube`, `.docker`, `.secrets`, `.git`, `.projectbrain`) directly inside `workspace_guard.resolve_safe_dir()` so explicit `rel_path` requests cannot walk into them.
2. **`P1-SEC-02` (MEDIUM — Phase 3 per Spec `INV-WF-12`)** — Remove remaining external CDN references (`fonts.googleapis.com`, `fonts.gstatic.com`, `cdnjs.cloudflare.com`) from `index.html` and `_DEFAULT_CSP_HEADER`, and eliminate `script-src 'unsafe-inline'` by externalizing the theme bootstrap script.

---

## Audited Files

| Component | File Path |
|---|---|
| Workspace Boundary & Git Inspector | `src/projectbrain/graphify_engine/workspace_guard.py` |
| Async Build Runner & SSE Broker | `src/projectbrain/graphify_engine/build_runner.py` |
| AST / Doc Extractor & Scoping | `src/projectbrain/graphify_engine/extractor.py` |
| Graphify REST & SSE Routes | `src/projectbrain/server/routes/graphify.py` |
| App Middleware, CSP & Startup Recovery | `src/projectbrain/server/api.py` |
| Auth & Capability Enforcement | `src/projectbrain/server/routes/auth.py` |
| Role Catalog, Seed & Presets | `src/projectbrain/gateway/role_catalog.py`, `src/projectbrain/gateway/default_roles_seed.json`, `src/projectbrain/gateway/presets.py` |
| DLP Secret Redaction Engine | `src/projectbrain/gateway/dlp.py` |
| Dual-Dialect DB & Transactions | `src/projectbrain/migrations/018_graph_build_jobs.sql`, `src/projectbrain/core/db.py`, `src/projectbrain/gateway/db_tx.py`, `src/projectbrain/core/config.py` |
| Frontend Source Picker & Live Viewer | `src/projectbrain/server/static/modules/graph_builder.js`, `src/projectbrain/server/static/index.html`, `src/projectbrain/server/static/app.js`, `src/projectbrain/server/static/vendor/vis-network.min.js` |
| Reverse Proxy & Env Template | `deploy/ges/nginx-ges.conf`, `deploy/ges/.env.ges.example` |

---

## Invariant-by-Invariant Verification Matrix

> **Note on ID Mapping**: The table below covers all 9 audit invariants requested for Phase 1 (`INV-WF-01`..`INV-WF-06`, `INV-WF-10`..`INV-WF-12` as referenced in the Gate 4 checklist) alongside their exact cross-reference in `docs/specs/ges-live-graph-and-workflows.spec.md`.

| Invariant (Checklist / Spec) | Status | Verified Controls & Evidence | Findings |
|---|---|---|---|
| **`INV-WF-01` — Fail-Closed Workspace Root** *(Spec `INV-WF-01`)* | **PASS** | Empty/unconfigured `PB_PROJECT_WORKSPACE_ROOT` yields `[]` from `get_allowed_workspace_roots()` (`workspace_guard.py:280-320`) → `WorkspaceRootUnconfiguredError` → HTTP `503 workspace_root_unconfigured` on `/workspace-roots`, `/workspace-browse`, `/workspace-preview`, and single `POST /build-jobs`. No fallback to `Path.cwd()` or `$HOME`. System roots `/`, `/etc`, `/private/etc`, `/proc`, `/sys`, `/var/run`, `/private/var/run`, `/root`, `/dev`, `/boot`, `/home`, and `Path.home().resolve()` rejected (`workspace_guard.py:76-86, 201-240`, empirically verified `0` roots allowed for `/`, `/etc`, `/home`, `$HOME`, `""`). Zero raw OS host absolute paths returned in `/workspace-roots` (`label=primary_resolved.name`), `/workspace-browse` (relative `rel_path`/`breadcrumbs`), `/workspace-preview`, SSE events, or `_format_job_row()`. | `P1-SEC-03` (LOW), `P1-SEC-05` (LOW) |
| **`INV-WF-02` — Path Traversal & Control-Char Defense** *(Spec `INV-WF-02`)* | **PASS** | `resolve_safe_dir()` (`workspace_guard.py:328-446`) rejects ASCII control chars (`ord < 32` or `127`, incl. `\x00`, `\r`, `\n`, `\t`) **before** `.strip()`, rejects leading `/` and `\`, rejects Windows drive prefixes via `^[A-Za-z]:` (blocking both `C:\Windows` and `C:foo`), normalizes `\` → `/`, and rejects `..` segments (`400 invalid_path`). FastAPI single-decodes `%2e%2e` → `..` (blocked `400`); double-encoded `%252e%252e` stays literal (cannot traverse, returns `400 not_directory`). Sibling prefix collisions (`/root_sibling` vs `/root`) prevented via `Path.is_relative_to(root.path)` (`workspace_guard.py:434`), not `str.startswith()`. Empirically verified. | `P1-SEC-06` (LOW) |
| **`INV-WF-03` — Symlink Escape Defense** *(Spec `INV-WF-03`)* | **PASS** | Segment-by-segment `cur.is_symlink()` checks in `resolve_safe_dir()` (`workspace_guard.py:404-420`) return `403 symlink_escape_blocked` (empirically verified on `sym_out`). `os.scandir` uses `entry.is_symlink()` and `follow_symlinks=False` (`workspace_guard.py:574, 587, 684, 686`). `os.walk(..., followlinks=False)` checks `dpath.is_symlink()`, `fpath.lstat()`, `S_ISLNK`, `S_ISREG`, and `is_relative_to(root.path)` (`workspace_guard.py:775-854`). `.git` worktree `gitdir:` parsing rejects symlinks and escapes (`workspace_guard.py:517-529`). `extractor.py:249-377` enforces `_has_symlink_ancestor_within_root()`, `_resolve_safe_workspace_path()`, and `followlinks=False` on `scoped_paths` and full walks. `build_runner.py:1817-1823` re-checks `doc_path.is_symlink()` and `resolved_doc.is_relative_to(ws_root.path)` before reading bytes. | `P1-SEC-05` (LOW), `P1-SEC-06` (LOW) |
| **`INV-WF-04` — Sensitive File & Credential Masking** *(Spec `INV-WF-04`)* | **PASS** *(w/ MEDIUM note)* | Hardcoded non-overridable denylist (`extractor.py:213-236` + `workspace_guard.py:105-116`) blocks `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.crt.key`, `*.jks`, `*.keystore`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `.npmrc`, `.pypirc`, `.netrc`, `credentials.json`, `secrets.yaml`, `secrets.yml`, `secrets.json`, `secrets.*`, `*.tfvars`, `tfstate`, `*.tfstate`, `*.sqlite`, `*.sqlite3`, `*.db*` (case-insensitive). Child directories in `ALL_IGNORED_DIRS` (incl. `.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`, `.npm`, `.pki`, `.secrets`, `.vault`, `.git`) are skipped during browse & walk. **Zero** `subprocess`, `os.system`, `os.popen`, or `git` CLI calls in `workspace_guard.py` (`.git/HEAD` read directly in binary mode, capped at 512B/1024B). However, explicit direct `rel_path` targeting `.kube`/`.docker`/`.secrets`/`.git` bypasses `_FORBIDDEN_CREDENTIAL_DIRS` in `resolve_safe_dir()`. | `P1-SEC-01` (MEDIUM) |
| **`INV-WF-05` — Strict RBAC & Sub-Project Isolation** *(Spec `INV-WF-05` & `INV-WF-06`)* | **PASS** | Only `admin`, `pm`, `tech_lead` carry `graph:build` in `default_roles_seed.json`, `presets.py:68,115,144`, and `role_catalog.py:59,1643-1678`. `developer`, `dev_fe`, `dev_be`, `ba`, `qc`, `trainee`, `auditor` do NOT have `graph:build` and receive `403` on all build/browse/preview/cancel routes (`graphify.py:1608-1667, 2022-2028`). `client` (`portal:only`) gets `403` on **all 8** routes via both `api.py:1296-1370` middleware and route-level `_is_client_portal_account()` checks. Unauthenticated calls return **`401`** even when `PB_REQUIRE_REST_AUTH=false` (`require_auth=True` in `_require_graph_builder`/`_require_graph_viewer`, and `_authenticate_header_or_cookie` on job-ID routes). Cross-project access returns **`403`** via `is_project_allowed()` (`auth.py:329-354`). | `P1-SEC-04` (LOW), `P1-SEC-07` (LOW), `P1-SEC-09` (LOW) |
| **`INV-WF-06` — Concurrency, Lock & Read-Only Guard** *(Spec §3.1.4 / §3.1.5)* | **PASS** | Duplicate build lock on `(project_id, source_id, branch)` enforced by per-key `asyncio.Lock` (`build_runner.py:817-828, 1019`) + `atomic_txn()` (`db_tx.py:40-75`: SQLite `BEGIN IMMEDIATE` + `_SQLITE_WRITE_LOCK`, PostgreSQL `BEGIN` + `_PG_TXN_LOCK` + `pg_advisory_xact_lock(hashtext(lock_key))` at `build_runner.py:531-537, 558-576`), returning `409 build_lock_conflict`. Global concurrency capped via `asyncio.Semaphore(PB_MAX_CONCURRENT_GRAPH_BUILDS)` (clamped `1..8`). Startup orphan recovery (`recover_stale_build_jobs()`) wired in `api.py:1078-1085`. `_check_read_only()` enforced on `POST /graphify/build-jobs` (`graphify.py:1839`) and `POST /graphify/build-jobs/{job_id}/cancel` (`graphify.py:2038`). `/graphify/workspace-preview` confirmed **excluded** from `_READ_ONLY_POST_ROUTES` (`api.py:118-131`). | `P1-SEC-05` (LOW) |
| **`INV-WF-10` — DLP & Secret Hygiene** *(Spec `INV-WF-04` & `INV-WF-11`)* | **PASS** | `gateway.dlp.mask_text()` is invoked in `_mask_str()` (`build_runner.py:246`), `_sanitize_rel_file()` (`291`), `build_preview_snapshot()` `label` (`420`), `_format_job_row()` `error_detail` (`506`), `_emit_log()` (`898`), `submit_batch()` rejections (`1135, 1145`), `cancel_job()` `reason` (`1178`), DB replay `subscribe()` (`1317`), and `_finalize_terminal()` (`1478`). `git ls-files` confirms zero tracked `.env`/key/cert/credential files. Full DLP scan across 16 Phase 1 & deploy files detected **0 real secrets** (2 pre-existing variable-name false positives in `api.py:515,979`). `deploy/ges/.env.ges.example` uses only `<CHANGE_ME_...>` placeholders and leaves `PB_PROJECT_WORKSPACE_ROOT=` blank. | `P1-SEC-05` (LOW) |
| **`INV-WF-11` — Air-Gap Zero-CDN & CSP** *(Spec `INV-WF-12`)* | **PASS** *(Phase 1 scope)* | `unpkg.com` fully removed from `index.html` (replaced with `/static/vendor/vis-network.min.js?v=10.3.1`, 631 KB verified on disk) and `_DEFAULT_CSP_HEADER` (`api.py:227`). `graph_builder.js` has zero external URLs, zero `eval()`/`new Function()`/`EventSource`, and all 5 template `innerHTML` assignments escape dynamic values via `esc()` (`& < > ' "`) or numeric/whitelisted formatters. `vis-network.min.js` v10.3.1 renders string tooltips via `this.frame.innerText = g` (XSS-safe). Full zero-CDN removal of Google Fonts / Font Awesome and `script-src 'unsafe-inline'` is deferred to Phase 3 per Spec `INV-WF-12`. | `P1-SEC-02` (MEDIUM — Phase 3) |
| **`INV-WF-12` — SSE Auth & Nginx Spoofable Header Stripping** *(Spec §3.1.5 & INV-11)* | **PASS** | `api.py:1236-1250` rejects `GET /graphify/build-jobs/*/stream` (incl. trailing slash via `normalized_path`) with `?token=`, `?access_token=`, or `?api_key=` → `400 query_token_forbidden` **before** auth extraction; `graphify.py:1974` repeats `_reject_query_token_params()` at route level. `graph_builder.js:2149-2170` uses `fetch()` + `ReadableStream` with `Authorization: Bearer ...` and `Last-Event-ID` headers (zero `EventSource`, zero `?token=`). `deploy/ges/nginx-ges.conf:16-18, 55, 189-222` configures `location /graphify/` with `access_log ... ges_no_query` (`$uri` only, never `$request_uri`), `proxy_buffering off`, `proxy_cache off`, `proxy_request_buffering off`, `proxy_read_timeout 3600s`, and repeats all 9 spoofable identity header strips (`X-User-Id`, `X-User-Email`, `X-Team-Id`, `X-Auth-User`, `X-LiteLLM-User-Id`, `X-LiteLLM-Team-Id`, `X-Forwarded-User`, `X-PB-User`, `X-PB-Role`). `pb_session` cookie sets `httponly=True`, `samesite="lax"`, `secure=(scheme == "https")`, `path="/"`. | `P1-SEC-08` (LOW), `P1-SEC-10` (LOW) |

**Deferred Phase 2–4 Spec Invariants (Out of Scope / N/A for Phase 1)**:
- Spec `INV-WF-07` (Single-Use HMAC-SHA256 Scoped Task Leases) — N/A (Phase 2)
- Spec `INV-WF-08` (URL Prefix Allowlist & Anti-SSRF on Client) — N/A (Phase 2–4)
- Spec `INV-WF-09` (Kill Switch `< 2s` Revocation) — N/A (Phase 2–4)
- Spec `INV-WF-10` (Safe Non-`eval` Expression Resolver) — N/A (Phase 2)

---

## OWASP Top 10 (2021) Checklist

| Category | Status | Assessment |
|---|---|---|
| **A01:2021 — Broken Access Control** | **PASS** | All 8 Phase 1 routes enforce `require_auth=True`, explicit `graph:build` / viewer checks, `portal:only` client denial, and `is_project_allowed()` scoping; traversal (`..`, `%2e%2e`, drive letters, sibling prefixes) and symlink escapes blocked. Minor defense-in-depth item: `P1-SEC-01` (direct dotdir `rel_path`). |
| **A02:2021 — Cryptographic Failures** | **PASS** *(note)* | Zero hardcoded secrets in repo or `.env.ges.example`; `pb_session` uses `HttpOnly`, `SameSite=Lax`, `Secure` on HTTPS; tokens masked via DLP. Pilot Nginx defaults to HTTP (`P1-SEC-10` — enable TLS before production). |
| **A03:2021 — Injection (SQL / Command / XSS)** | **PASS** | SQL uses `?` placeholders, `atomic_txn()`, and whitelisted column dict in `_update_job_fields()` (`build_runner.py:657-686`). `workspace_guard.py` has zero shell/subprocess calls; `extractor.py` `git` invocations use argv lists (`shell=False`). `graph_builder.js` escapes all dynamic HTML via `esc()`, and `vis-network` v10.3.1 uses `innerText` for string tooltips. |
| **A04:2021 — Insecure Design** | **PASS** | Fail-closed workspace roots, per-key + advisory duplicate locks, bounded SSE ring buffer (500), bounded log tail (200), bounded preview snapshots (≤ 350 nodes / ≤ 500 edges), batch cap (20), file size cap (5 MiB code / 2 MiB doc), cooperative cancellation before `GraphDelta` commit. |
| **A05:2021 — Security Misconfiguration** | **PASS** *(note)* | Security headers set (`nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, CSP without `unpkg.com`); `server_tokens off`; upstream headers hidden; spoofable identity headers stripped in every Nginx location block. Remaining CDN/CSP items tracked in `P1-SEC-02`. |
| **A06:2021 — Vulnerable and Outdated Components** | **PASS** | `vis-network.min.js` v10.3.1 vendored locally (removed live CDN supply-chain risk from `unpkg.com`). Recommend pinning/vendoring Font Awesome & fonts in Phase 3 (`P1-SEC-02`). |
| **A07:2021 — Identification and Authentication Failures** | **PASS** | Fail-closed `401` on all 8 routes regardless of `PB_REQUIRE_REST_AUTH`; query tokens rejected with `400` on SSE stream route; Bearer header + `Last-Event-ID` used by UI. Minor hardening for non-stream routes in `P1-SEC-08`. |
| **A08:2021 — Software and Data Integrity Failures** | **PASS** | `graph_build_jobs` persisted cleanly in Master DB (`_MASTER_ONLY_TABLES`, `core/db.py:62`); `018_graph_build_jobs.sql` verified idempotent on PostgreSQL 16; startup orphan recovery marks interrupted jobs `failed`. |
| **A09:2021 — Security Logging and Monitoring Failures** | **PASS** | Nginx `ges_no_query` omits query strings from access logs; `_record_capability_denial()` logs RBAC/tenant denials; logs/errors masked via `gateway.dlp.mask_text()`. Minor gap: `cancel_build_job` pre-check (`P1-SEC-04`). |
| **A10:2021 — Server-Side Request Forgery (SSRF)** | **PASS** | Phase 1 introduces no outbound HTTP requests or user-supplied URLs. Client runner anti-SSRF (`INV-WF-08`) applies in Phase 2–4. |

---

## Findings Register

### CRITICAL (0) / HIGH (0)
None identified.

### MEDIUM (2)

#### `P1-SEC-01` — Explicit `rel_path` Bypasses `_HIDDEN_SENSITIVE_DIRS` and `IGNORED_DIRS`
- **Severity**: `MEDIUM`
- **Invariant**: `INV-WF-04` (Sensitive File & Directory Exclusion)
- **Location**: `src/projectbrain/graphify_engine/workspace_guard.py:88-103, 393-397, 761-776`
- **Evidence (Empirically Verified)**:
  - `resolve_safe_dir()` rejects only `_FORBIDDEN_CREDENTIAL_DIRS` (`{".ssh", ".aws", ".gnupg"}`) at line 393, rather than `_HIDDEN_SENSITIVE_DIRS` (`{".ssh", ".aws", ".gnupg", ".kube", ".docker", ".npm", ".pki", ".secrets", ".vault"}`) or ignored internal directories (`".git"`, `".projectbrain"`, `".agents"`, `".gemini"`).
  - Normal directory browsing and recursive child pruning DO skip `ALL_IGNORED_DIRS`, **however** calling `resolve_safe_dir("primary", rel)` / `preview_directory("primary", rel)` directly returned:
    - `.ssh`, `.aws`, `.gnupg` → `BLOCKED (invalid_path)`
    - `.kube`, `.docker`, `.secrets`, `.git` → **`ALLOWED (doc_files=1, samples=['config.txt'])`**
- **Impact**: An authenticated builder (`admin`/`pm`/`tech_lead`) explicitly supplying a path such as `repo/.secrets` or `repo/.git` can browse/preview/ingest code or document-extension files (`.md`, `.txt`, `.xml`, `.pdf`, `.docx`, `.csv`, etc.) inside those directories unless blocked by `is_sensitive_filename()`. Extensionless files (e.g., `.kube/config`, `.git/config`) and sensitive patterns (`.env*`, `*.key`, `*.pem`, `credentials.json`, `secrets.*`, `*.db*`) remain blocked.
- **Remediation**: Enforce `seg.lower() in _HIDDEN_SENSITIVE_DIRS or seg in {".git", ".projectbrain", ".agents", ".gemini"}` inside `resolve_safe_dir()` (and verify `dir_path.name` is not ignored before starting `os.walk` in `_scan_safe_directory()`), returning `400 invalid_path`.

#### `P1-SEC-02` — Residual External CDN Links & `script-src 'unsafe-inline'` *(Phase 3 per Spec `INV-WF-12`)*
- **Severity**: `MEDIUM` *(Non-blocking for Phase 1; must close in Phase 3)*
- **Invariant**: `INV-WF-12` (100% Air-Gap Offline UI & Strict CSP)
- **Location**: `src/projectbrain/server/static/index.html:7-9, 12-14, 17`, `src/projectbrain/server/api.py:225-233`
- **Evidence**:
  - `unpkg.com` is confirmed **removed** from both `index.html` and `_DEFAULT_CSP_HEADER`, and `/static/vendor/vis-network.min.js?v=10.3.1` is vendored locally.
  - However, `index.html` still loads `https://fonts.googleapis.com`, `https://fonts.gstatic.com`, and `https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css`, and `_DEFAULT_CSP_HEADER` still contains `'unsafe-inline'` in `script-src` plus those three external origins in `style-src`/`font-src`.
- **Impact**: In a strictly air-gapped ODC LAN, browser font/icon requests hang or fail (degraded icons/fonts); `'unsafe-inline'` weakens XSS blast-radius containment.
- **Remediation**: In Phase 3, vendor Font Awesome + local fonts/SVGs under `src/projectbrain/server/static/vendor/`, move the inline theme `<script>` at `index.html:7-9` into an external static JS file, and tighten `_DEFAULT_CSP_HEADER` (especially in `dedicated_project` mode) to `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data: blob:; connect-src 'self' ws: wss:; object-src 'none'; frame-ancestors 'none'`.

### LOW (8)

| ID | Location | Finding | Remediation |
|---|---|---|---|
| **`P1-SEC-03`** | `src/projectbrain/server/routes/graphify.py:1874-1881`, `build_runner.py:1138-1147` | **Batch mode returns `202` instead of `503` when root unconfigured**: Single-job `POST /graphify/build-jobs` correctly returns `503 workspace_root_unconfigured`, but batch mode (`req.items`) catches `WorkspaceRootUnconfiguredError` per item and returns HTTP `202` with all items in `rejected`. | Pre-check `get_allowed_workspace_roots()` (or re-raise `WorkspaceRootUnconfiguredError`) before batch submission so unconfigured servers always fail closed with `503`. |
| **`P1-SEC-04`** | `src/projectbrain/server/routes/graphify.py:1533, 1551, 1564-1565, 1803, 1932, 2024` | **Input validation & denial-audit gaps**: `project_id` is not validated against the spec regex `^[a-z0-9][a-z0-9._-]{0,63}$` on Phase 1 routes; `branch` and `CancelBuildJobRequest.reason` lack Pydantic `max_length` constraints (runner truncates `reason` to 500 chars); `cancel_build_job` pre-check (line 2024) returns `403` without calling `_record_capability_denial()`. | Validate `project_id` and `branch` via strict regex/length bounds in Pydantic models and log `_record_capability_denial()` at line 2024. |
| **`P1-SEC-05`** | `src/projectbrain/graphify_engine/build_runner.py:245-248, 420-448, 1043, 1607, 1817-1833, 1857, 1954, 2156` | **Build runner defense-in-depth hardening**: (a) `_mask_str()` fails open (`except Exception: masked = raw`); (b) `state.redact_paths` covers only `[target_dir, ws_root.path]`, so unexpected exceptions referencing unrelated server paths or other extra roots would not be substituted with `<workspace>`; (c) `build_preview_snapshot()` omits `redact_paths` on `node.label` and does not mask `nid`/`source`/`target`/`relation`; (d) Phase 3 doc ingestion checks leaf `doc_path.is_symlink()` and `is_relative_to(ws_root.path)` (rather than `dir_path` + ancestor symlink check + `os.O_NOFOLLOW`), and commits document versions before the Phase 4 cancellation barrier (so partial doc versions persist even though `GraphDelta` is never committed). | Fail closed in `_mask_str()` (`"[redaction_error]"`), redact all configured roots + generic `/opt/...` or absolute path regexes on error details, pass `redact_paths` into `build_preview_snapshot()`, check `is_relative_to(dir_path)` + `O_NOFOLLOW` when reading docs, and optionally stage or document Phase 3 doc rollback on cancel. |
| **`P1-SEC-06`** | `src/projectbrain/graphify_engine/extractor.py:238, 291-296`, `workspace_guard.py:408` | **Extractor validation delta & Windows reparse points**: `_resolve_safe_workspace_path()` rejects only `\x00`/`\r`/`\n` (not all ASCII `< 32` / `127`) and matches `^[A-Za-z]:[\\/]` rather than `^[A-Za-z]:` (empirically `C:foo` still stays safely inside `<ws_root>/C:foo` due to `is_relative_to()`). `workspace_guard.py` uses `is_symlink()`, which is sufficient on Linux but should add reparse-point checks before Windows server deployments. | Align `extractor.py` control-char and drive-prefix checks with `workspace_guard.py`; add `FILE_ATTRIBUTE_REPARSE_POINT` check on `os.name == "nt"` when Windows hosts are supported. |
| **`P1-SEC-07`** | `src/projectbrain/server/routes/auth.py:79-91` | **Capability drift for `tech_lead`**: Hardcoded `PERSONA_CAPABILITIES["tech_lead"]` tuple omits `"graph:build"`, whereas `ODC_ROLE_PRESETS["tech_lead"]` (`presets.py:144`), `default_roles_seed.json:115`, and `role_catalog.py:59` include it. | Derive `PERSONA_CAPABILITIES["tech_lead"]` from `ODC_ROLE_PRESETS["tech_lead"].capabilities` (matching `pm` and `admin`). |
| **`P1-SEC-08`** | `src/projectbrain/server/api.py:1236-1250`, `src/projectbrain/server/routes/auth.py:713` | **Query tokens still accepted on non-stream `/graphify/*` routes**: `GET /graphify/build-jobs/*/stream` strictly rejects `?token=`/`?access_token=`/`?api_key=` with `400`, but `extract_bearer_token()` still accepts `?token=`/`?api_key=` on non-stream routes (e.g., `/workspace-browse`, `/build-jobs`). Mitigated by Nginx `ges_no_query` log format and header-only `graph_builder.js`. | Extend `query_token_forbidden` middleware check to all `/graphify/workspace-*` and `/graphify/build-jobs*` endpoints (preserving legacy MCP query-token compatibility separately). |
| **`P1-SEC-09`** | `src/projectbrain/server/routes/graphify.py:1962-1967, 1983-1988, 2032-2037` | **Job-ID existence oracle**: Detail, stream, and cancel endpoints return `404` when `job_id` is absent and `403` when `job_id` belongs to another project. Mitigated by 64-bit random hex IDs (`gbj_<16 hex>`) and permitted by Spec `INV-WF-06`. | Optionally return `404` uniformly on cross-project `job_id` lookups for strict anti-enumeration. |
| **`P1-SEC-10`** | `deploy/ges/nginx-ges.conf:27-41` | **Plain HTTP pilot listener**: Nginx listens on plain HTTP (`192.168.80.70:8090`, TLS block commented out). Bearer tokens and `pb_session` cookies (`secure` flag set only on HTTPS) travel unencrypted on the VLAN during pilot. | Enable the documented TLS 1.2/1.3 listener with internal CA cert and switch `PB_PUBLIC_BASE_URL` / `PB_PUBLIC_GATEWAY_URL` to `https://` before production rollout. |

### INFO (8)

1. **Legacy `/graphify/*` routes auth model** (`graphify.py:505-1514`): Pre-existing routes (`/sync`, `/subgraph`, `/graph`, `/search`, `/diff`, `/branches`, `/stats`, `/hardware`, `/query`, `/hybrid-query`, `/local-diff`) rely on `api.py` `rest_auth_middleware` (`PB_REQUIRE_REST_AUTH=true` in `.env.ges.example`) rather than route-level `require_auth=True`. All 8 new Phase 1 routes fail closed (`401`) even when `PB_REQUIRE_REST_AUTH=false`.
2. **Redundant fail-closed boolean branch** (`graphify.py:1648-1656`): In `_require_graph_builder()`, line 1650 (`not has_explicit_cap and role != "admin"`) already subsumes lines 1651-1655; no bypass exists, but cleaning it improves readability.
3. **UI-only `canBuildGraph()` fallback** (`graph_builder.js:210-217`): Falls back to `['admin', 'pm', 'tech_lead'].includes(role_preset)` if `capabilities` lacks `graph:build`; if an admin explicitly revokes `graph:build` from a `pm`/`tech_lead`, the button remains visible until clicked (backend strictly returns `403`).
4. **Event-loop blocking call** (`build_runner.py:1007`): `submit_job()` calls `resolve_safe_dir()` synchronously inside an `async def` handler; wrapping in `asyncio.to_thread()` avoids blocking on slow/networked filesystems.
5. **Subprocess hygiene in `extractor.py`** (`extractor.py:3518, 3904`): `workspace_guard.py` has zero subprocess calls. `extractor.py` runs `["git", "status", "--porcelain"]` (reachable in `git_dirty` mode) and `["git", "rev-parse", "--verify", base_branch]` (unreachable from Phase 1 `build_runner.py`) using argv lists (`shell=False`). Add `"--"` before `base_branch` as hygiene.
6. **PostgreSQL `hashtext()` advisory lock** (`build_runner.py:536`): 32-bit `hashtext(lock_key)` could theoretically serialize two unrelated build keys on hash collision (performance only, never breaks mutual exclusion).
7. **DLP scan false positives** (`api.py:515, 979`): Automated `mask_text()` scan matched pre-existing variable assignments (`inject_token`, `proj_ctx_token`) under `high-entropy-secret`; manually inspected and confirmed benign (zero secrets).
8. **Dual-dialect & migration hygiene** (`018_graph_build_jobs.sql`, `core/db.py:62`): `graph_build_jobs` uses strict SQLite/PostgreSQL types (`TEXT`/`INTEGER`/`BIGINT`), is registered in `_MASTER_ONLY_TABLES`, and passed idempotent PostgreSQL 16 verification in `phase1_test_report.json`.

---

## Independent Verification Commands Run

- Tracked secret/key file scan (`git ls-files`): **0 suspicious files**.
- Automated `gateway.dlp.mask_text()` scan across 16 Phase 1 & deploy files: **0 real secrets** (2 benign variable-name hits in `api.py:515,979`).
- Dynamic boundary test (`.venv/bin/python`, isolated `tempfile.TemporaryDirectory`):
  - Empty root, `/`, `/etc`, `/home`, `$HOME` → `0` allowed roots.
  - `..`, `../ws_root_sibling`, `a\..\b`, `/etc/passwd`, `C:\Windows`, `C:foo`, `\x00`, `\n`, `\r` → `BLOCKED (invalid_path)`.
  - `sym_out` → `BLOCKED (symlink_escape_blocked)`.
  - `.ssh`, `.aws`, `.gnupg` → `BLOCKED (invalid_path)`.
  - `.kube`, `.docker`, `.secrets`, `.git` → `ALLOWED` (logged as **`P1-SEC-01`**).
  - `/graphify/workspace-preview` in `_READ_ONLY_POST_ROUTES` → `False`.
  - `_DEFAULT_CSP_HEADER` contains `unpkg` → `False`.
- Frontend sink audit: zero `EventSource`, zero `eval()`/`new Function()`, zero `?token=`/`?access_token=`/`?api_key=`, all 5 `innerHTML` templates escaped with `esc()`, `vis-network.min.js` v10.3.1 verified `this.frame.innerText = g`.
- Nginx audit: all 6 `location` blocks strip all 9 spoofable identity headers; `location /graphify/` repeats `access_log ... ges_no_query` and disables buffering.
- Cookie audit: `pb_session` sets `httponly=True`, `samesite="lax"`, `secure=(scheme == "https")`, `path="/"`.

---

## Sign-Off

- **Phase 1 Security Gate 4 Verdict**: **`APPROVED`** *(0 CRITICAL, 0 HIGH; patch `P1-SEC-01` before production cutover and complete `P1-SEC-02` in Phase 3 per Spec `INV-WF-12`)*.
- **Auditor**: `P1-14` (`security-auditor` — AGY Carbon)
