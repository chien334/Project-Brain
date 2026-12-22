# Gate 4 Code Review Sign-Off — Phase 3 (`ges-live-graph-and-workflows`)

- **Task ID**: `P3-09` (`code-reviewer`, AGY Neon)
- **Scope**: Air-Gap Visual Drag-and-Drop Workflow Studio (`/app/workflows`), Offline Zero-CDN Assets & Icons, Strict Zero-Inline-Script CSP, SPA Routing/RBAC Integration, and Phase 3 Air-Gap/CSP/API Test Suite
- **Review Date**: `2026-12-21`
- **Spec Baseline**: [ges-live-graph-and-workflows.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-live-graph-and-workflows.spec.md) (Phase 3, `INV-WF-05`, `INV-WF-06`, `INV-WF-10`, `INV-WF-11`, `INV-WF-12`)
- **Plan Baseline**: [ges-live-graph-and-workflows.plan.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-live-graph-and-workflows.plan.md) (`P3-01`..`P3-08`)
- **Test Evidence**: [phase3_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/phase3_test_report.json) (`40/40` Phase 3 tests PASS, `143/143` Gate 2 regression PASS, live Air-Gap Chrome E2E on `http://192.168.80.70:8090`: `262` requests / `0` external non-LAN / `0` CSP violations / `0` console errors / `0` horizontal overflow at `1440x900` & `1280x900`, Light & Dark visually verified, RBAC `dev_fe` denied, clean DB/account/artifact teardown)
- **Reviewer Static & Syntax Verification**:
  - `node --check` on `workflow_canvas.js`, `workflow_inspector.js`, `workflow_studio.js`, `theme_boot.js`, `persona_nav.js`, `app.js` -> `SYNTAX_ALL_OK`
  - `.venv/bin/python -m py_compile src/projectbrain/server/api.py tests/test_wf_studio_airgap.py` -> `SYNTAX_ALL_OK`
  - Air-Gap / CDN / Dangerous-Primitive scan across all 10 reviewed files -> **0** CDN domains (`unpkg.com`, `cdnjs.cloudflare.com`, `fonts.googleapis.com`, `fonts.gstatic.com`, `jsdelivr.net`), **0** `EventSource`, **0** `?token=`/`access_token=`/`api_key=`, **0** `eval(`/`new Function(`, **0** inline `<script>` / `on*=` handlers in `index.html`, **0** `url()` refs in `workflow_studio.css`, **0** `!important` rules
  - Icon sprite parity (`airgap-icons.css` vs UI references): `index.html` (`110/110`), `app.js` (`86/86`), `persona_nav.js` (`16/16`) -> **0 missing icons**
  - CSS class parity (`workflow_studio.css` vs JS references): `workflow_canvas.js` (**0 missing**), `workflow_inspector.js` (**0 missing**), `workflow_studio.js` (**0 missing**; regex hit `wf-approvals-count` is the `pb:wf-approvals-count` custom event name)
- **Reviewed Size** (`27,479` total lines across 11 files in scope):
  - New: `workflow_canvas.js` (`2,132` LOC), `workflow_inspector.js` (`2,221` LOC), `workflow_studio.js` (`3,631` LOC), `workflow_studio.css` (`2,324` LOC), `theme_boot.js` (`20` LOC), `vendor/airgap-icons.css` (`351` LOC), `tests/test_wf_studio_airgap.py` (`919` LOC)
  - Modified: `index.html` (`3,041` LOC), `app.js` (`10,123` LOC), `persona_nav.js` (`1,104` LOC), `api.py` (`1,613` LOC)
- **Git HEAD**: `19dd94b275bc21adc1f0c95057594c1d0f46a8ae`

---

## Executive Verdict: `CHANGES_REQUESTED` *(0 P0 Blockers · 3 Surgical P1 Fixes · 7 P2 Follow-Ups)*

Phase 3 delivers a remarkably clean air-gap engineering foundation: `script-src 'self'` (zero `'unsafe-inline'`, zero `'unsafe-eval'`, zero CDNs) is enforced cleanly across both `standard` and `dedicated_project` modes, `theme_boot.js` externalizes pre-paint color-scheme initialization, `airgap-icons.css` achieves 100% icon coverage across `index.html`/`app.js`/`persona_nav.js` using inline SVG CSS masks, live SSE uses `fetch()` + `ReadableStream` + `Last-Event-ID`, artifact screenshots use authenticated `Blob` URLs with zero query tokens, every dynamic interpolation in `workflow_studio.js` (12 `innerHTML` sinks) and `workflow_inspector.js` (DOM `createElement`/`textContent`) is properly escaped, and `P3-FIX-CANVAS-CSS` resolved the viewport clipping/fold issue confirmed in the live E2E screenshots. There are **zero `P0` critical/security blockers**.

However, **three concrete, surgical `P1` functional/wire-contract defects** were uncovered during line-by-line review (none caught by regex static scans or the API-only test suite):

1. **`P1-1`** ([workflow_canvas.js:652-658](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_canvas.js#L652-L658), [workflow_studio.js:391-403,480-486,1325-1326](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L391-L403), [dag_engine.py:216-221,893-895](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L216-L221)): **Silent loss of edge `condition`/`branch` labels on Save, drag, or Inspector edit**, breaking `condition`/`switch` DAG routing (`tpl_web_ae_extract_to_hub` executes *both* branches unconditionally after saving).
2. **`P1-2`** ([workflow_studio.js:2923](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L2923), [pb_runner/runner.py:1075-1094](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py#L1075-L1094)): **Enrollment modal renders/copies a non-existent CLI command (`pb-runner enroll --server ... --token ...`) and puts the `pb_enr_*` secret token directly in CLI argv** (contradicts the actual `python -m pb_runner.runner --enroll` + `PB_RUNNER_ENROLLMENT_TOKEN` contract fixed in Phase 2 `P1-5`).
3. **`P1-3`** ([workflow_studio.js:864-866,2085-2155](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L864-L866)): **Live `step_log` SSE handler destroys and rebuilds the entire Inspector DOM on every single log line**, revoking active `Blob` screenshot previews mid-run, wiping focus/scroll/unsaved input edits, and creating O(N²) DOM churn for noisy steps.

All three fixes are small and surgical (`< 40` LOC combined). Once patched and covered by targeted checks, Phase 3 is ready for immediate `APPROVED` sign-off and handoff to Stage 6 (`P3-10` Security Audit).

---

## Summary Table

| Severity | Count | Status | Blocking Sign-Off? |
|---|---:|---|---|
| **P0 (Critical)** | 0 | Clean | — |
| **P1 (Required)** | 3 | Surgical fixes required (`P1-1`..`P1-3`) | Yes (before `APPROVED`) |
| **P2 (Follow-Up / Nit)** | 7 | Non-blocking UX, perf, lifecycle & decomposition | No |

---

## 5-Axis Evaluation

| Axis | Assessment | Evidence & Notes |
|---|---|---|
| **1. Correctness** | Needs `P1-1`..`P1-3` | Canvas Kahn layout, cubic-bezier SVG paths, undo/redo, schema-driven form generation, Web AE actions builder, REST payload contracts (`PUT /workflows/{id}`, `PATCH /workflows/clients/{id}/policy`, `POST /approvals/{id}/decide`, `POST /workflows/{id}/runs`, `POST /runs/{id}/kill`, `GET /runs/{id}`), and RBAC navigation gating (`app.js:766,2946`, `persona_nav.js:385-391`) all align with `routes/workflows.py`. Real bugs: silent edge `condition_branch` stripping (`P1-1`), broken enrollment CLI command (`P1-2`), `step_log` Inspector teardown (`P1-3`), plus read-only canvas snap-back wiping live status rings (`P2-1`) and `canvasAddNode`/`canvasDeleteNode` undo desync (`P2-3`). |
| **2. Readability & Simplicity** | Good (watch file sizes) | Clean JSDoc headers, descriptive names, single-purpose helpers (`esc`, `buildUpstreamExpressions`, `computeKahnLayout`, `sanitizeDagForApi`), zero dead shims, clean BEM/alias CSS with 0 `!important` rules. Key smell: `workflow_studio.js` (`3,631` LOC), `workflow_studio.css` (`2,324` LOC), `workflow_inspector.js` (`2,221` LOC), and `workflow_canvas.js` (`2,132` LOC) all exceed ~1,000 LOC (`P2-7`). |
| **3. Architecture** | Good (`P2-1`, `P2-2`, `P2-5`) | Strong modular separation (`canvas` / `inspector` / `studio` / `css` / `airgap-icons` / `theme_boot`), propagating `?v=3.5.0` cache-buster query cleanly, optional Phase 4 `workflow_approvals.js` hook ready. Gaps: `workflow_studio.js` eagerly imports missing `./workflow_approvals.js` (404 noise in Phase 3, `P2-2`), lacks `onDeactivate` hook for SPA tab switching (`P2-5`), and `workflow_canvas.js` lacks a native `readOnly` mode (`P2-1`). Note `app.js` also contains `window.PBGraphExplorer` incremental `vis.DataSet` integration (Phase 1 carry-over diff in working tree; clean and non-destructive). |
| **4. Security & Air-Gap (`INV-WF-05,06,10,11,12`)** | Strong (fix `P1-2` argv leak) | Zero external CDNs, `script-src 'self'` (no `'unsafe-inline'`/`'unsafe-eval'`), zero inline `<script>`/`on*=` handlers, `fetch()`+`ReadableStream` SSE with `Last-Event-ID` (no `EventSource`/`?token=`), authenticated `Blob` URLs with cleanup/revocation, strict `esc()` across all 12 `innerHTML` sinks in `workflow_studio.js` and `createElement`/`textContent` across `workflow_inspector.js` & `workflow_canvas.js`, `deepClone()` skips `__proto__`/`constructor`/`prototype` (`workflow_canvas.js:148`), high-risk non-idempotent `retry_max` locked to `0` (`workflow_inspector.js:2127`), `_WORKFLOW_RUNNER_POST_PATTERNS` delegates auth+CIDR checks cleanly to `workflows.py` (verified on all 7 endpoints: `register`, `heartbeat`, `poll`, `ack`, `log`, `artifact`, `complete`), and `query_token_forbidden` enforced on both Graphify & Workflow SSE routes (`api.py:1272-1294`). Only secret-hygiene issue is `P1-2` putting `pb_enr_*` in a copy-pasted CLI `--token` flag. |
| **5. Performance & Verification** | Good (`P1-3`, `P2-4`, `P2-7`) | Canvas uses `requestAnimationFrame` throttling, O(1) DOM node/edge caches, in-place status ring updates, and `willChange: transform`. Re-render issues: `step_log` rebuilds full Inspector per log line (`P1-3`), palette search replaces `.wf-palette` per keystroke (`P2-4`). Verification in `phase3_test_report.json` is thorough (`40/40` + `143/143` + live Air-Gap Chrome E2E `262` reqs / `0` external / `0` CSP violations), though `test_wf_studio_airgap.py` lacks JS round-trip unit tests (`P2-7`). |

---

## Detailed Findings

### P1 — Required Fixes (Before `APPROVED` Sign-Off)

#### `P1-1` — Silent Loss of Edge `condition`/`branch` Labels on Save, Drag, or Inspector Edit
- **Locations**:
  - [workflow_canvas.js:652-658](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_canvas.js#L652-L658) (`serializeEdge`)
  - [workflow_studio.js:391-403](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L391-L403) (`normalizeEdge`)
  - [workflow_studio.js:480-486](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L480-L486) (`sanitizeDagForApi`)
  - [workflow_studio.js:1325-1326](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L1325-L1326) (`saveWorkflowVersion`)
  - [dag_engine.py:216-221,893-895](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L216-L221) (`_edge_label`)
  - [schema.py:1911,1914](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py#L1911) (`tpl_web_ae_extract_to_hub`)
- **Axis**: Correctness (DAG Data Integrity)
- **Issue**: `workflow_canvas.js` normalizes `condition`/`branch`/`case`/`label` onto `edge.condition_branch` and `serializeEdge()` returns **only** `{ from, to, condition_branch }`. However, `workflow_studio.js` `normalizeEdge()` checks only `condition`, `branch`, and `label` — silently dropping `condition_branch` (and `case`). Consequently:
  1. Cloned `tpl_web_ae_extract_to_hub` starts with `{"from": "has_content", "to": "summarize_ae", "condition": "true"}` and `{"from": "has_content", "to": "finish", "condition": "false"}`.
  2. Merely dragging a node, editing any Inspector field (which fires `canvas.updateNode` -> `cb.onChange`), or clicking **Save** (`saveWorkflowVersion` passes `canvasGetDag()` directly to `sanitizeDagForApi()`) strips both condition labels to `{ from, to }`.
  3. On execution, `dag_engine.py:216-221` ignores `condition_branch` even if sent, and lines `893-895` treat every unlabelled outgoing edge as unconditionally `"active"` — running **both** the `true` and `false` branches regardless of condition outcome.
- **Remedy**: In `workflow_studio.js` `normalizeEdge()` and `sanitizeDagForApi()`, preserve `condition_branch` (mapping it to `out.condition` when neither `condition`, `branch`, nor `label` is set; also accept `edge.case`). Optionally accept `"condition_branch"` in `dag_engine.py` `_edge_label()` as defense-in-depth, and include `branch`/`condition_branch` in `computeDagDiff()` (`workflow_studio.js:628`). Add a Node round-trip test cloning `tpl_web_ae_extract_to_hub` through `canvas.setDag()` -> `canvas.getDag()` -> `sanitizeDagForApi()` asserting `"true"` and `"false"` survive intact.

#### `P1-2` — Enrollment Modal Emits Non-Existent CLI Command & Exposes `pb_enr_*` Token in Argv
- **Locations**:
  - [workflow_studio.js:2923](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L2923) (`openEnrollTokenModal`)
  - [pb_runner/runner.py:1075-1094](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py#L1075-L1094) (`build_arg_parser`)
- **Axis**: Correctness / Wire Contract & Security Hygiene (`INV-WF-11`)
- **Issue**: Line 2923 renders and copies:
  ```sh
  pb-runner enroll --server "${origin}" --token "${minted.enrollment_token}"
  ```
  There is no `pb-runner` binary, no `enroll` positional subcommand, no `--server` flag, and no `--token` flag in `pb_runner/runner.py` (actual CLI uses `python -m pb_runner.runner --server-url "${origin}" --enroll` reading `$env:PB_RUNNER_ENROLLMENT_TOKEN` — aligned with Phase 2 `P1-5` and `README-windows.md`). Passing the single-use `pb_enr_*` secret via `--token` argv also leaks it into shell history and OS process listings.
- **Remedy**: Replace line 2923 with the actual env-var Windows PowerShell command (and optionally a POSIX hint) matching `build_arg_parser()`:
  ```powershell
  $env:PB_RUNNER_ENROLLMENT_TOKEN="<token>"; python -m pb_runner.runner --server-url "<origin>" --enroll
  ```
  (using `minted.enrollment_token` and `origin`). Consider keeping only the token copy button primary and clearly noting it is cleared from shell env once consumed.

#### `P1-3` — Live `step_log` SSE Rebuilds Entire Inspector DOM & Revokes Screenshot Blob Previews
- **Locations**:
  - [workflow_studio.js:864-866](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L864-L866) (`handleRunSseFrame` `step_log`)
  - [workflow_studio.js:2085-2155](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L2085-L2155) (`renderInspectorArea`)
  - [workflow_inspector.js:1316-1318](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_inspector.js#L1316-L1318)
- **Axis**: Performance & Live Monitor Correctness
- **Issue**: Every `step_log` SSE frame for the currently selected node invokes `renderInspectorArea()`, which runs `destroyInspectorCleanup()` (`cleanupInspectorObjectUrls(formSlot)`), clears `formSlot.innerHTML`, and reconstructs the entire schema form + execution panel from scratch. During a live run:
  1. Any open authenticated screenshot preview (`<img>`) disappears and its `Blob` URL is revoked the instant the next log line arrives.
  2. Scroll position inside `.wf-run-logs`, `<details>` open/closed state, and input focus are reset on every log line.
  3. Up to `250` log lines trigger `250` full DOM teardowns/re-renders (`O(N²)` DOM nodes created).
- **Remedy**: Update only `.wf-run-logs` in-place (append the single new `.wf-run-log-line` element, trim oldest beyond `MAX_LOG_LINES_PER_STEP`, and update the `(N dòng)` header) when the `.wf-inspector-run-panel` is already mounted for `nid`, falling back to `renderInspectorArea()` only if the panel does not yet exist.

---

### P2 — Non-Blocking Follow-Ups & Minor Nits

1. **`P2-1` — Native `readOnly` Mode Missing in `workflow_canvas.js`** ([workflow_canvas.js:1662-1691](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_canvas.js#L1662-L1691), [workflow_studio.js:1832-1838](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L1832-L1838)): Read-only viewers (`developer`/`dev_fe`/`auditor`) or users viewing an older version can still drag nodes, draw draft edges, or press `Delete`. The `onChange` guard snaps back via `canvasInstance.setDag()`, which calls `state.statusMap.clear()` and `state.selectedNodeId = null` — **wiping live run rings and closing the Inspector**. Add a `readOnly` option to `createWorkflowCanvas` (or re-apply `applyStepStatusesToCanvas()` and preserve selection) that disables drag/connect/delete directly.
2. **`P2-2` — Guaranteed 404 Request When Opening Approvals Tab in Phase 3** ([workflow_studio.js:148-160](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L148-L160)): `loadPhase4ApprovalsModule()` eagerly runs `import('./workflow_approvals.js')`, which does not exist yet in Phase 3, producing a 404 network error/console log whenever Admin/PM opens the Approvals tab before falling back to `renderBuiltInApprovalsInbox()`. Gate behind a feature flag or inject via `registerApprovalsMountHook()` from Phase 4.
3. **`P2-3` — `canvasAddNode()` ID Sync & `canvasDeleteNode()` Undo Reset** ([workflow_studio.js:1703-1760](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L1703-L1760)): `canvasAddNode()` pushes `node` before calling `canvasInstance.addNode(node)` instead of adopting the normalized/deduplicated node returned by `addNode()`; it also calls `renderInspectorArea()` twice (via `onSelectNode` + explicit call). `canvasDeleteNode()` calls `canvasInstance.setDag()`, clearing the 30-step undo stack so Inspector deletions cannot be undone with `Ctrl+Z`.
4. **`P2-4` — Palette Search Full Subtree Replace & Caret Jump** ([workflow_studio.js:3229-3251](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L3229-L3251)): Replaces the entire `.wf-palette` subtree on every `input` event and forces `setSelectionRange(len, len)`, jumping the cursor to the end when editing mid-query. Toggle item visibility or replace only `.wf-palette-scroll` instead.
5. **`P2-5` — Tab-Switch Cleanup, Stale Async Guards & Detached `Blob` Guard**:
   - [app.js:65](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/app.js#L65) / [workflow_studio.js:3540-3543](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L3540-L3543): SSE streams and Blob URLs are cleaned up on `beforeunload` and project/run change, but there is no `onDeactivate` hook to stop active SSE streams when switching away to another SPA tab.
   - [workflow_studio.js:1172,3547](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L1172): No request-generation token on `loadWorkflows()`/`refreshAllStudioData()`, so switching projects rapidly can let an older response overwrite the active project's state.
   - [workflow_inspector.js:1223-1246](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_inspector.js#L1223-L1246): Add `if (!previewHost.isConnected) return;` right after `await onLoadArtifactBlob(...)` so an in-flight fetch never creates/registers a Blob URL for a detached node.
   - [workflow_studio.js:2231](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L2231): Fallback preview regex includes `gif` (`/\.(png|jpe?g|webp|gif)$/i`), whereas backend `artifacts.py` accepts only PNG/JPEG/WEBP (minor parity tweak).
6. **`P2-6` — Minor UX & CSP Hygiene Polish**:
   - [workflow_studio.js:1829](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L1829): `onSelectEdge` tracks `selectedEdgeKey` without providing an Inspector panel to edit `condition_branch` on newly drawn edges (needed for non-JSON authoring of `if`/`switch` workflows).
   - [workflow_inspector.js:1717](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_inspector.js#L1717): `<input type="number">` prevents inserting `{{trigger.input.*}}` expressions into integer/number schema fields.
   - [workflow_studio.js:2741](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L2741): History table renders `pending`/`expired` approvals with red `is-high` styling instead of `is-medium` / neutral.
   - [index.html:1332](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/index.html#L1332): `style="display:contents;"` on `#gbLiveBuildHost` (acceptable under `style-src 'self' 'unsafe-inline'`; move to CSS class if future CSP removes `'unsafe-inline'` for styles).
   - **FYI on `persona_nav.js:385-391` & `app.js:766`**: `allowEmptyCapsPersonas` is only triggered when `caps.length === 0` (legacy fallback) and `denyPersonas` always runs first; once all accounts have populated `capabilities_json`, consider removing the empty-caps fallback in Phase 4 for strict fail-closed symmetry.
7. **`P2-7` — Module Decomposition & JS Round-Trip Tests**:
   - **File-size inspection signal**: `workflow_studio.js` (`3,631` LOC), `workflow_studio.css` (`2,324` LOC), `workflow_inspector.js` (`2,221` LOC), and `workflow_canvas.js` (`2,132` LOC) all exceed ~1,000 LOC. Schedule focused submodule splits during Phase 4 (e.g., extract `workflow_sse.js`, `workflow_modals.js`, `workflow_views.js` from `workflow_studio.js`).
   - **Test gap**: `tests/test_wf_studio_airgap.py` thoroughly audits static CSP/CDN/forbidden primitives and Python versioning/RBAC APIs, but executes zero JS unit/round-trip checks. Adding a small Node test (`--input-type=module` or Vitest) covering `condition_branch` round-trip (`P1-1`), enrollment CLI format (`P1-2`), and read-only canvas behavior (`P2-1`) will prevent regressions.

---

## Verified Invariants Checklist

- [x] `INV-WF-05` RBAC: `app.js:766` & `persona_nav.js:385-391` show `/app/workflows` / `#btnTabWorkflows` only for `admin`, `pm`, `tech_lead`, `ba`, `qc` (explicitly denying `developer`, `dev_fe`, `dev_be`, `trainee`, `auditor`, `client`); backend returns `403` (`phase3_test_report.json` + `test_wf_studio_airgap.py`).
- [x] `INV-WF-06` Sub-Project Isolation: all Studio API calls pass explicit `project_id`; Blob URL cache keyed by `${projectId}:${artifactId}` and cleared on project switch.
- [x] `INV-WF-10` Non-`eval` safety: zero `eval()`, `new Function()`, or dynamic code execution across all Phase 3 JS modules; `deepClone()` strips `__proto__`/`constructor`/`prototype`.
- [x] `INV-WF-11` DLP & Secret hygiene: UI displays DLP-masked logs/outputs via `textContent`/`esc()`; note `P1-2` enrollment CLI `--token` argv exposure to fix before sign-off.
- [x] `INV-WF-12` 100% Air-Gap Offline UI & Strict CSP: zero CDN references anywhere in Phase 3 assets; `script-src 'self'` (zero `'unsafe-inline'`, zero `'unsafe-eval'`); zero inline `<script>` or `on*=` attributes in `index.html`; `theme_boot.js` externalized; `airgap-icons.css` covers 100% of referenced icons; live E2E verified `262` requests / `0` external / `0` CSP violations / `0` console errors; SSE uses `fetch()`+`ReadableStream`+`Last-Event-ID`; screenshots use authenticated `Blob` URLs.
- [x] `api.py:1269` `_WORKFLOW_RUNNER_POST_PATTERNS`: confirmed all 7 bypassed POST endpoints enforce runner auth (`_authenticate_runner_request` or single-use enrollment token + CIDR check + `_reject_query_token_params`) inside `routes/workflows.py`.
- [x] CSS parity: `workflow_canvas.js` (`0` missing classes), `workflow_inspector.js` (`0` missing classes), `workflow_studio.js` (`0` missing classes); zero horizontal overflow at `1440x900` & `1280x900` verified in `phase3_test_report.json`.
- [x] Tests & Live E2E: `40/40` Phase 3 PASS, `143/143` Gate 2 PASS, Light & Dark screenshots inspected, clean DB/account/artifact teardown confirmed.

---

## Sign-Off Signature

- **Reviewer**: `code-reviewer` (`P3-09`)
- **Model Engine**: `gemini-4-neon`
- **Verdict**: **`CHANGES_REQUESTED`** *(resolve `P1-1`, `P1-2`, `P1-3` -> re-verify -> flip to `APPROVED`)*
- **Sign-Off Hash**: `19dd94b275bc21adc1f0c95057594c1d0f46a8ae`
- **Ready for Security Audit (`P3-10`)**: `YES (parallel/after P1-1..P1-3 patch; zero P0 blockers)`

---

## Post-Hardening Sign-Off

- **Hardening Task**: `P3-HARDEN` (`builder`, AGY Helium)
- **Date**: `2026-12-21`
- **Resolved Findings**:
  1. **`P1-1` (Edge `condition_branch` / `condition` / `branch` preservation)** — Fixed across [workflow_canvas.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_canvas.js) (`serializeEdge` reads `condition_branch ?? condition ?? branch ?? null` and emits both `condition_branch` and `condition` when non-empty), [workflow_studio.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js) (`normalizeEdge`, `sanitizeDagForApi`, and `computeDagDiff` preserve `condition_branch`, `condition`, and `branch`), and [dag_engine.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py) (`_edge_label` evaluates `condition_branch`, `condition`, `branch`, `case`, `label`).
  2. **`P1-2` (Windows enrollment CLI snippet — no secret in argv)** — Fixed in [workflow_studio.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js): replaced `pb-runner enroll --server ... --token ...` with `$env:PB_RUNNER_ENROLLMENT_TOKEN="<token>"; python -m pb_runner.runner --server-url "<origin>" --enroll`.
  3. **`P1-3` (Incremental `step_log` SSE update without revoking Blob screenshots)** — Fixed in [workflow_studio.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js): `handleRunSseFrame` (`step_log`) now matches `step_run_id` and appends only the new textContent log line into `.wf-run-logs[role="log"]` (or mounts `.wf-run-logs-block` inside `.wf-inspector-run-panel` in-place), capped to `200` DOM lines with auto-scroll, without calling `renderInspectorArea()` or revoking active Blob screenshot previews.
  4. **`L-01` (Palette `availability` attribute escaping + log-level allowlist)** — Fixed in [workflow_studio.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js): allowlisted `availability` (`online|paused|offline`) and wrapped with `esc(availability)` inside `title="..."`, and allowlisted log levels (`info`, `warn`, `warning`, `error`, `debug`, `success`) via `sanitizeLogLevel()` / `logLevelCssClass()`.
- **Post-Hardening Verification**:
  - `node --check src/projectbrain/server/static/modules/workflow_canvas.js src/projectbrain/server/static/modules/workflow_studio.js` → `PASS`
  - `.venv/bin/python -m py_compile src/projectbrain/workflows/dag_engine.py` → `PASS`
  - `.venv/bin/pytest -q tests/test_wf_studio_airgap.py tests/test_wf_dag_engine.py` → **`82 passed in 24.53s` (100% PASS)**
  - Behavioral assertions (`_edge_label` `condition_branch`/`condition`/`branch`, enrollment CLI snippet, `${esc(availability)}`) → `PASS`
- **Final Verdict**: **`APPROVED`** *(0 P0 · 0 P1 · Phase 3 Gate 4 complete and cleared for Phase 4)*
