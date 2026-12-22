# Phase 3 Gate 4 Air-Gap, CSP, XSS & RBAC Security Audit Report

- **Task ID**: `P3-10`
- **Auditor**: `security-auditor` (Rule 1 Locked)
- **Model Engine**: `gemini-4-carbon` (effort: `high`)
- **Feature**: Phase 3 — Air-Gap Offline Assets + Dynamic Workflow Studio UI (`ges-live-graph-and-workflows`)
- **Audit Date (UTC)**: `2026-12-21`
- **Target Scope**: `INV-WF-05`, `INV-WF-10`, `INV-WF-11`, `INV-WF-12` (Workflow Studio UI, offline assets, strict CSP, token/Blob URL safety, and frontend-backend RBAC parity)
- **Baseline Test Evidence**: [phase3_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/phase3_test_report.json) (`PASS` — Gate 1: `40/40` `test_wf_studio_airgap.py`; Gate 2: `143/143` regression; Gate 3: Air-Gap Chrome E2E on `http://192.168.80.70:8090/app/workflows` with `262` requests, `0` external non-LAN requests, `0` CSP violations, `0` console errors, `0` uncaught exceptions, Flow B `dev_fe` redirect & `403`, full ephemeral cleanup)
- **Findings Summary**: `0 Critical` | `0 High` | `0 Medium` | `5 Low` | `5 Informational`
- **Verdict**: **`APPROVED`** *(Zero Critical/High/Medium blockers; 5 Low defense-in-depth hardening items documented)*

---

## 1. Scope & Audited Files

No application code was modified during this audit.

| Layer | File | Lines | SHA-256 | Key Security Responsibility |
|---|---|---:|---|---|
| DAG Canvas | [workflow_canvas.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_canvas.js) | `2,132` | `e6d2b6981aed30090668ef96d7ed53159e41366ce1d52842841f22259d4f7367` | Zero-CDN SVG bezier edges, draggable DOM nodes, `textContent` labels, `__proto__` clone filter |
| Dynamic Inspector | [workflow_inspector.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_inspector.js) | `2,221` | `0de41d390fb498afe09ab121c91e59b43a8245682a09d7341c47bebfe84c5fed` | JSON Schema form generation, upstream-only expression chips, `blob:` artifact preview/revoke, retry lock for high-risk non-idempotent steps |
| Studio Workbench | [workflow_studio.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js) | `3,631` | `a68f48e08a6eda890f45ad86d37b06be4c392342cfdc0e567c664fedb7adeba8` | Dynamic palette, template/version UI, Fetch+ReadableStream SSE monitor, Blob URL artifact cache, dialogs, UI RBAC gating |
| Studio Styles | [workflow_studio.css](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.css) | `2,324` | `1a66b08c6ee33a492747cac131b60ed4db3e828d44cd94a363b155a5d876271c` | Isolated `.wf-*` layout/theme tokens (`0` `url()`, `0` `@import`, `0` CSS `expression()`) |
| Theme Bootstrap | [theme_boot.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/theme_boot.js) | `20` | `17ae2362aa9480451f58a25bbf90c568414b754295594927e8b307d3d116ede6` | External pre-paint `color-scheme` boot script enabling `'unsafe-inline'` removal from `script-src` |
| Offline Icons | [airgap-icons.css](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/vendor/airgap-icons.css) | `351` | `247eca743ff2ac2adf5e23910f9d6902aaf650fc4e78101853d1cb5ec664c13a` | Offline system font stacks + `223` inline `data:image/svg+xml` icon masks (`0` external URLs) |
| SPA Shell | [index.html](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/index.html) | `3,041` | `315021e49f2f007a68335bbf6444e7a39e98654cbd5ca1bbba92d8eb7d405fae` | Local-only `<script>`/`<link>` tags, zero inline scripts, zero inline `on*=` handlers, `#btnTabWorkflows`, `#workflowStudioTab` |
| SPA Router & Shell | [app.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/app.js) | `10,123` | `64a3903af750450cdb623e33e83e05946f850ec1a1bb9a3c054ae444e76fd5e6` | `/app/workflows` route registration, `canAccessRoute()`, `navigateTo()` redirect, `PBWorkbench.copyText`, `showToast`/`confirmAction` |
| Role-First Sidebar | [persona_nav.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/persona_nav.js) | `1,104` | `172428f99e5a875fb5dc464a904bf5c325bd0b2d22b23518b404994ec94a3239` | `ROLE_CORE_NAV`, `canShowNavLink('btnTabWorkflows')`, `enforcePortalRouteGuard()` |
| FastAPI Middleware & CSP | [api.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py) | `1,613` | `15655975f7d34a97f47d7ddad66828f79c00931660dddf44f69d75ce9b3b474e` | `_build_csp_header()`, security headers, `rest_auth_middleware`, query-token rejection on SSE streams, `portal:only` enforcement |
| Workflow REST/SSE/WS | [workflows.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py) | `1,657` | `7fa0eb764248c9b150d6676813ae1377f83989f8e282eb53e37e314c6f830ab4` | Backend RBAC (`_require_wf_*`), project isolation, query-token rejection on SSE/WS/runner POSTs, `nosniff`+`attachment` artifacts |

Supporting files cross-checked (read-only): [workbench_bridge.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workbench_bridge.js), [dompurify.min.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/vendor/dompurify.min.js), [vis-network.min.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/vendor/vis-network.min.js), [default_roles_seed.json](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/default_roles_seed.json), [auth.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/auth.py), [client_registry.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/client_registry.py), [dlp.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/dlp.py), [dag_engine.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py), [schema.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py), [nginx-ges.conf](file:///home/andrew/Documents/local-device/Project-Brain/deploy/ges/nginx-ges.conf), and [test_wf_studio_airgap.py](file:///home/andrew/Documents/local-device/Project-Brain/tests/test_wf_studio_airgap.py).

---

## 2. Formal Invariant Verification Matrix

| Invariant | Status | Verified Enforcement & Evidence | Notes / Related Findings |
|---|---|---|---|
| **INV-WF-05**: Frontend-Backend RBAC Parity | **PASS** | `persona_nav.js:385-391` and `app.js:766, 2886-2915, 2945-2949, 3852-3867, 3910-3915` hide `#btnTabWorkflows` and redirect direct `/app/workflows` navigation for `developer`, `dev_fe`, `dev_be`, `trainee`, `auditor`, and `client` (`portal:only`). `default_roles_seed.json` grants `workflow:design`/`workflow:run` strictly to `{admin, pm, tech_lead, ba, qc}`, `workflow:manage_clients`/`workflow:approve_high_risk` strictly to `{admin, pm}`, and none to the 6 denied roles. `routes/workflows.py:411-622` enforces double-check (`_ROLE_RANK` + capability + canonical `role_preset` + `is_project_allowed`) and blocks `client`/`portal:only` universally (`403`). Live Flow B confirmed `btnTabWorkflows` hidden, `/app/workflows` redirected to `/app/copilot`, and `POST /workflows` returned `403`. | See `L-04` (minor frontend parity edge cases; backend enforces strictly). |
| **INV-WF-10**: Non-`eval` Safe Expression UI & Engine | **PASS** | Zero `eval()`, `new Function()`, string-arg `setTimeout`/`setInterval`, or template execution across all 3 workflow JS modules (`workflow_inspector.js:1520` is UI help text only). Expression chips (`workflow_inspector.js:488-558`) restrict identifiers with `/^[a-zA-Z0-9_-]{1,64}$/` strictly to `trigger.input.*` and upstream DAG nodes (`computeUpstreamNodes`, `workflow_studio.js:495-524`). Backend `expression.py` enforces safe recursive-descent parsing. | `workflow_canvas.js:148` also guards `deepClone` against `__proto__`, `constructor`, and `prototype`. |
| **INV-WF-11**: XSS & DOM Safety | **PASS (with Low defense-in-depth item `L-01`)** | Every dynamic DOM node in `workflow_canvas.js` (node labels, IDs, capability subtitles, SVG edge branch labels, ARIA labels) and `workflow_inspector.js` (log lines, error codes/details, JSON output/resolved input, artifact filenames, descriptions, field labels) uses `textContent` or `.value`. All `12` `innerHTML` assignments in `workflow_studio.js` escape workflow names, descriptions, node labels, edge labels, log lines, errors, artifact filenames, client IDs, URL prefixes, and approval fields via `esc()` (`PBWorkbench.escapeHTML`, escaping `& < > ' "`). `app.js:1085, 1178-1179` (`showToast`, `confirmAction`) use `textContent`. | See **`L-01`** (`availability` unescaped in `title="..."` at `workflow_studio.js:2008`; currently restricted server-side to `"online"\|"paused"\|"offline"`). |
| **INV-WF-12**: Air-Gap Zero-CDN, Strict CSP, Token & Blob URL Safety | **PASS** | `api.py:234-255` emits `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data: blob:; connect-src 'self' ws: wss:; base-uri 'self'; object-src 'none'; frame-ancestors 'none'` on both `standard` and `dedicated_project` modes (no `'unsafe-inline'` in `script-src`, no `'unsafe-eval'`, zero CDN hosts). `index.html` has zero inline `<script>` tags, zero inline `on*=` attributes, and local-only `/static/*` scripts/stylesheets. Zero `EventSource`, zero `?token=` in SSE or `<img>` `src`, authenticated `fetch()` + `ReadableStream` SSE (`Last-Event-ID`), `URL.createObjectURL` + `URL.revokeObjectURL` lifecycle, zero `navigator.clipboard.writeText` in workflow modules. Gate 3 Chrome E2E recorded `262` requests with `0` non-LAN requests and `0` CSP violations. | See `L-02`, `L-03`, `L-05`, `I-02`, `I-04`. |

---

## 3. Deep-Dive Audit by Control Axis

### 3.1 XSS & DOM Safety (`INV-WF-11`) — Complete `innerHTML` & Sink Inventory

| Module | Total `innerHTML` Hits | Exact Line Audit | Verdict |
|---|---:|---|---|
| `workflow_canvas.js` | **1** | `L112`: `probe.innerHTML = '<svg></svg>'` — constant literal solely to obtain SVG `namespaceURI` without embedding an `http://` string literal. All dynamic node labels (`L817-818`), capability IDs (`L824-825`), risk badges (`L807`), `aria-label` (`L850, 859, 910`), and SVG `<text>` edge labels (`L948`) use `textContent` / `setAttribute`. | **SAFE** |
| `workflow_inspector.js` | **4** | `L821` (`''`), `L1220` (`''`), `L1318` (`''`) clear containers only. `L1324` inserts static `createEmptyIconSvg()` (`L680`) + `esc('...')` static copy. All dynamic log lines (`L1155`), error codes/details (`L1061, 1067`), formatted output/resolved input JSON (`L1110, 1128`), artifact filenames (`L1187, 1251, 1259-1260`), schema titles/hints (`L690, 706, 1684, 1693`), and field errors (`L1267, 1740, 1832, 1885`) use `textContent` / `.value`. | **SAFE** |
| `workflow_studio.js` | **12** | `L1915` (fallback canvas: all fields `esc()`), `L2098` (empty inspector & run feed: all `esc()`), `L2120` (static slot divs), `L2160` (fallback node inspector: all `esc()`), `L2203` (fallback step run/logs/output/artifacts: all `esc()`), `L2319` (`renderLiveRunBannerHtml()`: all `esc()`), `L2693` (built-in approvals inbox: all `esc()`), `L2780` (`openDialogWithHtml`: `title` escaped via `esc(title)`, all 6 callers at `L2799, 2852, 2892, 2959, 3004, 3035` escape every dynamic value inside `bodyHtml`), `L2925` (enrollment token result: `minted.enrollment_token`, `cliCmd`, `expires_at` all `esc()`), `L3078` (static portal-only notice), `L3094` (main shell: all `esc()`), `L3237` (`renderPalettePaneHtml`: all `esc()` **except `availability` at `L2008` — see `L-01`**). | **SAFE** (`L-01` hardening) |
| `persona_nav.js` | **8** | `L733`, `L847` (`''`); `L754`, `L768` (persona switcher: `esc()` on icon, label, key); `L862` (bell shell: `esc()` on `t(...)` + static strings); `L955`, `L991` (static strings); `L959` (notification feed: `route` checked `startsWith('/app/')` + `esc()`, `title`/`body`/`category`/`ts` all `esc()`). | **SAFE** |

Additional checks:
- **Zero** `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval`, `new Function`, `postMessage`, `javascript:`, `vbscript:`, or `data:text/html` across all audited Phase 3 modules.
- **Zero** inline `on*=` attributes in `index.html`.
- `PBWorkbench.escapeHTML` (`workbench_bridge.js:53-62`, `app.js:10037-10045`) encodes `&`, `<`, `>`, `'`, `"` consistently; `workflow_canvas.js:93-100` and `workflow_inspector.js:85-97` enforce the same 5-character escape map.
- `workflow_studio.js:121, 125, 154` dynamic `import()` calls propagate `MODULE_QUERY` strictly onto fixed relative filenames (`./workflow_canvas.js`, `./workflow_inspector.js`, `./workflow_approvals.js`), safe against remote loading or path injection.

### 3.2 Air-Gap Zero-CDN & Strict CSP (`INV-WF-12`)

**Observed CSP header** (`api.py:242-252`, confirmed live in `phase3_test_report.json:14`):
```text
default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data: blob:; connect-src 'self' ws: wss:; base-uri 'self'; object-src 'none'; frame-ancestors 'none'
```

| Directive / Check | Result | Evidence |
|---|---|---|
| `default-src 'self'` | **PASS** | `api.py:243` |
| `script-src 'self'` (no `'unsafe-inline'`, no `'unsafe-eval'`, no CDN) | **PASS** | `api.py:244`; inline pre-paint boot moved to [theme_boot.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/theme_boot.js) |
| `style-src 'self' 'unsafe-inline'` | **PASS** | Matches `INV-WF-12` spec contract (`I-02` notes future removal once `#fixPermShellStyles` moves to external CSS) |
| `font-src 'self' data:` | **PASS** | `api.py:246`; offline system stacks in `airgap-icons.css:20-23` |
| `img-src 'self' data: blob:` | **PASS** | `api.py:247`; supports inline SVG favicon/masks + authenticated `blob:` screenshots |
| `connect-src 'self' ws: wss:` | **PASS** | `api.py:248` |
| `base-uri 'self'; object-src 'none'; frame-ancestors 'none'` | **PASS** | `api.py:249-251` + `X-Frame-Options: DENY` + `X-Content-Type-Options: nosniff` + `Referrer-Policy: strict-origin-when-cross-origin` (`api.py:1501-1503`) |
| Zero CDN domains (`unpkg.com`, `cdnjs.cloudflare.com`, `fonts.googleapis.com`, `fonts.gstatic.com`, `jsdelivr.net`, etc.) | **PASS** | Full scan across `static/` (`*.html`, `*.js`, `*.mjs`, `*.css`, `*.json`, `*.svg`): **0 hits**. |
| `index.html` script/link/embed tags | **PASS** | Exactly `6` local `<script src="/static/...">` tags, `4` local `<link rel="stylesheet" href="/static/...">` + inline `data:image/svg+xml` favicon, `0` inline `<script>` bodies, `0` `<iframe>`/`<object>`/`<embed>`/`<base>`, `0` `on*=` attributes. |
| CSS `url()` / `@import` scan | **PASS** | `workflow_studio.css`: `0` `url()`, `0` `@import`, `0` `expression()`, `0` `javascript:` (`7` `overscroll-behavior: contain` only). `graph_builder.css` & `style.css`: `0` external URLs, `0` `@import`. `airgap-icons.css`: `223` inline `data:image/svg+xml` masks, `0` external URLs. |
| Vendored assets (`static/vendor/`) | **PASS** | `airgap-icons.css` (`88,950 B`), `dompurify.min.js` (`11,252 B`), `vis-network.min.js` (`645,892 B` — only 8 license/homepage comment URLs, 0 runtime CDN fetches), `fonts/README.md` (`3,911 B`). |
| Live `http://` literals in HTML/JS | **PASS** | `workflow_studio.js`, `workflow_canvas.js`, `theme_boot.js`, `persona_nav.js`: `0`. `workflow_inspector.js:779, 1976, 1991, 2104`: internal placeholder hints (`https://ae-dev.hospital.local/...`). `index.html` / `app.js`: SVG namespace URI and user-editable LLM API placeholder hints only (never fetched by browser). |

### 3.3 Token, SSE, Blob URL & Clipboard Safety (`INV-WF-12`)

- **Zero `EventSource`**: `0` occurrences across the entire `static/` tree. Live run monitoring (`workflow_studio.js:959-1111`) uses `PBWorkbench.apiFetch` + `Accept: text/event-stream` + `Last-Event-ID` + `ReadableStream` UTF-8 decoder with abort controller and bounded exponential backoff (`MAX_SSE_RECONNECTS = 4`).
- **Zero `?token=` in SSE or `<img>`**: `0` `?token=` / `&token=` / `?access_token=` / `?api_key=` in `workflow_canvas.js`, `workflow_inspector.js`, `workflow_studio.js`, `persona_nav.js`, `theme_boot.js`, and `app.js`. `workbench_bridge.js:133-152` actively strips `?token=` in `apiFetch()` (see `L-03` for `access_token`/`api_key` and backend non-SSE GET endpoints). Live E2E confirmed `artifact_img_has_query_token: false`.
- **Authenticated `Blob` URL Lifecycle**:
  - `workflow_studio.js:673-704` (`fetchArtifactBlobRecord`) fetches `/workflows/artifacts/{id}?project_id=...` via `PBWorkbench.apiFetch` (Bearer/HttpOnly cookie headers), creates a `blob:` URL, tracks it in `activeBlobUrls`, and caches it in `artifactBlobCache`.
  - `workflow_inspector.js:1223-1253` creates a `blob:` URL, strictly verifies `objectUrl.startsWith('blob:')`, registers it in `_containerBlobUrls` (`WeakMap`), and sets `img.src = objectUrl`.
  - Cleanup via `revokeAllArtifactBlobs()` (`workflow_studio.js:652-671`) and `cleanupInspectorObjectUrls()` (`workflow_inspector.js:131-145`) runs on re-render, run switch/clear, workflow switch/new draft, project switch, and `beforeunload`. Minor duplicate-objectURL & tab-switch improvements noted in **`L-02`**.
- **Clipboard API Safety**: `0` `navigator.clipboard.writeText` calls in `workflow_canvas.js`, `workflow_inspector.js`, `workflow_studio.js`, `persona_nav.js`, and `theme_boot.js`. `workflow_inspector.js:153-190` and `workflow_studio.js:637-646` route through `PBWorkbench.copyText` (`app.js:16-53`), which guards `navigator.clipboard.writeText` with `window.isSecureContext` and falls back to an off-screen `<textarea>` + `document.execCommand('copy')` inside `<dialog[open]>` for HTTP LAN origins (note out-of-scope `onboarding_hub.js` in **`L-05`**).
- **One-Time Token Storage**: `workflow_studio.js` never writes `pb_enr_*`, `pb_cli_*`, `pb_tok_*`, or `pblease.v1.*` to `localStorage`, `sessionStorage`, or `console.*`.

### 3.4 Frontend-Backend RBAC Parity (`INV-WF-05`)

| Role (`role_preset`) | `persona_nav.js` Sidebar (`btnTabWorkflows`) | `app.js` Route `/app/workflows` (`canAccessRoute`) | `default_roles_seed.json` Caps | Backend Mutating Workflow API (`POST/PUT/DELETE`, `run`, `kill`) | Backend Client / Approval Mgmt (`approve/revoke/policy`, `decide`) | Backend Read API (`GET /workflows*`, `/runs`, `/artifacts`, `/audit-logs`) |
|---|---|---|---|---|---|---|
| `admin` | Visible (core) | Allowed | All 4 `workflow:*` | `200/201/202` (all projects) | `200/201` (all projects) | `200` (all projects) |
| `pm` | Visible (core) | Allowed | All 4 `workflow:*` | `200/201/202` (scoped) | `200/201` (scoped `strict_subset=True`) | `200` (scoped) |
| `tech_lead` | Visible (core) | Allowed | `design`, `run` | `200/201/202` (scoped) | **`403`** | `200` (scoped) |
| `ba` | Visible (core) | Allowed | `design`, `run` | `200/201/202` (scoped) | **`403`** | `200` (scoped) |
| `qc` | Visible (core) | Allowed | `design`, `run` | `200/201/202` (scoped) | **`403`** | `200` (scoped) |
| `developer` | **Hidden** | **Blocked → Redirect** | None | **`403`** (`_require_wf_designer/runner`) | **`403`** | `200` (scoped read-only; see `L-04`) |
| `dev_fe` | **Hidden** | **Blocked → Redirect** | None | **`403`** (verified live Flow B) | **`403`** | `200` (scoped read-only; see `L-04`) |
| `dev_be` | **Hidden** | **Blocked → Redirect** | None | **`403`** | **`403`** | `200` (scoped read-only; see `L-04`) |
| `trainee` | **Hidden** | **Blocked → Redirect** | None | **`403`** | **`403`** | `200` (scoped read-only; see `L-04`) |
| `auditor` | **Hidden** | **Blocked → Redirect** | None | **`403`** | **`403`** | `200` (scoped audit/read-only; see `L-04`) |
| `client` (`portal:only`) | **Hidden** | **Blocked → `/app/portal`** | None (`portal:only`) | **`403`** (`api.py` + `workflows.py`) | **`403`** | **`403`** (`client_portal_blocked`) |

All `14` test functions in `tests/test_wf_studio_airgap.py` (`40` parametrized cases) cover zero-CDN, inline script/handler bans, CSP strictness, artifact Blob URL handling, and RBAC `403` enforcement across `dev_fe`, `developer`, `auditor`, and `client`. All `nginx-ges.conf` blocks (`/workflows/` `L225-256`, `= /ws/clients/connect` `L259-288`, `/` `L291-310`) strip all 9 spoofable identity headers and log with `ges_no_query` on workflow/WS routes.

---

## 4. OWASP Top 10 (2021) Summary

| Category | Status | Audit Evidence |
|---|---|---|
| **A01: Broken Access Control** | **PASS** | Frontend hides/redirects 6 denied roles; backend enforces `_ROLE_RANK` + capability + `role_preset` + `is_project_allowed` + `portal:only` block regardless of UI state (`L-04` minor hardening). |
| **A02: Cryptographic Failures** | **PASS** | Phase 2 HMAC lease / SHA-256 token controls intact; no secrets stored in browser Web Storage or URL query params. Pilot TLS note remains (`I-04`). |
| **A03: Injection (XSS / Template / CSS)** | **PASS** | Strict `esc()` + `textContent`, zero `eval`/`Function`, zero inline `<script>`/`on*=`, CSP `script-src 'self'`, `0` CSS `expression()`/`url()` (`L-01` defense-in-depth). |
| **A04: Insecure Design** | **PASS** | High-risk non-idempotent `retry_max` locked in Inspector (`workflow_inspector.js:2127-2165`); enrollment tokens minted one-time only; immutable version republish workflow. |
| **A05: Security Misconfiguration** | **PASS** | Strict Zero-CDN CSP across both modes, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Cache-Control: no-cache` on static JS/CSS/HTML. CORS pin recommendation (`L-05`). |
| **A06: Vulnerable/Outdated Components** | **PASS** | Zero external CDN dependencies; `dompurify.min.js` (minimal strict allowlist), `vis-network.min.js`, and `airgap-icons.css` are vendored locally in `static/vendor/`. |
| **A07: Identification & Auth Failures** | **PASS** | Bearer/HttpOnly cookie auth via `PBWorkbench.apiFetch`; zero `EventSource` or `?token=` in Phase 3 UI (`L-03` carry-over on non-SSE GETs). |
| **A08: Software & Data Integrity** | **PASS** | Zero third-party runtime CDN scripts (eliminates CDN supply-chain hijacking); same-origin static ESM imports only. |
| **A09: Security Logging & Monitoring** | **PASS** | Backend records capability denials and append-only `workflow_audit_logs`; Nginx `ges_no_query` suppresses query strings; `dlp.py` now covers workflow tokens (`I-01`). |
| **A10: SSRF** | **PASS** | Zero external fetches triggered by Workflow Studio UI (`connect-src 'self' ws: wss:`, zero external `<img>`/`<link>`/`<script>`). |

---

## 5. Detailed Findings & Remediation Recommendations

### Critical / High / Medium Severity
- **None (`0 Critical`, `0 High`, `0 Medium`).**

### Low Severity (5)

| ID | File & Lines | Finding | Recommended Fix |
|---|---|---|---|
| **L-01** | [workflow_studio.js:2000, 2008](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L2000-L2008) *(minor: `L2108, L2215`)* | `renderPaletteCardHtml()` interpolates `availability` directly into `title="..."` without `esc()` (`toLowerCase()` does not neutralize `"`, `<`, or `>`). Not currently exploitable because `client_registry.py:1310, 1364, 1395-1402` emits strictly `"online" \| "paused" \| "offline"` and CSP enforces `script-src 'self'`, but it is a defense-in-depth HTML-attribute escaping gap. Similarly, `is-${esc(f.level)}` (`L2108`) and `is-${esc(lvl)}` (`L2215`) escape HTML quotes but do not restrict CSS class tokens to an allowlist. | Allowlist `availability` (`online\|paused\|offline`) AND wrap with `esc(availability)`. Allowlist log levels to `info\|warning\|error\|success\|debug` before interpolating into CSS class names. |
| **L-02** | [workflow_studio.js:652-704, 2140-2141](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L652-L704), [workflow_inspector.js:1215-1260](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_inspector.js#L1215-L1260) | (a) `fetchArtifactBlobRecord()` creates and caches `blobUrl`, yet `onLoadArtifactBlob` returns `rec.blob`, causing `workflow_inspector.js:1238` to allocate a duplicate `URL.createObjectURL(blobObj)`. (b) Repeated clicks on `"Tải lại ảnh chụp"` overwrite `previewHost.innerHTML = ''` without revoking the previous URL until next `renderNodeInspector()` or `cleanupInspectorObjectUrls()`. (c) `workflow_studio.js` revokes Blobs on run/workflow/project switch and `beforeunload`, but not when switching away to another SPA tab or on logout (`onUnauthorized`). | Return `rec.blobUrl` directly (or revoke the Inspector-local URL immediately on `"Tải lại"` click before creating the replacement), call `revokeAllArtifactBlobs()` when `#workflowStudioTab` deactivates / session clears, and strip path separators client-side on `dlLink.download`. |
| **L-03** | [workbench_bridge.js:133-152](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workbench_bridge.js#L133-L152), [api.py:1272-1294](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L1272-L1294), [auth.py:713](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/auth.py#L713) | Carry-over from Phase 2 `L-02`: `stripTokenQueryParam()` strips `?token=` only (not `access_token` or `api_key`), and non-SSE workflow REST GET routes (e.g., `GET /workflows/artifacts/{id}`, `GET /workflows/runs`, `GET /workflows/audit-logs`) still inherit `auth.py:713` query-param token fallback. (The Phase 3 UI itself sends zero query tokens.) | Strip `token`, `access_token`, and `api_key` in `stripTokenQueryParam()`, and reject all three query-token parameters across every `/workflows/*` route in `api.py`. |
| **L-04** | [workflow_studio.js:325-330](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/workflow_studio.js#L325-L330), [app.js:2899-2903](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/app.js#L2899-L2903), [routes/workflows.py:581-590](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L581-L590) | (a) `app.js` checks `denyPersonas` against `active_persona`/`primary_persona` without also checking `role_preset`. (b) `workflow_studio.js:326-329` checks `hasCap('workflow:design')` without intersecting `DESIGNER_PRESETS.has(preset)` when `caps.length > 0` (backend strictly denies regardless). (c) `_require_wf_viewer` permits same-project `developer`/`dev_fe`/`dev_be`/`trainee`/`auditor` to call read-only `GET /workflows*` and `GET /workflows/artifacts/{id}` directly via API even though UI hides `/app/workflows` (aligned with Spec §1.4, though screenshots may hold sensitive UAT content). | Include `role_preset` in `app.js` `denyPersonas` check and intersect preset allowlists in `workflow_studio.js:resolvePermissions()`. Optionally gate `GET /workflows/artifacts/{id}` by `workflow:run`/`workflow:design`/`audit:read*` if UAT screenshots require tighter least-privilege. |
| **L-05** | [onboarding_hub.js:865-866](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/onboarding_hub.js#L865-L866), [api.py:286-295](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L286-L295) | (a) Out-of-scope legacy `onboarding_hub.js:866` calls `navigator.clipboard.writeText` without checking `window.isSecureContext` (wrapped in `try/catch`; Phase 3 workflow modules have zero raw calls). (b) `_resolve_cors_origins()` defaults to `["*"]` when `PB_CORS_ALLOW_ORIGINS` is unset (`allow_credentials` is safely `False` when `"*"` is present). | Route `onboarding_hub.js` copy through `PBWorkbench.copyText`, and explicitly set `PB_CORS_ALLOW_ORIGINS` to the pilot LAN origin (e.g., `http://192.168.80.70:8090`) in `dedicated_project` `.env.ges`. |

### Informational Notes (5)

- **`I-01` — Phase 2 Medium Follow-Ups (`M-01`, `M-02`, `M-03`) Verified Remediated**:
  - `M-01`: [dlp.py:77-85, 131](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/dlp.py#L77-L85) now matches `pb_cli_`, `pb_enr_`, and `workflow-lease-token` (`pblease.v1.*`) and includes `workflow-lease-token` in `BLOCKING_SECRET_RULES`.
  - `M-02`: [dag_engine.py:2556-2567](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L2556-L2567) now enforces `eff_two_person = bool(base_two_person or req_summary.get("require_two_person"))`.
  - `M-03`: [schema.py:183, 962](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py#L183) now checks `$recursiveRef` alongside `$ref` and `$dynamicRef`.
- **`I-02` — Inline `<style>` in `index.html`**: `index.html:14-268` retains `<style id="fixPermShellStyles">`, matching the exact `INV-WF-12` CSP contract (`style-src 'self' 'unsafe-inline';`). Extracting it to an external stylesheet later would allow tightening `style-src` to `'self'` as well.
- **`I-03` — Artifact MIME Defense-in-Depth**: Backend `artifacts.py` rejects SVG/HTML and validates image magic bytes; additionally checking `blobObj.type.startsWith('image/') && blobObj.type !== 'image/svg+xml'` before mounting `<img src="blob:...">` in `workflow_inspector.js:1247-1253` hardens against unexpected response types.
- **`I-04` — Pilot Cleartext HTTP/WS**: Pilot `http://192.168.80.70:8090` operates over LAN CIDR `192.168.80.0/24` (plaintext HTTP/WS); enable the Nginx TLS block with an internal LAN CA before production GA (per Phase 2 `L-04`).
- **`I-05` — Enrollment Modal DOM Clearing**: `openEnrollTokenModal()` (`workflow_studio.js:2923-2935`) escapes `minted.enrollment_token` and `cliCmd` via `esc()` and never persists them to Web Storage or `console.*`. Clearing `dlg.innerHTML = ''` inside `closeActiveDialog()` (`L2770-2775`) removes the one-time token from the hidden `<dialog>` DOM immediately after closing.

---

## 6. Sign-Off Signature

- **Audit Bundle SHA-256**: `10be948546fb92b34dc14d4a92a667135ce9d926ca7805ba69b4bac80a5acf8f`
  *(computed across the 11 sorted primary audited files listed in Section 1)*
- **Verdict**: **`APPROVED`**
- **Release Approved (Phase 3 Gate 4)**: **`YES`**
- **Non-Blocking Follow-Up Hardening Tickets**: `L-01` (`esc(availability)` + log-level allowlist), `L-02` (single Blob URL lifecycle + tab-switch revoke), `L-03` (extend `?access_token=`/`?api_key=` stripping and non-SSE `/workflows/*` query-token rejection), `L-04` (`role_preset` parity + artifact read least-privilege review), `L-05` (`onboarding_hub.js` clipboard guard + pin `PB_CORS_ALLOW_ORIGINS`).
