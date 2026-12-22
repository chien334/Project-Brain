# Gate 4 Code Review Sign-Off — Phase 1 (`ges-live-graph-and-workflows`)

- **Task ID**: `P1-13` (`code-reviewer`, AGY Neon)
- **Scope**: Trụ cột A — Dedicated Per-Project Server Source Picker, Async Live Build SSE, Progressive `vis.Network` Graph Viewer
- **Review Date**: 2026-12-21
- **Spec Baseline**: [ges-live-graph-and-workflows.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-live-graph-and-workflows.spec.md) (Phase 1, `INV-WF-01`..`INV-WF-06`, `INV-WF-11`, `INV-WF-12`)
- **Test Evidence**: [phase1_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/phase1_test_report.json) (`59/59` Phase 1 PASS, `286/286` regression PASS, live Chrome headless E2E on `192.168.80.70:8090` `hospital-suite` PASS)
- **Syntax Checks (reviewer re-verified)**: `python3 -m py_compile` on all 9 modified/new Python modules + `node --check` on `graph_builder.js` & `app.js` -> `SYNTAX_OK`
- **Change Size**: 13 modified tracked files (`+1466 / -138`) + 8 new source/test/vendor files

---

## Executive Verdict: `CHANGES_REQUESTED` *(0 P0 Blockers · 3 Targeted P1 Fixes · 8 P2 Follow-Ups)*

Phase 1 is well-engineered, cleanly scoped, and verified end-to-end against PostgreSQL 16 and live Chrome on `192.168.80.70:8090`. There are **zero `P0` critical blockers** (no active exploit on seeded roles, no XSS, no SQL injection, no secret leak, no broken happy path, and `db.transaction()` is completely absent from all new code).

However, **three surgical `P1` issues** (~20 lines total) were identified during deep inspection and should be patched before final `APPROVED` sign-off / Phase 2 handoff:

1. **`P1-1` (Security / Spec §3.1.1)**: Dead/unreachable `is_allowed_preset` defense-in-depth clause in `_require_graph_builder()` (`routes/graphify.py:1648-1655`).
2. **`P1-2` (Concurrency / Event-Loop Liveness)**: Synchronous `os.scandir` / `os.walk(50000)` / DB calls inside `async def` handlers (`routes/graphify.py:1771, 1810, 1825` and `build_runner.py:1007, 1606`).
3. **`P1-3` (Fail-Closed Spec `INV-WF-01`)**: `get_allowed_workspace_roots()` still returns `PB_EXTRA_WORKSPACE_ROOTS` when `PB_PROJECT_WORKSPACE_ROOT` is empty or invalid (`workspace_guard.py:289-318`).

Re-running the targeted Phase 1 test suite after patching `P1-1`..`P1-3` (plus two small regression tests) clears Phase 1 for immediate `APPROVED` sign-off.

---

## Summary Table

| Severity | Count | Status | Blocking Sign-Off? |
|---|---:|---|---|
| **P0 (Critical)** | 0 | Clean | — |
| **P1 (Required)** | 3 | Surgical fixes (~20 LOC) + 2 negative tests | Yes (before Phase 2 handoff) |
| **P2 (Follow-Up / Nit)** | 8 | Non-blocking polish, memory bounding, Phase 3 air-gap items | No |

---

## 5-Axis Evaluation

| Axis | Assessment | Notes |
|---|---|---|
| **1. Correctness & Spec Adherence** | ⚠️ Needs `P1-1`, `P1-3` | Migration `018_graph_build_jobs.sql`, dual-dialect `?` + `atomic_txn()`, 5-phase runner, single & batch (`1..20`) queueing, `409` duplicate lock, `Last-Event-ID` SSE replay, `graph:build` RBAC seeding (`admin`/`pm`/`tech_lead`), and progressive `vis.DataSet` preview all match Spec §3.1. Two edge-case divergences: dead preset guard in `_require_graph_builder` (`P1-1`) and extra roots allowed without valid primary root (`P1-3`). |
| **2. Architecture, Concurrency & Performance** | ⚠️ Needs `P1-2` | Clean separation (`workspace_guard.py`, `build_runner.py`, `routes/graphify.py`, `graph_builder.js`). Global `asyncio.Semaphore` (clamped `1..8`), PG `pg_advisory_xact_lock`, per-key `asyncio.Lock`, and degree-ranked preview caps (`<= 350` nodes, `<= 500` edges, `< MAX_VIS_EDGES = 600`) are strong. However, REST browse/preview/root endpoints and `submit_job` call sync FS/DB directly on the asyncio event loop (`P1-2`), and `_jobs` retains terminal states indefinitely (`P2-2`). |
| **3. Security & Isolation** | ✅ Strong (harden `P1-1`, `P1-3`) | `Path.is_relative_to()` used consistently (no prefix bug), segment-by-segment `is_symlink()` check, `os.walk(..., followlinks=False)`, zero-shell `.git/HEAD` reader, comprehensive sensitive denylist, DLP `mask_text()` + `<workspace>` host path redaction on all logs/errors/preview nodes, `/graphify/workspace-preview` excluded from `_READ_ONLY_POST_ROUTES`, query-string tokens (`?token=`, `?access_token=`, `?api_key=`) rejected with `400` in both `api.py` middleware and handler, Nginx `/graphify/` strips all 9 spoofable identity headers and uses `ges_no_query`, `vis-network.min.js` vendored locally (`unpkg.com` removed from CSP), `esc()` used on all dynamic HTML interpolations in `graph_builder.js`, `textContent` used in `app.js` node details. |
| **4. Maintainability, Error Handling & UX** | ✅ Good (`P2-4`..`P2-7`) | Consistent structured error codes (`workspace_root_unconfigured`, `symlink_escape_blocked`, `path_outside_root`, `build_lock_conflict`, `query_token_forbidden`). Cooperative cancellation prevents committing partial `GraphDelta`. Native `<dialog closedby="any">` with pointer fallback, light/dark tokens, Vietnamese UI, responsive stacking, and `409` auto-attach to active SSE stream are polished. Full-DOM `innerHTML` re-renders in Live Panel (`P2-4`) and minor `Cross-Source` chip truncation at 1440px (`P2-6`) are minor follow-ups. |
| **5. Test Coverage & Evidence Quality** | ✅ Strong (`P2-8`) | 59 focused Phase 1 tests (`TestMigration018GraphBuildJobs`, `TestFailClosedRootLoading`, `TestPathTraversalAndControlChars`, `TestSymlinkEscapeBlocking`, `TestSensitiveAndIgnoredFiltering`, `TestZeroShellGitAndPreview`, `TestRBACMatrixAllRoles`, `TestWorkspaceGuardHttpMapping`, `TestEndToEndAsyncBuildSseReplayAndDlp`, `TestConcurrencyLockBatchCancelAndRecovery`, `TestAirGapCspAndZeroCdn`), 286/286 regression, PostgreSQL 16 idempotent migration + role seed check, live Chrome headless E2E on `hospital-suite`/`dsf-notification-service` (159 requests, 0 `unpkg.com`, 0 console/HTTP errors, clean QA teardown, port `8080` untouched). |

---

## Detailed Findings

### P1 — Required Changes (Surgical, Before Final Sign-Off)

#### `P1-1` — Dead `is_allowed_preset` Defense-in-Depth Check in `_require_graph_builder()`
- **Location**: [routes/graphify.py:1642-1656](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/graphify.py#L1642-L1656)
- **Axis**: Security & Isolation / Spec Adherence (§3.1.1)
- **Issue**:
  ```python
  if (
      _ROLE_RANK.get(role, 0) < _ROLE_RANK.get("collaborator", 2)
      or (not has_explicit_cap and role != "admin")
      or (
          role != "admin"
          and not has_explicit_cap
          and (preset in _GRAPH_BUILDER_DISALLOWED_PRESETS or not is_allowed_preset)
      )
  ):
  ```
  Because the second branch already triggers whenever `role != "admin" and not has_explicit_cap`, the third branch is **completely unreachable**. If a custom DB override or migrated legacy role accidentally grants `graph:build` to a `developer`, `dev_fe`, `dev_be`, `ba`, or `qc` account, `_require_graph_builder()` allows access instead of blocking it. Default seeded DBs are unaffected (verified on live PostgreSQL: only `admin`, `pm`, `tech_lead` hold `graph:build`), so this is `P1` rather than `P0`.
- **Remedy**: Remove `and not has_explicit_cap` from the preset check so both `graph:build` AND canonical preset allowlist are enforced:
  ```python
  if (
      _ROLE_RANK.get(role, 0) < _ROLE_RANK.get("collaborator", 2)
      or (role != "admin" and not has_explicit_cap)
      or (role != "admin" and (preset in _GRAPH_BUILDER_DISALLOWED_PRESETS or not is_allowed_preset))
  ):
  ```
  Add a negative test asserting `403` when a `developer` account is explicitly granted `graph:build` in `capabilities_json`.

#### `P1-2` — Blocking Filesystem/DB Calls Inside `async def` Handlers Stall the Event Loop
- **Locations**:
  - [routes/graphify.py:1771](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/graphify.py#L1771) (`get_allowed_workspace_roots()`)
  - [routes/graphify.py:1810](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/graphify.py#L1810) (`browse_directory(...)` — sync `os.scandir`, language sampling, `.git/HEAD` reads, and `tenant_manager.list_project_sources()` DB call)
  - [routes/graphify.py:1825](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/graphify.py#L1825) (`preview_directory(...)` — sync `os.walk` up to `50,000` files)
  - [build_runner.py:1007](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/build_runner.py#L1007) & [build_runner.py:1606](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/build_runner.py#L1606) (`resolve_safe_dir(...)`)
- **Axis**: Architecture, Concurrency & Performance
- **Issue**: All four paths run blocking filesystem/DB I/O directly on FastAPI's asyncio event loop. On the single-worker uvicorn deployment (`projectbrain-ges.service`), a dry-run preview over a large repo blocks concurrent HTTP responses and SSE keepalive/event delivery until scanning completes. (`list_build_jobs`, `get_build_job`, `stream_build_job`, and `cancel_build_job` already properly use `asyncio.to_thread`.)
- **Remedy**: Offload each call with `await asyncio.to_thread(...)` (`get_allowed_workspace_roots`, `browse_directory`, `preview_directory`, and `resolve_safe_dir`).

#### `P1-3` — `get_allowed_workspace_roots()` Allows Extra Roots When Primary Root Is Unset/Invalid
- **Location**: [workspace_guard.py:289-318](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/workspace_guard.py#L289-L318)
- **Axis**: Correctness & Fail-Closed Security (`INV-WF-01`)
- **Issue**: If `PB_PROJECT_WORKSPACE_ROOT` is empty, missing, or rejected (e.g., typo or `/etc`), execution continues to lines 303-318 and returns valid entries from `PB_EXTRA_WORKSPACE_ROOTS` (`extra_1`, ...), bypassing the mandatory `503 workspace_root_unconfigured` contract in Spec §1.2 and §3.1.2.
- **Remedy**: Return `[]` immediately if `not raw_primary` or `primary_resolved is None` before reading `PB_EXTRA_WORKSPACE_ROOTS`, and add a regression test covering empty/invalid primary + valid extra root.

---

### P2 — Non-Blocking Follow-Ups & Minor Nits

1. **`P2-1` — Narrow Queued-Cancel DB Overwrite Window** ([build_runner.py:1504, 1589-1632](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/build_runner.py#L1589-L1632)): Line 1589 ignores the `rowcount` returned by `_update_job_fields(..., only_statuses=("queued",))`, and lines 1504 & 1621 omit `only_statuses`. In the microsecond window between DB commit (`queued -> cancelled`) and `state.cancel_event.set()` (`build_runner.py:1201`), `_execute_job` could overwrite `phase`/`total_files`/`finished_at` on the cancelled row (still will not commit `GraphDelta` once Phase 4 checks `cancel_event`). Fix: raise `_BuildCancelledError` if `updated == 0` at line 1589, add `only_statuses=("running", "cancelling")` at line 1621, and guard `_finalize_terminal` at line 1504 against overwriting an already-cancelled row.
2. **`P2-2` — Unbounded In-Memory Retention in `GraphBuildRunner._jobs`** ([build_runner.py:798, 1046, 2158-2160](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/build_runner.py#L798)): Terminal `_JobStreamState` entries (each holding up to 500 SSE events + `latest_preview_json`) are never evicted from `self._jobs`. Since DB already stores `logs_tail_json` and `preview_snapshot_json` for replay, add bounded LRU/TTL eviction (e.g., max 100 terminal jobs or 1h TTL) for long-running server instances.
3. **`P2-3` — Partial Document Hub Side Effect When Cancelled Mid-Phase 3** ([build_runner.py:1798-1896](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/build_runner.py#L1798-L1896)): Phase 3 (`splitting_docs`) runs before Phase 4 (`persisting`), matching Spec §3.1.4. Cancellation cleanly prevents committing partial `GraphDelta`, but documents already ingested in earlier iterations of Phase 3 remain in Document Hub. Document this operational behavior or defer doc ingestion until after graph persistence if transactional symmetry is desired.
4. **`P2-4` — Full-Container `innerHTML` Re-Renders Reset Focus & Scroll** ([graph_builder.js:922, 1732](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/graph_builder.js#L1732)): `renderLiveBuildPanel()` replaces `panel.innerHTML` on every `phase`/`progress`/`graph_preview` tick, dropping keyboard focus on the Cancel button, log filters, or scroll toggle. `renderSourcePickerModal()` similarly resets `.gb-dir-list` scroll position when clicking a directory for preview. Also **Nit**: change `<h1 id="gbSourcePickerTitle">` (`graph_builder.js:925`) to `<h2>` to preserve a single document `<h1>`.
5. **`P2-5` — Client `canBuildGraph()` Fallback vs Explicit Revocation** ([graph_builder.js:214-216](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/graph_builder.js#L214-L216)): If an admin explicitly removes `graph:build` from a custom `pm`/`tech_lead` role, the UI fallback `['admin', 'pm', 'tech_lead'].includes(roleVal)` still displays the builder button (backend safely rejects with `403`). Prefer trusting `capabilities` whenever present and non-empty.
6. **`P2-6` — Minor Visual Truncation & Embedding Latency** ([phase1_test_report.json:193-194](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/phase1_test_report.json#L193-L194)): At `1440x900` with `.gb-live-panel` expanded, the rightmost `#graphHudStats` chip (`Cross-Source`) clips behind `#graph-hud-controls` (`Cross...`). Separately, CPU-heavy doc-embedding ingestion of large doc repos (e.g., `hospital-overview`, 91 markdown docs) elevates HTTP latency on single-worker uvicorn; consider worker-process offloading or rate throttling in Phase 2.
7. **`P2-7` — Phase 3 Air-Gap Prerequisites & Minor Edge-Cap Alignment** ([api.py:225-233](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L225-L233), [index.html:12-17](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/index.html#L12-L17), [config.py:768](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/config.py#L768), [app.js:6679](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/app.js#L6679)): `vis-network.min.js` is vendored and `https://unpkg.com` is removed from CSP, fulfilling Phase 1 scope. Remaining external URLs (Google Fonts, FontAwesome `cdnjs.cloudflare.com`) and `script-src 'unsafe-inline'` **must** be eliminated in Phase 3 for strict `INV-WF-12` 100% air-gap compliance. Also align `PB_GRAPH_PREVIEW_MAX_EDGES` upper clamp (`config.py`: `599` vs `build_runner.py`: `500`) and optionally add a defensive edge cap (`MAX_VIS_EDGES = 600`) inside `applyIncrementalPreview()`.
8. **`P2-8` — Minor Test Coverage Gaps**: Add unit/integration tests for (a) `developer` with explicit `graph:build` override blocked (`P1-1`), (b) empty/invalid `PB_PROJECT_WORKSPACE_ROOT` + valid `PB_EXTRA_WORKSPACE_ROOTS` returning `503` (`P1-3`), (c) queued-cancel transition race (`P2-1`), and (d) `mode="git_dirty"` execution through `build_runner.py`.

---

## Verified Invariants Checklist

- [x] `db.transaction()` absent in all new Phase 1 modules; `?` placeholders & `atomic_txn()` used throughout
- [x] Migration `018_graph_build_jobs.sql` pure ANSI SQL, registered in `core/db.py` `_MASTER_ONLY_TABLES`, idempotent on PostgreSQL 16
- [x] `graph:build` seeded ONLY for `admin`, `pm`, `tech_lead` (verified on live PostgreSQL & `test_ges_hierarchical_iam.py`)
- [x] `/graphify/workspace-preview` NOT added to `_READ_ONLY_POST_ROUTES`
- [x] SSE uses `fetch()` + `ReadableStream` + `Authorization` header (never `EventSource` with `?token=`), rejects `?token=`/`?access_token=`/`?api_key=` with `400`
- [x] Nginx `/graphify/` disables buffering (`proxy_buffering off`, `3600s` read timeout), uses `ges_no_query`, and repeats all 9 spoofed header strips
- [x] `workspace_guard.py` uses `is_relative_to()`, segment-level `is_symlink()`, `followlinks=False`, zero `subprocess`, hardcoded sensitive denylist
- [x] `extractor.py` adds `bin`, `obj`, `target`, `coverage`, `.next`, `.nuxt`, `.turbo`, `.cache`, `.idea`, `.vscode`, `.ssh`, `.aws`, `.gnupg` to `IGNORED_DIRS` and hardens `scoped_paths` + full walk with symlink/traversal/sensitive guards
- [x] `vis-network.min.js` vendored locally (`645,892` bytes), `https://unpkg.com` removed from `_DEFAULT_CSP_HEADER`, zero external URLs in `graph_builder.js` / `graph_builder.css`
- [x] `59/59` Phase 1 tests, `286/286` regression tests, live Chrome headless E2E on `hospital-suite` PASS, legacy `:8080` untouched
- [x] `P1-1`: `_require_graph_builder()` preset guard reachable even when `graph:build` is present in `caps`
- [x] `P1-2`: Sync FS/DB calls in `routes/graphify.py` & `build_runner.py` wrapped in `asyncio.to_thread()`
- [x] `P1-3`: `get_allowed_workspace_roots()` returns `[]` when `PB_PROJECT_WORKSPACE_ROOT` is empty/invalid
- [x] `P1-SEC-01`: Direct `rel_path` access to hidden/sensitive directories (`.git`, `.kube`, `.docker`, `.secrets`, `.projectbrain`, `.agents`, `.gemini`) rejected with `WorkspacePathError(code="invalid_path")`

---

## Post-Hardening Verification

- **Task ID**: `P1-HARDEN` (`builder`, AGY Helium)
- **Date**: 2026-12-21
- **Fixes Applied**:
  1. **`P1-1`** ([routes/graphify.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/graphify.py)): Enforced canonical preset allowlist (`admin`, `pm`, `tech_lead`) in `_require_graph_builder()` (and pre-check in `cancel_build_job()`) even when `graph:build` is mistakenly granted in `capabilities_json`; also fixed missing keyword-only `source_id=None` on `_record_capability_denial()` calls exposed by negative testing.
  2. **`P1-2`** ([routes/graphify.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/graphify.py), [build_runner.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/build_runner.py)): Offloaded `get_allowed_workspace_roots()`, `browse_directory()`, `preview_directory()`, and `resolve_safe_dir()` via `await asyncio.to_thread(...)`.
  3. **`P1-3`** ([workspace_guard.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/workspace_guard.py)): `get_allowed_workspace_roots()` now fails closed (`[]`) immediately whenever `PB_PROJECT_WORKSPACE_ROOT` is empty, missing, or rejected, without falling back to `PB_EXTRA_WORKSPACE_ROOTS` (`INV-WF-01`).
  4. **`P1-SEC-01`** ([workspace_guard.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/workspace_guard.py)): Expanded blocked path segments in `resolve_safe_dir()` to `_HIDDEN_SENSITIVE_DIRS | {".git", ".projectbrain", ".agents", ".gemini", ".kube", ".docker", ".secrets"}` returning `WorkspacePathError(code="invalid_path")`.
- **Verification**:
  - `py_compile`: PASS across all 5 modified Python files.
  - Pytest (`tests/test_ges_workspace_guard.py` + `tests/test_ges_ui_graph_builder.py`): **72 passed, 0 failed** (`24.63s`, including 13 new negative tests for `P1-1`, `P1-3`, and `P1-SEC-01`).
  - Live service restart (`projectbrain-ges.service`): `active`, `http://127.0.0.1:8090/health` -> `200 OK`, legacy `http://127.0.0.1:8080/health` -> `200 OK` (untouched).
- **Post-Hardening Sign-Off**: **`APPROVED`** (Cleared for Phase 2 handoff)
