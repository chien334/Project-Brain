# Master To-Do Board: `ges-ui-cleanup-and-smart-context-gateway`

- **Branch:** `develop-ges`
- **Spec:** [ges-ui-cleanup-and-smart-context-gateway.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-ui-cleanup-and-smart-context-gateway.spec.md)
- **Plan:** [ges-ui-cleanup-and-smart-context-gateway.plan.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-ui-cleanup-and-smart-context-gateway.plan.md)

## Wave 0 — Spec & Architecture Planning
- [x] **S-01** (`spec-engineer`): Inspect existing UI, routing, tests, compactor, proxy, schema, config & Admin Gateway Console; write spec (`INV-CLEAN-01..04`, `INV-CTX-01..07`), disjoint-ownership DAG plan, and To-Do Board.

## Wave 1 — Parallel Core Builds (Disjoint Files)
- [x] **S-02** (`builder` / `lan/qwen4-coding`): Implement pure-CPU 4-stage `src/projectbrain/gateway/context_distiller.py` (noise strip, duplicate tool dedup, query-aware line-window pruning, opt-in enrichment hook, `DistillationResult`, `distillation_headers`).
- [x] **S-03** (`builder` / `lan/qwen4-coding`): Add 5 dual-dialect `gateway_audit_logs` telemetry columns in `gateway/schema.py`, 4 `smart_context_*` settings + `get_locked_setting_fields()` in `gateway/config.py`, and document env vars in `deploy/ges/.env.ges.example`.
- [x] **S-04** (`builder` / `gemini-4-neon`): Update `src/projectbrain/server/static/app.js` — client-side redirects for `/app/platform/mcp`, `/app/settings/ai`, `/app/platform/plugins` (preserving `isLegacyIamRedirect`), remove dead `#authAdminTab` handlers, default `cgPhysicsEnabled = false` with 60-iter silent settle -> disable physics (incl. `applyIncrementalPreview`), and `animation: false` on all `fit()`/`moveTo()` calls.
- [x] **S-05** (`builder` / `lan/qwen4-coding`): Remove decorative animations (`fadeIn`, `pcopStreamPulse`, `pcopCursorBlink`, `ges-live-pulse`, `gbPulse`) in `style.css` and `graph_builder.css` while preserving `.fa-spin`; add `.ges-nav-section-header` styles.
- [x] **S-06** (`builder` / `lan/qwen4-coding`): Clean retired links & dead `#authAdminTab` in `index.html`; reorganize `persona_nav.js` into 3 core ODC groups + collapsed `#gesMoreNavWrap` (`localStorage` key `pb_nav_more_expanded`, 10-role + `client` RBAC); repoint active links in `pm_copilot.js` and `help_guide.js`.

## Wave 2 — Integration & Admin Console UI (Disjoint Files)
- [x] **S-07** (`builder` / `gemini-4-neon`, depends on `S-02`, `S-03`): Wire `context_distiller` post-DLP & pre-`context_compactor` in `gateway/proxy.py` (JSON + SSE) with ACL/DLP/250ms-timeout fail-open Stage 3 enrichment; read/strip `X-PB-Smart-Context` in `routes/gateway_v1.py`; persist 5 telemetry columns in `write_audit()`; expose `locked_fields` & 7-day `smart_context_stats` in `routes/admin_gateway.py`.
- [x] **S-08** (`builder` / `lan/qwen4-coding`, depends on `S-03`): Render bilingual VI/EN Smart Context Filter control card + Token Saved % KPI strip inside `static/modules/admin_gateway_console.js` (strict `escapeHTML`, zero inline handlers, env-lock badges).

## Wave 3 — Tests & Regression Verification
- [x] **S-09** (`test-engineer` / `gemini-4-helium`, depends on `S-04`–`S-08`): Author `tests/test_ges_context_distiller.py` & `tests/test_ges_ui_cleanup.py`; run full regression suites (`test_ui_routing.py`, `test_iam_consolidation.py`, `test_ges_context_compactor.py`, `test_ges_gateway_proxy.py`, `test_ges_airgap_dlp_audit.py`, `test_ges_ui_graph_builder.py`, `test_ges_live_sessions_queue.py`); save `docs/reports/ui_cleanup_smart_context_test_report.json`.

## Wave 3.5 — Security Hardening & Polish
- [x] **S-HARDEN** (`builder`, depends on `S-10-AUDIT` initial review): Remediate `SEC-01` (fixed-point nested delimiter tag strip + angle-bracket neutralization), `SEC-02` (O(n) linear-time `_FILENAME_RE`, `_DELIMITER_TAG_RE`, and `str.find()` `_strip_think_blocks`), `SEC-03` (Stage 3 `approved_only` gate + non-document filter on `search_nodes`), `SEC-04` (`trainee` real preset capabilities), `SEC-05` (fail-closed `distill_chat_payload` ACL), `BUG-01` (cumulative `X-PB-Context-Tokens-*` / `Saved-Pct` headers & audit sync), `UX-01` (`/app/docs` link & `#btnGraphPhysics` default OFF), plus adversarial regression tests.

## Wave 4 — Review & Rule 1 Security Gate
- [x] **S-10** (`security-auditor` / `gemini-4-carbon`, depends on `S-09`, `S-HARDEN`): Produce final `docs/reviews/ui_cleanup_smart_context_review_and_security_signoff.md` — **`APPROVED`** (`0 Critical/P0 | 0 High/P1 | 0 Medium | 1 Low/P2 | 2 Info/Nit`, 100% DONE) verifying `INV-CLEAN-01..04` and `INV-CTX-01..07`.
