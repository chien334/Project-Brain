# Technical Specification: GES UI Cleanup, Zero-Animation Polish & Smart Context Distillation Gateway

- **Feature ID:** `ges-ui-cleanup-and-smart-context-gateway`
- **Branch:** `develop-ges`
- **Repository:** `Project-Brain`
- **Status:** Approved for Planning & Parallel Build (`S-01`)
- **Packages:**
  - **Package 1:** UI Cleanup, Core ODC Sidebar Grouping, Collapsed Secondary Drawer & Zero Unnecessary Animations
  - **Package 2:** Smart Local-LLM Context Pre-Filter & Distillation Gateway (for Weak / Low-VRAM Air-Gapped ODC Machines)

---

## 1. Purpose & Problem Statement

1. **Package 1 (UI Focus & Performance on Low-Spec ODC Workstations):**
   - Several legacy screens (`MCP Clients (cũ)`, `AI Settings (cũ)`, `Plugins & Phần cứng`, plus already-hidden legacy links and dead `#authAdminTab` DOM) still clutter the sidebar, command palette (`⌘K`), internal links, and `index.html`.
   - Rarely used specialized tabs (Branch Diff, Client Portal preview, PM Release Hub, BA/QC workbenches) compete visually with the daily ODC knowledge workflow.
   - `vis.Network` CodeGraph ships with `cgPhysicsEnabled = true` and animated camera transitions (`200ms–250ms`), causing nodes to bounce/jitter on open and drag. Several infinite CSS animations (`gbPulse`, `ges-live-pulse`, `pcopStreamPulse`, `pcopCursorBlink`, `fadeIn`) burn CPU/GPU unnecessarily on weak client laptops.
2. **Package 2 (Weak / Low-VRAM Local LLM Gateway Survival):**
   - Existing `src/projectbrain/gateway/context_compactor.py` only triggers when outbound chat payloads approach `60,000 / 64,000` tokens (Mac Mini 64k safety net).
   - Weak local LLMs deployed inside air-gapped ODCs (e.g., 8GB–16GB VRAM boxes running 8k–24k context windows) choke on verbose tool outputs, ANSI/progress spam, repeated `read_file` / `git diff` outputs, stale `<think>...</think>` blocks, and irrelevant older turns long before reaching 60k tokens.
   - We need a **deterministic, zero-LLM-call, pure-CPU pre-filter** (`context_distiller.py`) that runs **after DLP preflight** and **before** the existing `context_compactor.py` safety net, with optional ACL+DLP-safe Project-Brain KB snippet enrichment.

---

## 2. Grounded Codebase Baseline & Existing Test Traps

Direct inspection of `develop-ges` established the following constraints that MUST be preserved:

| Area | Existing Reality / Line Reference | Constraint / Trap to Avoid |
| --- | --- | --- |
| SPA Server Routing | `tests/test_ui_routing.py` asserts HTTP `200 text/html` for `/app/platform/mcp`, `/app/settings/ai`, `/app/platform/plugins`, `/app/workspace/memories`, `/app/workspace/search`, `/app/platform/qa`, `/app/settings/iam`. | Server-side SPA routes MUST keep returning `200 text/html`; perform retirement via **client-side** `replaceState` redirects. |
| IAM Consolidation Contract | `tests/test_iam_consolidation.py` (lines 53–66) asserts `btnTabAuth` / `Identity RBAC (cũ)` absent from `index.html` & `persona_nav.js`, `/app/settings/iam` absent from `persona_nav.js`, and `app.js` preserves `'/app/iam': '/app/settings/iam'`, `'/app/auth': '/app/settings/iam'`, `navigateTo(\`/app/pm/team`, `replace: true`, and `isLegacyIamRedirect`. | Do NOT modify or remove `isLegacyIamRedirect` or its aliases. Replicate the exact redirect pattern for retired routes. |
| Legacy DOM ID References | Zero test assertions reference `btnTabMcp`, `btnTabAiSettings`, `btnTabPlugins`, `btnTabMemories`, `btnTabSearch`, `btnTabV3`, or `authAdminTab`. Inside `src/projectbrain/server/static/`, `app.js` references `#btnTabPlugins .nav-badge` (lines 4642, 8847), `#mcpTab .mcp-config-container` (line 2960), `pluginsTab` (line 4159), `aiSettingsTab`/`mcpTab`/`authAdminTab` (lines 3808–3822), `authPolicyForm`/`authAccountForm` (lines 588–594, 4468–4469, 9614–9835). `index.html` links `/app/settings/ai` on lines 232, 926, 1098, 2826; `pm_copilot.js:44` links `/app/settings/ai`; `help_guide.js:384,389,411,413,444` link `/app/settings/ai` and `/app/platform/plugins`. | Remove dead `#authAdminTab` HTML and null-safe/remove its dead JS handlers; repoint active `/app/settings/ai` & `/app/platform/plugins` links; keep `#mcpTab`, `#pluginsTab`, `#aiSettingsTab` tab divs or cleanly guard dead handlers so zero runtime `TypeError`s occur. |
| Live Build Graph | `src/projectbrain/server/static/modules/graph_builder.js:2034` delegates rendering directly to `window.PBGraphExplorer.applyIncrementalPreview(payload)` in `app.js` — no separate `vis.Network` instance exists inside `graph_builder.js`. | Fix physics & animation centrally inside `app.js` (`buildCodeGraphVisOptions`, `renderCodeGraph`, `applyIncrementalPreview`, `resizeAndFitCodeGraph`, `setupGraphResizeObserver`, zoom handlers). |
| CSS Animations | `style.css`: `fadeIn` (L1326–1344), `pcopStreamPulse` (L5902, L5918–5921), `pcopCursorBlink` (L5915, L5923–5926), `ges-live-pulse` (L8482, L8485–8495). `graph_builder.css`: `gbPulse` (L938, L956–966). Functional spinner `pb-fa-spin` / `.fa-spin` lives in `vendor/airgap-icons.css:85–100`. | Remove decorative keyframes/animations in `style.css` & `graph_builder.css`; KEEP `.fa-spin` / `pb-fa-spin` intact for active network loaders. |
| Gateway Request Pipeline | `src/projectbrain/gateway/proxy.py` runs `_build_outbound_payload` -> `_run_dlp_preflight` -> `_apply_context_compaction` -> `estimate_prompt_tokens` -> `_preflight_quota` -> queue acquire -> upstream HTTP call -> `_safe_write_audit` in both `_handle_chat_json_impl` (L1856–1888) and `stream_chat_completions` (L2434–2466). | Insert `context_distiller` **strictly between** `_run_dlp_preflight` and `_apply_context_compaction`. |
| Gateway Headers | `proxy.py:_sanitize_request_headers` (L396) strips ALL `x-pb-*` headers before calling upstream. `server/routes/gateway_v1.py` (L369–404) already propagates `response_headers` dict onto both JSON (`200`) and SSE (`200 text/event-stream`, before first byte). | Read `X-PB-Smart-Context` in `gateway_v1.py` and pass as an explicit keyword argument into `proxy.py`; never forward it upstream. |
| Role Capabilities | `gateway/presets.py` & `gateway/role_catalog.py` use real capability strings `doc:read`, `doc:read_approved`, `copilot:ask`, `portal:only`, `code:sync` (there is no default `code:read` string in presets, though custom roles could define it). | Stage 3 enrichment eligibility MUST fail closed for `portal:only`/`client`/`auditor`/no-project and accept any of `{"doc:read", "doc:read_approved", "code:read", "copilot:ask"}`. |
| Dual-Dialect DB | `gateway/schema.py` manages incremental columns via `GATEWAY_EXTRA_COLUMNS` with `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` (PostgreSQL) and `PRAGMA table_info(...)` check (SQLite). | Add distillation audit columns via `GATEWAY_EXTRA_COLUMNS` using `TEXT` and `INTEGER` only; no breaking migration. |
| Existing Tests on Default Compaction | `tests/test_ges_context_compactor.py` and `tests/test_ges_gateway_proxy.py` assert verbatim payloads below 60k tokens. `tests/test_ges_airgap_dlp_audit.py:269–317` asserts `403 odc_locked` for env-pinned settings and `200` for mutable settings. | Default `smart_context_profile` in code MUST be `"off"` so existing tests remain 100% green; recommend `"balanced"` or `"weak_local"` in `deploy/ges/.env.ges.example` and Admin Gateway Console. |

---

## 3. Package 1 Specification — UI Cleanup & Zero Animations

### 3.1 Retired Routes, Links & Dead DOM

| Item | Old Route / DOM ID | Action | Target Redirect / Replacement |
| --- | --- | --- | --- |
| Legacy MCP Clients | `/app/platform/mcp` (alias `/app/mcp`), `#btnTabMcp` | Remove `#btnTabMcp` from sidebar & omit from `⌘K` palette (`hiddenFromNav: true`, `redirectTo`). Server still returns `200 text/html`. | Client-side `history.replaceState` -> `/app/onboarding` |
| Legacy AI Settings | `/app/settings/ai` (aliases `/app/settings`, `/app/ai`), `#btnTabAiSettings` | Remove `#btnTabAiSettings` from sidebar & omit from `⌘K` palette (`hiddenFromNav: true`, `redirectTo`). Retire `action:ai-settings-modal` palette item. Server still returns `200 text/html`. | Client-side `replaceState` -> `/app/admin/gateway` for `admin`; role-permitted default home (`/app/copilot`, `/app/onboarding`, `/app/admin/audit`, or `/app/portal`) for non-admin. |
| Plugins & Hardware | `/app/platform/plugins` (aliases `/app/platform`, `/app/plugins`), `#btnTabPlugins` | Remove `#btnTabPlugins` from sidebar & omit from `⌘K` palette (`hiddenFromNav: true`, `redirectTo`). Null-safe `#btnTabPlugins .nav-badge` updates in `app.js`. Server still returns `200 text/html`. | Client-side `replaceState` -> `/app/overview` (or role-permitted fallback if unauthorized). |
| Already-hidden Legacy Links | `#btnTabMemories`, `#btnTabSearch`, `#btnTabV3` | Remove hidden `<a>` elements from `#gesHiddenNavPool` in `index.html` and from `ALL_NAV_LINK_IDS` / `REDUNDANT_HIDDEN_IDS` cleanup in `persona_nav.js`. Keep SPA routes returning `200 text/html` (`hiddenFromNav: true`). | Accessible only via direct URL for backward compatibility. |
| Dead Legacy IAM Tab | `#authAdminTab` (`index.html:2110`) | Remove dead `#authAdminTab` HTML section and dead `authPolicyForm` / `authAccountForm` / `loadAuthAdminView` JS wiring in `app.js` (keep `isLegacyIamRedirect` & `/app/settings/iam` -> `/app/pm/team` redirect 100% intact!). | `/app/pm/team` (Team & Permissions) + `/app/admin/audit` (Global Auth Policy, admin-only). |
| Active Internal Links | `index.html` L232/926/1098/2826, `pm_copilot.js:44`, `help_guide.js` L384/389/411/413/444 | Repoint `/app/settings/ai` links to `/app/admin/gateway` (admin-gated where appropriate) and `/app/platform/plugins` to `/app/overview`. Update `DOMAINS.platform.defaultPath` -> `/app/qa/workbench`, `DOMAINS.settings.defaultPath` -> `/app/settings/profile`, and matching `DOMAIN_DEFAULT_ROUTE` entries. | Zero broken or bounce-redirect links in active UI. |

### 3.2 Focused Core ODC Sidebar Grouping & Collapsed Secondary Drawer

`persona_nav.js` organizes visible `.menu-link` items (preserving exact original `<a id="...">` DOM IDs) into **3 labeled primary sections** inside `#gesCoreNavList` plus **1 collapsed secondary accordion** (`#gesMoreNavWrap` with `#gesMoreNavToggle` `aria-expanded="false"` by default):

1. **Primary Section A — Knowledge Base (Core)** *(VI: `Tri thức cốt lõi` / EN: `Knowledge Base`)*:
   - `btnTabCopilot` — `Hỏi đáp AI` (`/app/copilot`)
   - `btnTabDocHub` — `Kho Tri thức` (`/app/docs`)
   - `btnTabCodeGraph` — `Mã nguồn (Codebase)` (`/app/graph/explorer`)
   - `btnTabSources` — `Nguồn & Liên kết` (`/app/workspace/sources`)
   - `btnTabKb` — `Unified KB & Trace` (`/app/kb`)
   - `btnTabLearningHub` — `AI Learning Hub` (`/app/learning`)
   - `btnTabDashboard` — `Trung tâm Điều hành` (`/app/overview`)
2. **Primary Section B — Automation (Optional)** *(VI: `Tự động hóa` / EN: `Automation`)*:
   - `btnTabWorkflows` — `Quy trình tự động` (`/app/workflows`) *(RBAC-gated as today; hidden for `developer`, `dev_fe`, `dev_be`, `trainee`, `auditor`, `client`)*
3. **Primary Section C — Local AI Gateway & IAM** *(VI: `AI Gateway & Phân quyền` / EN: `AI Gateway & IAM`)*:
   - `btnTabAdminGateway` — `AI Gateway & 10 Role MCP` (`/app/admin/gateway`) *(admin only)*
   - `btnTabOnboarding` — `Kết nối CodeVista` (`/app/onboarding`) *(hidden for `auditor`, `client`)*
   - `btnTabPmTeam` — `Đội ngũ & Phân quyền` (`/app/pm/team`) *(`admin` or `iam:manage_team`)*
   - `btnTabAuditConsole` — `Bảo mật & Audit` (`/app/admin/audit`) *(`admin` or `audit:read*`)*
   - `btnTabProjectRegistry` — `Dự án & Cơ sở dữ liệu` (`/app/workspace/projects`) *(hidden for `trainee`, `auditor`, `client`)*
   - `btnTabProfile` — `Tài khoản & API Keys` (`/app/settings/profile`) *(all internal roles; hidden for `client`)*
4. **Collapsed Secondary Drawer — "Mở rộng / Chưa dùng tới"** *(EN: `More (Unused)`)*:
   - `#gesMoreNavToggle` MUST default to `aria-expanded="false"` and `#gesMoreNavList.hidden = true`.
   - Persist user expand/collapse toggle in `localStorage` key `pb_nav_more_expanded` (`"1"` / `"0"`). Default when unset = collapsed (`false`).
   - Automatically expand for the current view ONLY if the active URL matches a link inside `#gesMoreNavList`.
   - Hidden completely (`moreWrap.hidden = true`) for `client` (`portal:only`), `trainee`, and `auditor` (or when zero secondary links are permitted).
   - Secondary links (exact order):
     1. `btnTabCompare` — `So sánh Nhánh (Diff)` (`/app/graph/diff`)
     2. `btnTabClientPortal` — `Cổng Khách hàng` (`/app/portal`) *(admin/pm preview; remains standalone & auto-active when `portal:only` `client` logs in!)*
     3. `btnTabPmReleaseHub` — `PM Release Hub` (`/app/pm/release-hub`)
     4. `btnTabBaWorkspace` — `Không gian BA & Spec` (`/app/ba/workspace`)
     5. `btnTabBaRtm` — `Ma trận RTM` (`/app/ba/rtm`)
     6. `btnTabBaSpecStudio` — `Spec Studio` (`/app/ba/spec-studio`)
     7. `btnTabQcUat` — `Chu kỳ UAT` (`/app/qa/uat`)
     8. `btnTabQcWorkbench` — `Kiểm thử & UAT` (`/app/qa/workbench`)
     9. `btnTabQcRca` — `Phân loại RCA` (`/app/qa/rca`)

**Persona Filtering Rules (10 ODC Roles + `client`):**
- `client` (`portal:only`): ONLY `btnTabClientPortal` visible in core; `#gesMoreNavWrap` hidden; auto-redirect `/app/*` -> `/app/portal`.
- `auditor`: `btnTabAuditConsole`, `btnTabDocHub`, `btnTabProfile` only; `#gesMoreNavWrap` hidden.
- `trainee`: `btnTabOnboarding`, `btnTabCopilot`, `btnTabDocHub`, `btnTabProfile` only; `#gesMoreNavWrap` hidden.
- `developer` / `dev_fe` / `dev_be`: Knowledge Base core (`btnTabCopilot`, `btnTabDocHub`, `btnTabCodeGraph`, `btnTabSources`, `btnTabKb`, `btnTabLearningHub`, `btnTabDashboard`) + `btnTabOnboarding`, `btnTabProjectRegistry`, `btnTabProfile`. No workflows, no gateway admin, no PM team, no audit console, no client portal preview. Secondary drawer contains `btnTabCompare`, BA/QC/Release tabs only if desired — wait: keep non-admin devs clean by showing `btnTabCompare` + BA/QC/Release in the collapsed drawer (since route guards already allow them unless restricted, and the drawer is collapsed by default).
- `ba` / `qc` / `tech_lead`: Same Knowledge Base core + `btnTabWorkflows` (when permitted) + `btnTabOnboarding`, `btnTabProjectRegistry`, `btnTabProfile`; BA/QC/Diff/Release tabs cleanly inside the collapsed secondary drawer.
- `pm`: Core + `btnTabWorkflows` + `btnTabOnboarding`, `btnTabPmTeam`, `btnTabAuditConsole` (if holding scoped audit cap), `btnTabProjectRegistry`, `btnTabProfile`; secondary drawer includes `btnTabClientPortal` preview.
- `admin`: All permitted items in Sections A/B/C; all 9 secondary items inside collapsed `#gesMoreNavWrap`.
- Section headings inside `#gesCoreNavList` MUST be hidden automatically whenever a section has zero visible links (so `client`, `auditor`, `trainee` never see empty group headers!).
- Collapsed sidebar CSS (`.dashboard-container.sidebar-collapsed`) hides group header text cleanly without overflow.

### 3.3 Zero Unnecessary Graph Physics & CSS Animations

1. **`src/projectbrain/server/static/app.js` (CodeGraph + Live Build Graph Preview):**
   - Set default `let cgPhysicsEnabled = false;`.
   - `buildCodeGraphVisOptions(physicsEnabled = false, stabilizationIterations = 60)`:
     - Because `vis.Network` skips layout stabilization if `physics.enabled` is `false` at construction time, initialize the transient `vis.Network` with `physics: { enabled: true, stabilization: { enabled: true, iterations: 60, updateInterval: 60, fit: true } }` only when running initial layout, and **immediately** inside `stabilizationIterationsDone` (plus a deterministic fallback if `visNodes.length <= 1` or `stabilized` fires) call:
       ```js
       cgPhysicsEnabled = false;
       syncGraphPhysicsButton();
       cgNetwork.setOptions({ physics: { enabled: false } });
       cgNetwork.fit({ animation: false, nodes: visNodeIds });
       ```
     - Note: if the user explicitly clicks `#btnGraphPhysics` to toggle physics ON, honor their manual toggle.
     - In `applyIncrementalPreview()` (used by `graph_builder.js` live build view): NEVER re-enable continuous physics (`const shouldEnablePhysics = false;` regardless of `visNodes.length`), stabilize silently once on initial network creation (60 iterations), immediately disable physics, and call `cgNetwork.fit({ animation: false })`.
   - Replace ALL `animation: { duration: ..., easingFunction: ... }` objects in `cgNetwork.fit(...)`, `cgNetwork.moveTo(...)`, and any future `cgNetwork.focus(...)` with `animation: false`.
2. **`src/projectbrain/server/static/style.css`:**
   - Remove `animation: fadeIn 180ms ease-out;` and `@keyframes fadeIn` (`.tab-content.active` switches instantaneously).
   - Remove `animation: pcopStreamPulse ...` and `@keyframes pcopStreamPulse` (`.pcop-stream-dot` renders as a calm static dot).
   - Remove `animation: pcopCursorBlink ...` and `@keyframes pcopCursorBlink` (streaming cursor renders as a static indicator).
   - Remove `animation: ges-live-pulse ...` and `@keyframes ges-live-pulse` (`.ges-live-pulse-dot` renders as a calm static dot).
   - Remove dead `.ges-live-pulse-dot` rule inside `@media (prefers-reduced-motion: reduce)` if empty/redundant.
3. **`src/projectbrain/server/static/modules/graph_builder.css`:**
   - Remove `animation: gbPulse 1.6s ease-out infinite;` and `@keyframes gbPulse` (`.gb-live-dot` renders cleanly as a static status dot using color tokens).
4. **Functional Spinners Preserved:**
   - Keep `@keyframes pb-fa-spin`, `.fa-spin`, and `.fa-spin-pulse` inside `vendor/airgap-icons.css` exclusively for in-flight network operations.

---

## 4. Package 2 Specification — Smart Local-LLM Context Distillation Gateway

### 4.1 New Module: `src/projectbrain/gateway/context_distiller.py`

Pure CPU, zero external LLM calls, zero mutable side effects on caller input (`payload` is never mutated in place).

#### Profiles & Budgets

| Profile | Canonical Name | Target Input Tokens | Behavior |
| --- | --- | --- | --- |
| Off | `off` | `None` (bypass) | Default in code for zero-regression compatibility; only existing `context_compactor.py` safety net runs. |
| Balanced | `balanced` | `24000` | Stage 0 noise strip + Stage 1 duplicate tool dedup + Stage 2 gentle query-aware relevance pruning when estimated tokens > `24000`. |
| Weak Local | `weak_local` (alias `low_vram`) | `12000` | Aggressive Stage 0 + Stage 1 + Stage 2 relevance pruning tailored for 8GB–16GB VRAM air-gapped boxes. |
| Custom | `custom` | Operator-set, clamped `4000..60000` | Same 4-stage pipeline targeting operator-configured `smart_context_target_tokens`. |

> **Canonicalization:** `"low_vram"` normalizes to `"weak_local"` across env vars, DB settings, API responses, and headers. Invalid profile strings fail closed on `PUT /admin/gateway/settings` (`400 invalid_setting`) and fall back to `"off"` when read from malformed env.

#### Data Contract

```python
@dataclass(frozen=True)
class DistillationResult:
    distilled: bool
    profile: str                 # "off" | "balanced" | "weak_local" | "custom"
    target_tokens: Optional[int]
    before_tokens: int
    after_tokens: int
    saved_pct: float             # 0.0..100.0 rounded to 1 decimal
    deduped_tools: int
    pruned_messages: int
    noise_chars_removed: int
    enriched: bool
    enriched_tokens: int
    enrich_skipped_reason: Optional[str] = None

def distill_chat_payload(
    payload: Mapping[str, Any],
    *,
    profile: str = "off",
    target_input_tokens: Optional[int] = None,
    keep_tail: int = 4,
    auto_enrich_kb: bool = False,
    enrich_max_tokens: int = 2000,
    enrich_fn: Optional[Callable[[str, int], Tuple[str, int]]] = None,
) -> Tuple[Dict[str, Any], DistillationResult]: ...

def distillation_headers(result: DistillationResult) -> Dict[str, str]: ...
```

#### The 4 Deterministic CPU Stages

- **Stage 0 — Noise & Boilerplate Stripping** *(runs whenever `profile != "off"`)*:
  - Strip ANSI escape codes (`\x1b\[[0-9;?]*[ -/]*[@-~]` and OSC sequences `\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)`).
  - Normalize carriage-return (`\r`) progress bar overwrite spam (keep only final non-empty segment per line).
  - Collapse consecutive identical non-empty lines (`>= 3` repeats) into `line\n... [repeated N lines]`.
  - Strip stale `<think>...</think>` blocks and `reasoning_content` fields from **assistant turns outside the protected recent tail** (`keep_tail = 4`).
  - Collapse runs of `>= 4` consecutive blank lines into `\n\n`.
  - Applies safely to both string `content` and OpenAI multi-part `[{"type": "text", "text": ...}]` arrays (preserving non-text parts untouched).

- **Stage 1 — Duplicate Tool / File Read Deduplication** *(runs whenever `profile != "off"`)*:
  - Build a signature per `role == "tool"` message by correlating its `tool_call_id` back to the declaring `assistant.tool_calls[]` entry (`function.name` + canonicalized JSON `arguments`, falling back to `msg.name` + SHA-256 hash of normalized content for identical outputs like repeated `git diff` / `grep`!).
  - When two or more tool messages share the **same** call signature (e.g. same file path read via `read_file`/`view_file` or identical command/grep output), keep ONLY the **latest** occurrence verbatim (at turn `#M`) and collapse every earlier duplicate to:
    `[Project-Brain distilled: superseded by newer tool output at turn #M]`
  - NEVER delete the `role == "tool"` message itself or alter `tool_call_id`, guaranteeing 100% OpenAI `assistant(tool_calls)` <-> `tool(tool_call_id)` pairing integrity!
  - Increment `deduped_tools` for each collapsed earlier tool output.

- **Stage 2 — Query-Aware Relevance Pruning** *(runs whenever `profile != "off"` AND `current_tokens > target_input_tokens`)*:
  - Extract lexical tokens (len >= 3, lowercase, Vietnamese-diacritic-folded) plus code symbols / filenames (`foo_bar.py`, `ClassName`, `snake_case`, `camelCase`, `path/to/file`) from the **latest user message** (and initial user goal).
  - Unconditionally protected zones (using union-find anchor logic reusing `context_compactor._find_anchors(msgs, keep_tail=keep_tail)`):
    1. Leading `system` / `developer` messages (`[0 .. lead_end)`).
    2. Initial user goal (`first_user_idx`), trimmed only if individually > `target_input_tokens // 3` (head+tail preserve).
    3. Recent tail (`[tail_start .. n)` with `keep_tail = 4`, expanded backward so NO tail tool response is ever split from its declaring `assistant(tool_calls)`).
  - For middle `tool` / `assistant` / `user` messages (outside protected zones) ordered oldest-first until `current_tokens <= target_input_tokens`:
    - Score lines by token/symbol overlap with query terms.
    - For large tool outputs (`> 1200` chars) with matching lines: retain merged `±3` line windows around matched lines (plus first 2 and last 2 header/footer lines), replacing unrelated blocks with `... [Project-Brain distilled: N unrelated lines omitted] ...`.
    - For large tool outputs with ZERO matches: collapse middle to compact head/tail summary (`<= 320` chars for `weak_local`, `<= 640` chars for `balanced`/`custom`).
    - For old verbose middle `user`/`assistant` text (preserving any `tool_calls` array intact!): retain matching line windows or concise summary stub.
  - Strictly preserve non-mutation of `tool_calls` IDs, `tool_call_id`, and message order.

- **Stage 3 — Opt-In Project-Brain Context Auto-Enrichment** *(default `auto_enrich_kb = False`)*:
  - Triggers **ONLY** when ALL of the following hold:
    1. Effective enrichment flag is `True` (either global setting `smart_context_auto_enrich=True` OR per-request header `X-PB-Smart-Context: enrich`, EXCEPT when `PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH` env explicitly pins it `false`!).
    2. Caller is authenticated, has an explicit non-empty `project_id`, is **NOT** `portal:only`, `client`, or `auditor`.
    3. Caller holds at least one knowledge read capability in `{"doc:read", "doc:read_approved", "code:read", "copilot:ask"}` (or `role == "admin"`).
    4. Latest user query is non-empty (`>= 3` chars).
  - Retrieval adapter (`build_kb_enrichment_context` in `proxy.py`, injected as `enrich_fn` into `context_distiller.py` so `context_distiller.py` stays decoupled from DB/HTTP layers!):
    - Calls `discover_relevant_documents(project_id, query, username=..., role=..., persona=..., top_k=5)` inside a thread executor with a hard **250ms timeout** (`asyncio.wait_for` or bounded `concurrent.futures`).
    - Optionally appends up to 5 concise matching CodeGraph symbol hits via `get_graph_store(project_id=project_id).search_nodes(...)` if remaining budget permits and store is SQLite/PG fast-indexed.
    - Passes EVERY snippet through `dlp.mask_text(..., custom_patterns=custom_patterns)` to guarantee zero secret leaks.
    - Caps injected content strictly at `min(enrich_max_tokens, 2500)` estimated tokens (default `enrich_max_tokens = 1500`).
    - Wraps result in `<pb_gateway_context source="project-brain" project="...">\n...\n</pb_gateway_context>` and injects into the **system context** (or prepends a compact `system` message if none exists) WITHOUT displacing core instructions.
    - If enrichment budget would push total tokens past `target_input_tokens`, cap enrichment budget to fit remaining headroom (or skip cleanly if headroom `< 250` tokens).
    - **Fail-open:** Any KB lookup exception, DB lock, or timeout `> 250ms` logs a debug/warning line and sets `enriched=False, enrich_skipped_reason="error"|"timeout"`, NEVER failing `/v1/chat/completions`!

- **Safety-Net Hand-Off:** Immediately after `distill_chat_payload(...)`, `proxy.py` executes existing `_apply_context_compaction(...)` (`context_compactor.py`) unchanged as the final hard 60k/64k cap guarantee.

### 4.2 Configuration, Env Vars & DB Schema

#### New `GatewaySettings` Fields & Persistence (`gateway/config.py`)

| Field (`GatewaySettings`) | `auth_settings` Key | Env Var (Highest Precedence) | Type / Bounds | Default |
| --- | --- | --- | --- | --- |
| `smart_context_profile` | `gw.smart_context_profile` | `PB_GATEWAY_SMART_CONTEXT_PROFILE` | `str`: `off \| balanced \| weak_local \| custom` (`low_vram` -> `weak_local`) | `"off"` |
| `smart_context_target_tokens` | `gw.smart_context_target_tokens` | `PB_GATEWAY_SMART_CONTEXT_TARGET_TOKENS` | `int`: `4000..60000` | `12000` |
| `smart_context_auto_enrich` | `gw.smart_context_auto_enrich` | `PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH` | `bool` | `False` |
| `smart_context_enrich_max_tokens` | `gw.smart_context_enrich_max_tokens` | `PB_GATEWAY_SMART_CONTEXT_ENRICH_MAX_TOKENS` | `int`: `250..2500` | `1500` |

- Precedence: `env > auth_settings DB > default`.
- Any setting pinned by a non-empty env var rejects `PUT /admin/gateway/settings` updates with `HTTP 403` + `X-Error-Code: odc_locked`.
- Add helper `get_locked_setting_fields() -> List[str]` returning field names locked by env vars (plus `"local_only"` when `is_odc_local_only()` is active).

#### New Dual-Dialect Columns on `gateway_audit_logs` (`gateway/schema.py` `GATEWAY_EXTRA_COLUMNS`)

```python
("gateway_audit_logs", "context_profile", "TEXT"),
("gateway_audit_logs", "context_tokens_before", "INTEGER"),
("gateway_audit_logs", "context_tokens_after", "INTEGER"),
("gateway_audit_logs", "context_deduped_tools", "INTEGER DEFAULT 0"),
("gateway_audit_logs", "context_enriched", "INTEGER DEFAULT 0"),
```

All columns are nullable/defaulted (`TEXT`/`INTEGER` only — 100% SQLite + PostgreSQL compatible). Existing audit queries and tests remain unaffected.

### 4.3 Response Headers & Per-Request Header Contract

- **Inbound Request Header:** `X-PB-Smart-Context` *(optional, read in `routes/gateway_v1.py`, NEVER forwarded upstream!)*
  - `enrich` — request Stage 3 KB enrichment for this call (subject to caller eligibility & env lock check).
  - `off` / `no-enrich` — opt out of Stage 3 auto-enrichment for this call (does not bypass DLP or safety-net compaction).
  - `weak_local` / `low_vram` / `balanced` — ignored unless caller requests stricter compaction? **Policy:** Clients MUST NOT weaken server-configured distillation; clients may only opt-in to `enrich` or opt-out of `enrich` (`no-enrich`). Unrecognized values are safely ignored.
- **Outbound Response Headers** (emitted on both JSON `200` and SSE `200 text/event-stream` prior to first byte; non-sensitive ASCII integers/enums only):
  - `X-PB-Context-Distilled: true|false`
  - `X-PB-Context-Profile: off|balanced|weak_local|custom`
  - `X-PB-Context-Tokens-Before: <int>`
  - `X-PB-Context-Tokens-After: <int>`
  - `X-PB-Context-Saved-Pct: <float, 1 decimal e.g. 42.5>`
  - `X-PB-Context-Deduped-Tools: <int>`
  - `X-PB-Context-Enriched: true|false`

### 4.4 Admin Gateway API & Console UI Contract

- **`GET /admin/gateway/settings`** *(Admin only, `gateway:admin`)* returns:
  ```json
  {
    "status": "success",
    "settings": {
      "...existing fields...",
      "smart_context_profile": "off",
      "smart_context_target_tokens": 12000,
      "smart_context_auto_enrich": false,
      "smart_context_enrich_max_tokens": 1500
    },
    "locked_fields": ["...env-pinned field names..."],
    "smart_context_stats": {
      "window_days": 7,
      "total_requests": 0,
      "distilled_requests": 0,
      "tokens_before_total": 0,
      "tokens_after_total": 0,
      "tokens_saved_total": 0,
      "avg_saved_pct": 0.0,
      "deduped_tools_total": 0,
      "enriched_requests": 0
    }
  }
  ```
- **`PUT /admin/gateway/settings`** accepts any subset of `smart_context_*` (or canonical `gw.smart_context_*` keys), validates strictly (`400 invalid_setting` on out-of-range ints or invalid profile; `403 odc_locked` if env-pinned), persists via `atomic_txn()`, and returns updated `settings`, `locked_fields`, and `smart_context_stats`.
- **`GET /admin/gateway/audit-logs`** includes the 5 new distillation metadata fields in each row (`context_profile`, `context_tokens_before`, `context_tokens_after`, `context_deduped_tools`, `context_enriched`).
- **Admin Gateway Console (`static/modules/admin_gateway_console.js`) Settings Panel:**
  - Dedicated **"Smart Context Filter (Local LLM Optimization)"** / **"Bộ lọc Ngữ cảnh Thông minh (Tối ưu LLM Nội bộ)"** card inside `renderSettingsPanel()`.
  - Compact 4-metric KPI strip: **Avg Token Saved (%)**, **Tokens Saved (7d)**, **Deduped Tool Reads**, **KB Enriched Reqs**.
  - Controls: Profile select (`off`, `balanced`, `weak_local`, `custom`), Target Input Tokens input (`4000..60000`, auto-synced preset hint when switching profile, editable for `custom`), Auto-Enrich KB checkbox, Enrich Max Tokens input (`250..2500`), env-lock badges rendered via existing `lockBadgeHtml()`.
  - Strict XSS safety: `escapeHTML` on every dynamic value, zero inline event handlers, zero external CDN URLs, bilingual VI/EN strings in `GF_I18N`.

---

## 5. Formal Invariants

### Package 1 — UI Cleanup & Zero Animations (`INV-CLEAN-01..04`)

- **`INV-CLEAN-01` (Non-Breaking Legacy Route Retirement):** All legacy paths (`/app/platform/mcp`, `/app/settings/ai`, `/app/platform/plugins`, `/app/workspace/memories`, `/app/workspace/search`, `/app/platform/qa`, `/app/settings/iam`) continue returning HTTP `200 text/html` from the server so `tests/test_ui_routing.py` passes 100%. Client-side navigation executes `history.replaceState` redirects (`/app/platform/mcp` -> `/app/onboarding`, `/app/settings/ai` -> `/app/admin/gateway` for admin or role home for non-admin, `/app/platform/plugins` -> `/app/overview`, preserving `/app/settings/iam` -> `/app/pm/team` + `isLegacyIamRedirect` verbatim).
- **`INV-CLEAN-02` (Focused Sidebar & Collapsed Drawer):** Retired buttons (`#btnTabMcp`, `#btnTabAiSettings`, `#btnTabPlugins`, `#btnTabMemories`, `#btnTabSearch`, `#btnTabV3`) and dead `#authAdminTab` DOM are removed from `index.html`, omitted from `persona_nav.js`, and omitted from `⌘K` Command Palette. Active links are grouped into Knowledge Base, Automation, and Local AI Gateway & IAM, while all 9 specialized/infrequent modules live inside `#gesMoreNavWrap` defaulting to `aria-expanded="false"` with `localStorage` persistence (`pb_nav_more_expanded`).
- **`INV-CLEAN-03` (10-Role + `client` RBAC Navigation Isolation):** Every sidebar link, group heading, and redirect respects existing RBAC capabilities: `client` (`portal:only`) sees ONLY `/app/portal` with zero secondary drawer; `auditor`, `trainee`, `developer`, `dev_fe`, `dev_be` never see admin-only (`btnTabAdminGateway`), team-admin (`btnTabPmTeam`), or unauthorized workflow/audit links; empty section headings never render; non-admins redirected from `/app/settings/ai` never loop onto an admin-denied warning.
- **`INV-CLEAN-04` (Zero Unnecessary Physics & Decorative Animations):** `cgPhysicsEnabled` defaults to `false`; both `renderCodeGraph` and `applyIncrementalPreview` settle silently in `<= 60` iterations and immediately disable physics (`physics: { enabled: false }`) so nodes never bounce/jitter. All `cgNetwork.fit()`, `moveTo()`, and `focus()` calls specify `animation: false`. Decorative infinite/tab animations (`fadeIn`, `pcopStreamPulse`, `pcopCursorBlink`, `ges-live-pulse`, `gbPulse`) are removed from `style.css` and `graph_builder.css`, leaving only functional `.fa-spin` / `pb-fa-spin` loading indicators.

### Package 2 — Smart Context Distillation Gateway (`INV-CTX-01..07`)

- **`INV-CTX-01` (Tool-Call Pairing & Non-Mutation):** `distill_chat_payload()` never mutates the caller's input `payload`. Every `assistant` message's `tool_calls[].id` retains its corresponding `role == "tool"` message with matching `tool_call_id` strictly after the declaring assistant message, and no orphan `tool` message is ever created. Leading `system`/`developer` messages, initial user goal, and the protected recent tail (`keep_tail=4`, expanded backward for tool-call atomicity) remain intact.
- **`INV-CTX-02` (Deterministic Pure-CPU Execution):** Stages 0–2 execute purely on CPU with zero network or LLM calls, produce deterministic output for identical inputs, and complete in `<= 50ms` median / soft ceiling on typical 60k-char developer tool histories.
- **`INV-CTX-03` (DLP-Before-Distill & Zero Secret Smuggling):** In both `_handle_chat_json_impl` and `stream_chat_completions`, `_run_dlp_preflight` MUST execute on the raw request payload **before** `distill_chat_payload()` removes, deduplicates, or prunes any message text. Any Stage 3 `<pb_gateway_context>` block MUST be sanitized through `dlp.mask_text(..., custom_patterns=custom_patterns)` before insertion.
- **`INV-CTX-04` (Profile Budgets & Safety-Net Compaction Hand-Off):** Valid profiles are `off` (code default), `balanced` (`24000`), `weak_local` (`12000`, alias `low_vram`), and `custom` (clamped `4000..60000`). Existing `context_compactor.py` MUST execute strictly **after** `context_distiller.py` as the unconditional final 60k/64k cap safety net.
- **`INV-CTX-05` (Non-Sensitive Headers & Dual-Dialect Audit Telemetry):** Non-sensitive `X-PB-Context-Distilled`, `X-PB-Context-Profile`, `X-PB-Context-Tokens-Before`, `X-PB-Context-Tokens-After`, `X-PB-Context-Saved-Pct`, `X-PB-Context-Deduped-Tools`, and `X-PB-Context-Enriched` headers are attached to both JSON `200` and SSE `200 text/event-stream` responses before the first byte. `gateway_audit_logs` records the 5 telemetry columns (`TEXT`/`INTEGER` dual SQLite + PostgreSQL DDL) without storing raw prompt text or secrets in headers or `metadata_only` rows.
- **`INV-CTX-06` (Opt-In Enrichment ACL Isolation & Fail-Open):** Stage 3 KB enrichment defaults to `False`, NEVER runs for `portal:only`, `client`, `auditor`, missing `project_id`, or callers lacking `{"doc:read", "doc:read_approved", "code:read", "copilot:ask"}` (and non-admin), enforces `doc_scope_engine.discover_relevant_documents` ACL, caps injected snippets at `<= 2500` tokens, times out at `250ms`, and fails open on error without breaking `/v1/chat/completions`. Inbound `X-PB-Smart-Context` is NEVER forwarded upstream, cannot weaken server distillation profile, and cannot override an env-pinned `PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH=false`.
- **`INV-CTX-07` (Config Precedence, Env-Locking & Admin UI XSS Safety):** Settings follow `env > auth_settings DB > defaults`. Env-pinned settings reject `PUT /admin/gateway/settings` with `403 odc_locked`. `GET /admin/gateway/settings` returns `locked_fields` and 7-day `smart_context_stats`. The Admin Gateway Console card escapes 100% of dynamic content via `escapeHTML`, has zero inline event handlers, zero CDN URLs, and full VI/EN labels.

---

## 6. Out of Scope

- Changing Mac Mini LM Studio model routing or quantization parameters.
- Using an external or secondary LLM to summarize messages inside the gateway (strictly pure CPU).
- Deleting server-side `/app/platform/*` or `/app/settings/*` SPA HTML fallback routes.
- Altering `auth_settings` security locks (`odc.local_only`) or `pm_team_workbench.js` delegation rules.
- Removing functional loading spinners (`.fa-spin` / `pb-fa-spin`).
