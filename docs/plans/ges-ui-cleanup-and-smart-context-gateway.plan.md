# Execution Plan: GES UI Cleanup & Smart Context Distillation Gateway

- **Feature ID:** `ges-ui-cleanup-and-smart-context-gateway`
- **Spec:** [ges-ui-cleanup-and-smart-context-gateway.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-ui-cleanup-and-smart-context-gateway.spec.md)
- **Master To-Do:** [ges-ui-cleanup-and-smart-context-gateway.todo.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-ui-cleanup-and-smart-context-gateway.todo.md)
- **Branch:** `develop-ges`
- **Execution Mode:** `HYBRID_OPENCODE` (4-worker parallel pool + `$0.00` `lan/qwen4-coding` for bounded pure builds; `gemini-4-neon` for complex monolith files; `gemini-4-helium` for verification suite; `gemini-4-carbon` **Rule 1 locked** for security audit & sign-off).

---

## 1. Parallel Wave DAG & Strictly Disjoint File Ownership

```mermaid
flowchart LR
    S01["S-01: Spec & Plan<br/>(DONE)"]
    S02["S-02: context_distiller.py<br/>(lan/qwen4-coding)"]
    S03["S-03: schema + config + .env<br/>(lan/qwen4-coding)"]
    S04["S-04: app.js redirects & physics<br/>(gemini-4-neon)"]
    S05["S-05: style.css + graph_builder.css<br/>(lan/qwen4-coding)"]
    S06["S-06: persona_nav + index + links<br/>(lan/qwen4-coding)"]
    S07["S-07: proxy + gateway_v1 + admin_gateway<br/>(gemini-4-neon)"]
    S08["S-08: admin_gateway_console.js<br/>(lan/qwen4-coding)"]
    S09["S-09: Tests & Regression Suite<br/>(gemini-4-helium)"]
    S10["S-10: 5-Axis Review & Security Audit<br/>(gemini-4-carbon)"]

    S01 --> S02
    S01 --> S03
    S01 --> S04
    S01 --> S05
    S01 --> S06
    S02 --> S07
    S03 --> S07
    S03 --> S08
    S04 --> S09
    S05 --> S09
    S06 --> S09
    S07 --> S09
    S08 --> S09
    S09 --> S10
```

### Disjoint File-Ownership Matrix (ZERO Overlap Across All Tasks)

| Task | Wave | Role / Channel & Model | Depends On | Strictly Owned Files |
| --- | --- | --- | --- | --- |
| `S-01` | 0 | `spec-engineer` (Completed) | — | `docs/specs/ges-ui-cleanup-and-smart-context-gateway.spec.md`, `docs/plans/ges-ui-cleanup-and-smart-context-gateway.plan.md`, `docs/plans/ges-ui-cleanup-and-smart-context-gateway.todo.md` |
| `S-02` | 1 | `builder` — Channel C `opencode-dispatch` (`lan/qwen4-coding`, `$0.00`, failover `deepseek-v4.1-flash`) | `S-01` | `src/projectbrain/gateway/context_distiller.py` *(new)* |
| `S-03` | 1 | `builder` — Channel C `opencode-dispatch` (`lan/qwen4-coding`, `$0.00`) | `S-01` | `src/projectbrain/gateway/schema.py`, `src/projectbrain/gateway/config.py`, `deploy/ges/.env.ges.example` |
| `S-04` | 1 | `builder` — Channel B `invoke_subagent(Model="pro")` (`gemini-4-neon`, 10k-line monolith safety) | `S-01` | `src/projectbrain/server/static/app.js` |
| `S-05` | 1 | `builder` — Channel C `opencode-dispatch` (`lan/qwen4-coding`, `$0.00`) | `S-01` | `src/projectbrain/server/static/style.css`, `src/projectbrain/server/static/modules/graph_builder.css` |
| `S-06` | 1 | `builder` — Channel C `opencode-dispatch` (`lan/qwen4-coding`, `$0.00`) | `S-01` | `src/projectbrain/server/static/index.html`, `src/projectbrain/server/static/modules/persona_nav.js`, `src/projectbrain/server/static/modules/pm_copilot.js`, `src/projectbrain/server/static/modules/help_guide.js` |
| `S-07` | 2 | `builder` — Channel B `invoke_subagent(Model="pro")` (`gemini-4-neon`, DLP/ACL integration boundary) | `S-02`, `S-03` | `src/projectbrain/gateway/proxy.py`, `src/projectbrain/server/routes/gateway_v1.py`, `src/projectbrain/server/routes/admin_gateway.py` |
| `S-08` | 2 | `builder` — Channel C `opencode-dispatch` (`lan/qwen4-coding`, `$0.00`) | `S-03` | `src/projectbrain/server/static/modules/admin_gateway_console.js` |
| `S-09` | 3 | `test-engineer` — Channel B `invoke_subagent(Model="inherit")` (`gemini-4-helium`) | `S-04`–`S-08` | `tests/test_ges_context_distiller.py` *(new)*, `tests/test_ges_ui_cleanup.py` *(new)*, `docs/reports/ui_cleanup_smart_context_test_report.json` |
| `S-10` | 4 | `security-auditor` & reviewer — Channel B `invoke_subagent(Model="pro")` (**`gemini-4-carbon`**, Rule 1 locked) | `S-09` | `docs/reviews/ui_cleanup_smart_context_review_signoff.md`, `docs/security/ui_cleanup_smart_context_security_audit.md` |

> **Why `S-04` and `S-07` run on `gemini-4-neon`:** `app.js` is 10,145 lines with strict verbatim assertions from `tests/test_iam_consolidation.py` plus vis.Network stabilization semantics; `proxy.py` + `gateway_v1.py` + `admin_gateway.py` enforce the `INV-CTX-03` DLP-before-distill and `INV-CTX-06` ACL/header-stripping security boundaries. `S-02`, `S-03`, `S-05`, `S-06`, and `S-08` are cleanly bounded, disjoint slices ideal for the `$0.00` `lan/qwen4-coding` OpenCode pool.

---

## 2. Task Execution Details & Verification Gates

### Wave 1 — Parallel Core Builds (5 Concurrent Disjoint Slices)

#### `S-02`: `src/projectbrain/gateway/context_distiller.py`
- **Deliverables:**
  - `DistillationResult` frozen dataclass, `PROFILE_TARGET_TOKENS` (`off`: `None`, `balanced`: `24000`, `weak_local`: `12000`, `custom`: clamped `4000..60000`), `normalize_profile()` (accepts `low_vram` -> `weak_local`).
  - `distillation_headers(result)` emitting the 7 non-sensitive `X-PB-Context-*` headers (`true|false`, profile, tokens before/after, saved_pct, deduped_tools, enriched).
  - Stage 0 noise stripping: ANSI/OSC escape removal, `\r` progress overwrite collapse, `>= 3` consecutive duplicate line collapse, stale `<think>...</think>` & `reasoning_content` removal on non-tail assistant turns, `>= 4` blank-line collapse. Handles both string and OpenAI multi-part `content` lists.
  - Stage 1 duplicate tool/file read dedup: correlate `tool_call_id` -> `assistant.tool_calls[]` `(name, canonical_args)` (fallback: `(msg.name, sha256(normalized_content))` for repeated `git diff`/`grep` outputs). Keep ONLY latest occurrence verbatim; collapse earlier duplicates to `[Project-Brain distilled: superseded by newer tool output at turn #N]` while preserving `role=="tool"` & `tool_call_id`.
  - Stage 2 query-aware relevance pruning (triggered iff `current_tokens > target_input_tokens`): reuse `context_compactor._find_anchors(msgs, keep_tail=4)` + union-find pairing; fold Vietnamese diacritics + extract code symbols/filenames from latest user query + initial goal; retain `±3` line windows around matches in large tool outputs/old middle turns; collapse non-matching middle outputs safely without dropping `tool_calls` declarations or `tool_call_id` responses.
  - Stage 3 optional enrichment hook: invoke `enrich_fn(query, max_tokens)` only when `auto_enrich_kb=True`, cap `<= min(enrich_max_tokens, 2500)` and respect remaining headroom below `target_input_tokens`, wrap in `<pb_gateway_context ...>...</pb_gateway_context>`, insert safely into system context, fail open on exception.
  - Never mutate caller `payload` (`copy.deepcopy` only when mutating).
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/gateway/context_distiller.py`

#### `S-03`: `gateway/schema.py`, `gateway/config.py`, `deploy/ges/.env.ges.example`
- **Deliverables:**
  - `schema.py`: append 5 dual-dialect (`TEXT`/`INTEGER`) columns for `gateway_audit_logs` to `GATEWAY_EXTRA_COLUMNS`: `context_profile`, `context_tokens_before`, `context_tokens_after`, `context_deduped_tools`, `context_enriched`.
  - `config.py`: add `smart_context_profile: str = "off"`, `smart_context_target_tokens: int = 12000`, `smart_context_auto_enrich: bool = False`, `smart_context_enrich_max_tokens: int = 1500` to `GatewaySettings`, `GW_SETTING_KEYS`, `_KEY_TO_ENV_VAR` (`PB_GATEWAY_SMART_CONTEXT_PROFILE`, `PB_GATEWAY_SMART_CONTEXT_TARGET_TOKENS`, `PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH`, `PB_GATEWAY_SMART_CONTEXT_ENRICH_MAX_TOKENS`), `_settings_to_dict`, `get_gateway_settings`, `update_gateway_settings` (strict validation: profile enum with `low_vram` -> `weak_local`, target `4000..60000`, enrich_max `250..2500`, `403 odc_locked` when env-pinned). Export `get_locked_setting_fields() -> List[str]`.
  - `deploy/ges/.env.ges.example`: document the 4 `PB_GATEWAY_SMART_CONTEXT_*` env vars (commented example for `weak_local` / `balanced` on low-VRAM ODC machines, default guidance `off`).
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/gateway/schema.py src/projectbrain/gateway/config.py`

#### `S-04`: `src/projectbrain/server/static/app.js`
- **Deliverables:**
  - **Preserve verbatim:** `'/app/iam': '/app/settings/iam'`, `'/app/auth': '/app/settings/iam'`, `navigateTo(\`/app/pm/team`, `replace: true`, `isLegacyIamRedirect` (`tests/test_iam_consolidation.py`).
  - Mark `/app/platform/mcp`, `/app/settings/ai`, `/app/platform/plugins` in `ROUTES` with `hiddenFromNav: true, redirectTo: ...` and implement client-side `replaceState` redirects in `renderRoute()` / navigation handler:
    - `/app/platform/mcp` (+ `/app/mcp`) -> `/app/onboarding` (role-checked fallback if `auditor`).
    - `/app/settings/ai` (+ `/app/settings`, `/app/ai`) -> `/app/admin/gateway` if `admin`, else role-permitted default home (`getDefaultHomePath(currentAccount)`).
    - `/app/platform/plugins` (+ `/app/platform`, `/app/plugins`) -> `/app/overview` (role-checked fallback).
    - Update `DOMAINS.platform.defaultPath` -> `/app/qa/workbench`, `DOMAINS.settings.defaultPath` -> `/app/settings/profile`, and `DOMAIN_DEFAULT_ROUTE` accordingly.
    - Remove `action:ai-settings-modal` from `getCommandPaletteItems()` and clean retired entries from `ROUTE_VI_KEYWORDS`.
    - Clean dead `#authAdminTab` handler references (`authPolicyForm`, `authAccountForm`, `loadAuthAdminView`) and null-safe `#btnTabPlugins .nav-badge` lookups.
  - **Zero Graph Physics & Animations:**
    - `let cgPhysicsEnabled = false;`
    - `buildCodeGraphVisOptions(physicsEnabled = false, stabilizationIterations = 60)` using `stabilization: { enabled: true, iterations: 60, updateInterval: 60, fit: true }`.
    - In `renderCodeGraph()` AND `applyIncrementalPreview()`: settle silently once with physics enabled for layout only, immediately disable physics inside `stabilizationIterationsDone` (`cgPhysicsEnabled = false; syncGraphPhysicsButton(); cgNetwork.setOptions({ physics: { enabled: false } });`) — with a safe guard for `<= 1` node — and never auto-enable live physics in `applyIncrementalPreview()`.
    - Set `animation: false` on ALL `cgNetwork.fit(...)`, `cgNetwork.moveTo(...)`, and any `focus(...)` calls.
- **Verify:** `node --check src/projectbrain/server/static/app.js`

#### `S-05`: `style.css` & `modules/graph_builder.css`
- **Deliverables:**
  - `style.css`: remove `animation: fadeIn 180ms ease-out;` + `@keyframes fadeIn`, `animation: pcopStreamPulse ...` + `@keyframes pcopStreamPulse`, `animation: pcopCursorBlink ...` + `@keyframes pcopCursorBlink`, `animation: ges-live-pulse ...` + `@keyframes ges-live-pulse` (and clean redundant reduced-motion override for `.ges-live-pulse-dot`). Add clean Swiss-minimalist styles for `.ges-nav-section-header` (and collapsed-sidebar hiding rule `.dashboard-container.sidebar-collapsed .ges-nav-section-header { display: none; }`).
  - `graph_builder.css`: remove `animation: gbPulse 1.6s ease-out infinite;` + `@keyframes gbPulse`.
  - Do NOT touch `vendor/airgap-icons.css` (keeps `.fa-spin` / `pb-fa-spin` intact).
- **Verify:** static brace-balance + grep check confirming zero `gbPulse`, `ges-live-pulse`, `pcopStreamPulse`, `pcopCursorBlink`, `fadeIn` remain.

#### `S-06`: `index.html`, `modules/persona_nav.js`, `modules/pm_copilot.js`, `modules/help_guide.js`
- **Deliverables:**
  - `index.html`: remove `#btnTabMcp`, `#btnTabAiSettings`, `#btnTabPlugins`, `#btnTabMemories`, `#btnTabSearch`, `#btnTabV3` from `#gesHiddenNavPool`, remove dead `#authAdminTab` section, update `#gesMoreNavToggle` label (`Mở rộng / Chưa dùng tới` / `More (Unused)` localized by `persona_nav.js`), repoint `/app/settings/ai` links (lines 232, 926, 1098, 2826) cleanly to `/app/admin/gateway`. Ensure zero `btnTabAuth`, `Identity RBAC (cũ)`.
  - `persona_nav.js`: reorganize navigation into the 3 labeled primary sections (`Knowledge Base`, `Automation`, `Local AI Gateway & IAM`) inside `#gesCoreNavList` (auto-hiding empty section headers!) + collapsed secondary drawer `#gesMoreNavWrap` (`aria-expanded="false"` default, `localStorage` persistence `pb_nav_more_expanded`, auto-expand only when active URL resides inside it, hidden for `client`/`trainee`/`auditor`). Place all 9 secondary items (`btnTabCompare`, `btnTabClientPortal`, `btnTabPmReleaseHub`, `btnTabBaWorkspace`, `btnTabBaRtm`, `btnTabBaSpecStudio`, `btnTabQcUat`, `btnTabQcWorkbench`, `btnTabQcRca`) in the collapsed drawer. Preserve exact RBAC rules for all 10 roles + `client` and keep `/app/settings/iam` absent from `persona_nav.js`.
  - `pm_copilot.js`: repoint `renderAiSettingsLinkHtml()` from `/app/settings/ai` to `/app/admin/gateway` (admin only, clean label `AI Gateway`).
  - `help_guide.js`: repoint `/app/settings/ai` (L384, L389, L411, L413) to `/app/admin/gateway` and `/app/platform/plugins` (L444) to `/app/overview`; keep `/app/pm/team` intact (`test_iam_consolidation.py`).
- **Verify:** `node --check src/projectbrain/server/static/modules/persona_nav.js src/projectbrain/server/static/modules/pm_copilot.js src/projectbrain/server/static/modules/help_guide.js`

---

### Wave 2 — Integration & Admin Console UI (2 Parallel Disjoint Slices)

#### `S-07`: `gateway/proxy.py`, `server/routes/gateway_v1.py`, `server/routes/admin_gateway.py`
- **Depends on:** `S-02`, `S-03`
- **Deliverables:**
  - `routes/gateway_v1.py`: extract `X-PB-Smart-Context` header cleanly on `POST /v1/chat/completions` (strictly lowercased allowlist: `enrich`, `off`, `no-enrich`), pass as `smart_context_header` keyword arg to `handle_chat_completions_json()` and `stream_chat_completions()`. Never forward upstream (`_sanitize_request_headers` already strips `x-pb-*`).
  - `gateway/proxy.py`:
    - Add `_build_kb_enrichment_fn(identity, settings, custom_patterns)` enforcing `INV-CTX-06` (`portal:only`/`client`/`auditor`/no-project/missing-read-cap blocked; `discover_relevant_documents` ACL + optional fast CodeGraph lookup; `dlp.mask_text` sanitization; 250ms thread timeout; fail-open).
    - Add `_apply_smart_context_distillation(...)` running **strictly AFTER `_run_dlp_preflight` and BEFORE `_apply_context_compaction`** in both `_handle_chat_json_impl` and `stream_chat_completions`.
    - Merge `distillation_headers(distill_result)` into `response_headers` (sent before first byte for SSE).
    - Extend `write_audit()` `INSERT INTO gateway_audit_logs` with the 5 new telemetry columns (`context_profile`, `context_tokens_before`, `context_tokens_after`, `context_deduped_tools`, `context_enriched`).
  - `server/routes/admin_gateway.py`:
    - Extend `_serialize_settings()` with the 4 `smart_context_*` fields.
    - Add `_compute_smart_context_stats(window_days=7)` SQLite+PG portable aggregate query over `gateway_audit_logs` (`COUNT(*)`, `SUM(...)`, `avg_saved_pct`, `deduped_tools_total`, `enriched_requests`).
    - Return `locked_fields` (from `get_locked_setting_fields()`) and `smart_context_stats` on both `GET /admin/gateway/settings` and `PUT /admin/gateway/settings`.
    - Expose the 5 telemetry columns in `_format_audit_row()`.
- **Verify:** `.venv/bin/python -m py_compile src/projectbrain/gateway/proxy.py src/projectbrain/server/routes/gateway_v1.py src/projectbrain/server/routes/admin_gateway.py`

#### `S-08`: `src/projectbrain/server/static/modules/admin_gateway_console.js`
- **Depends on:** `S-03` *(uses exact JSON contract in Spec §4.4)*
- **Deliverables:**
  - Add bilingual VI/EN keys in `GF_I18N` for Smart Context Filter card, profile labels (`off`, `balanced`, `weak_local`, `custom`), target tokens, auto-enrich, enrich max tokens, and 4 KPI metrics.
  - Extend `settingsToDraft()`, `settingsPayloadFromDraft()`, `handleFormInput`/`handleFormChange`, and `renderSettingsPanel()` to render:
    1. **Smart Context Filter KPI Strip** (`avg_saved_pct`, `tokens_saved_total`, `deduped_tools_total`, `enriched_requests`, `distilled_requests`).
    2. **Smart Context Filter Control Card** (Profile dropdown, Target Input Tokens `4000..60000`, Auto-Enrich KB checkbox, Enrich Max Tokens `250..2500`, env-lock badges via existing `lockBadgeHtml()`).
  - Add scoped `.ges-gw-*` CSS rules inside the module's `STYLE_ID` style injector (zero overlap with `style.css`!).
  - Strict `escapeHTML()`, zero inline event handlers, zero external CDN URLs.
- **Verify:** `node --check src/projectbrain/server/static/modules/admin_gateway_console.js`

---

### Wave 3 — Automated Testing & Regression Gate

#### `S-09`: `tests/test_ges_context_distiller.py` & `tests/test_ges_ui_cleanup.py`
- **Depends on:** `S-04`, `S-05`, `S-06`, `S-07`, `S-08`
- **Deliverables:**
  - `tests/test_ges_context_distiller.py`:
    - Unit tests for Stages 0–3: ANSI/CR/duplicate-lines/`<think>` stripping; duplicate tool dedup keeping latest verbatim; query-aware `±3` line windowing (EN + Vietnamese folded tokens + code symbols); `low_vram` -> `weak_local` normalization; budget clamping `4000..60000`; non-mutation; `INV-CTX-01` tool-call pairing verifier on complex multi-call conversations; Stage 0–2 CPU latency check (`<= 50ms` median on 60k-char fixture).
    - Proxy integration tests (using `MockLMStudioServer` / `ges_helpers.py`): DLP blocks raw secret inside an old duplicate tool message **before** distillation drops it (`INV-CTX-03`); `X-PB-Context-*` headers emitted on BOTH JSON and SSE streaming responses; `gateway_audit_logs` records all 5 telemetry columns; `context_compactor` still caps hard ceiling after distillation.
    - Stage 3 enrichment security tests: default off; `auto_enrich_kb=True` / `X-PB-Smart-Context: enrich` injects DLP-masked ACL-authorized snippets only; `portal:only`/`client`/`auditor`/no-project/missing-cap blocked; 250ms timeout & exception fail-open; `X-PB-Smart-Context` stripped before upstream; env-pin `PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH=false` blocks header opt-in.
    - Admin settings API tests: `GET/PUT /admin/gateway/settings` returns `locked_fields` + `smart_context_stats`; `403 odc_locked` when env-pinned; `400 invalid_setting` on bad profile/out-of-range integers.
  - `tests/test_ges_ui_cleanup.py`:
    - Static & DOM contract tests verifying retired IDs removed from `index.html` & `persona_nav.js`, `#gesMoreNavWrap` defaults `aria-expanded="false"` with `pb_nav_more_expanded`, 3 core groups + 9 secondary links present, `cgPhysicsEnabled = false` + `animation: false` in `app.js`, decorative keyframes removed from `style.css` & `graph_builder.css` while `pb-fa-spin` stays in `vendor/airgap-icons.css`, zero CDN URLs and zero inline handlers across modified JS/CSS modules, `node --check` passes for all touched JS files.
  - Run full regression pytest batch:
    - `tests/test_ui_routing.py`
    - `tests/test_iam_consolidation.py`
    - `tests/test_ges_context_compactor.py`
    - `tests/test_ges_gateway_proxy.py`
    - `tests/test_ges_airgap_dlp_audit.py`
    - `tests/test_ges_ui_graph_builder.py`
    - `tests/test_ges_live_sessions_queue.py`
    - `tests/test_ges_context_distiller.py`
    - `tests/test_ges_ui_cleanup.py`
  - Write `docs/reports/ui_cleanup_smart_context_test_report.json`.

---

### Wave 4 — 5-Axis Code Review & Rule 1 Security Audit

#### `S-10`: Review & Security Sign-Off (`gemini-4-carbon`)
- **Depends on:** `S-09`
- **Deliverables:**
  - `docs/reviews/ui_cleanup_smart_context_review_signoff.md` (5-axis review: correctness, architecture, performance, maintainability, UX/a11y).
  - `docs/security/ui_cleanup_smart_context_security_audit.md` (OWASP/DLP/ACL/header-stripping/env-lock/XSS/CSP audit across `INV-CLEAN-01..04` and `INV-CTX-01..07`).

---

## 3. Dispatch Commands Reference (`HYBRID_OPENCODE`)

- Local `$0.00` OpenCode build workers (no `--reasoning-effort` for `lan/qwen4-coding`):
  ```bash
  python3 ~/.gemini/tools/orchestrator/client.py opencode-dispatch \
    --task <ID> --agent builder --model lan/qwen4-coding \
    --workspace /home/andrew/Documents/local-device/Project-Brain --sync --prompt "<BOUNDED_PROMPT>"
  ```
- Failover if LAN unavailable: `opencode-go/deepseek-v4.1-flash` (or `opencode-go/gpt-5.6-luna` during DeepSeek 2x UTC peak).
- AGY subagents:
  - `S-04`, `S-07` -> `invoke_subagent(Model="pro")` (`gemini-4-neon`)
  - `S-09` -> `invoke_subagent(Model="inherit")` (`gemini-4-helium`)
  - `S-10` -> `invoke_subagent(Model="pro")` (`gemini-4-carbon`, Rule 1 Security Lock)
