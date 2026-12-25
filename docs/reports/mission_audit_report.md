# Antigravity Multi-Agent Orchestrator - Mission Audit Report
**Generated:** `2026-12-25T04:45:12.694273+00:00` | **Total Tasks:** `351` | **Completed:** `340`
**Total Spend:** `$23920.6581` (607,584,809 VND) | **Cache Savings:** `$128930.9642` (3,274,846,719 VND) | **Desktop Offload Quota Saved:** `$0.0000` (0 VND)

## 1. Per-Model Consumption & Financial Ledger

| Model | Tasks | Input Tokens | Output Tokens | Cache Tokens | Total Tokens | Cache Hit % | Cost (USD) | Cost (VND) | Saved (USD) |
|---|---|---|---|---|---|---|---|---|---|
| **gemini-4-carbon** | 39 | 307,072,816 | 28,842,736 | 6,487,667,034 | 6,823,582,586 | 95.5% | $4146.4076 | 105,318,734 ₫ | $9731.5000 |
| **gemini-4-neon** | 240 | 3,403,843,998 | 163,215,596 | 38,254,674,954 | 41,821,734,548 | 91.8% | $18397.9620 | 467,308,357 ₫ | $109025.8188 |
| **gemini-4-helium** | 50 | 349,402,596 | 28,951,758 | 6,568,071,977 | 6,946,426,331 | 94.9% | $1233.8482 | 31,339,729 ₫ | $9359.5017 |
| **opencode-go/glm-5.4** | 3 | 10,057,388 | 1,067,352 | 235,725,086 | 246,849,826 | 95.9% | $80.0652 | 2,033,656 ₫ | $268.7266 |
| **opencode-go/glm-5.3** | 1 | 103,795 | 10,607 | 1,377,024 | 1,491,426 | 93.0% | $0.5500 | 13,970 ₫ | $1.5698 |
| **opencode-go/deepseek-v4-pro** | 1 | 0 | 0 | 0 | 0 | 0.0% | $0.0000 | 0 ₫ | $0.0000 |
| **opencode-go/mimo-v2.6-pro** | 1 | 0 | 0 | 0 | 0 | 0.0% | $0.0000 | 0 ₫ | $0.0000 |
| **opencode-go/deepseek-v4.1-flash** | 46 | 125,200,681 | 11,513,630 | 2,387,207,698 | 2,523,922,009 | 95.0% | $32.3262 | 821,087 ₫ | $348.0112 |
| **opencode-go/gpt-5.6-luna** | 56 | 32,444,410 | 4,912,707 | 1,007,421,517 | 1,044,778,634 | 96.9% | $27.8345 | 707,002 ₫ | $180.7256 |
| **opencode-go/minimax-m3.1-flash** | 5 | 69 | 9,490 | 1,955,840 | 1,965,399 | 100.0% | $0.0505 | 1,283 ₫ | $0.3521 |
| **opencode-go/gpt-6-luna** | 1 | 0 | 0 | 0 | 0 | 0.0% | $0.0000 | 0 ₫ | $0.0000 |
| **opencode-go/hy4-flash** | 4 | 9,769,676 | 1,031,730 | 223,599,581 | 234,400,987 | 95.8% | $1.6139 | 40,991 ₫ | $14.7584 |
| **minimax-coding-plan/MiniMax-M4** | 2 | 6,477,986 | 185,842 | 37,488,224 | 44,152,052 | 85.3% | $0.0000 | 0 ₫ | $0.0000 |
| **lan/qwen4-coding** | 18 | 5,359,238 | 733,972 | 143,898,413 | 149,991,623 | 96.4% | $0.0000 | 0 ₫ | $0.0000 |

## 2. Task Execution Matrix

| Task ID | Agent Persona | Model | Effort | Complexity | Status | Progress | Cost (USD) | Depends On | Scope |
|---|---|---|---|---|---|---|---|---|---|
| `SPEC-PB-V32` | `spec-engineer` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $34.6686 | None | docs/specs/local-moe-scale-and-silent-rag.spec.md |
| `PLAN-PB-V32` | `task-planner` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $34.6686 | SPEC-PB-V32 | docs/plans/local-moe-scale-and-silent-rag.plan.md |
| `TASK-V32-01` | `builder` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $34.6686 | PLAN-PB-V32 | PG batch sync (root+branch), BIGINT/TEXT DDL, pg_trgm GIN, CLI timeout: store.py, db.py, tenant_manager.py, main.py |
| `TASK-V32-02` | `builder` | `gemini-4-hydrogen` | `medium` | `medium` | `completed` | 100% | $17.3343 | PLAN-PB-V32 | graphifyy>=0.9 relative path mapping & vendored asset filter: extractor_registry.py |
| `TASK-V32-03` | `builder` | `gemini-4-hydrogen` | `medium` | `medium` | `completed` | 100% | $17.3343 | PLAN-PB-V32 | Silent RAG PB_DOC_SYNC_GRAPHIFY toggle & 5x embed dedup: embed.py, hsg.py, routes/sources.py |
| `TASK-V32-04` | `test-engineer` | `gemini-4-hydrogen` | `medium` | `medium` | `completed` | 100% | $17.3343 | TASK-V32-01, TASK-V32-02, TASK-V32-03 | Wave 1 tests & CP-1 baseline regression: tests/test_pg_scale_and_silent_rag.py |
| `TASK-V32-05` | `builder` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $34.6686 | TASK-V32-04 | OllamaAdapter.chat_stream(), RAG Context Budgeter, diverse search_nodes: ai/ollama.py, ai/runtime_settings.py |
| `TASK-V32-06` | `builder` | `gemini-4-hydrogen` | `high` | `medium` | `completed` | 100% | $17.3343 | TASK-V32-05 | SSE endpoints /pm/search/stream & /pm/generate-doc/stream with disconnect cancel: server/routes/pm.py |
| `TASK-V32-07` | `builder` | `gemini-4-hydrogen` | `high` | `medium` | `completed` | 100% | $17.3343 | TASK-V32-05 | Copilot progressive Markdown SSE UI & Silent RAG hiding: static/modules/pm_copilot.js, static/style.css |
| `TASK-V32-08` | `test-engineer` | `gemini-4-hydrogen` | `medium` | `medium` | `completed` | 100% | $17.3343 | TASK-V32-06, TASK-V32-07 | Wave 2 streaming, disconnect & context budget tests + CP-2: tests/test_local_moe_streaming.py |
| `TASK-V32-09` | `builder` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $34.6686 | TASK-V32-08 | BA LLM-assisted legacy doc extractor (auto|deterministic|llm): ba_rtm.py, routes/ba.py, ba_workspace.js |
| `TASK-V32-10` | `builder` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $34.6686 | TASK-V32-08 | Cold-start blind-spot audit & code-to-doc synthesizer: blind_spot_analyzer.py, routes/kb.py |
| `TASK-V32-11` | `builder` | `gemini-4-hydrogen` | `high` | `medium` | `completed` | 100% | $17.3343 | TASK-V32-08 | QC per-testcase symbol grounding & Sanity Validator: qc_uat.py, routes/qa_uat.py |
| `TASK-V32-12` | `test-engineer` | `gemini-4-hydrogen` | `medium` | `medium` | `completed` | 100% | $17.3343 | TASK-V32-09, TASK-V32-10, TASK-V32-11 | Wave 3 BA/KB/QC tests & CP-3: tests/test_ba_llm_extract_and_blind_spots.py, tests/test_qc_sanity_validator.py |
| `TASK-V32-13` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $56.4818 | TASK-V32-12 | OWASP/RBAC/M9 ACL/XSS/Secret audit + full regression -> docs/security/local-moe-scale-and-silent-rag.security.md |
| `TASK-V32-14A` | `builder` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $34.6686 | TASK-V32-13 | Remediate V32-SEC-01,02,04,06: routes/ba.py, routes/qa_uat.py, qc_uat.py, routes/kb.py, blind_spot_analyzer.py |
| `TASK-V32-14B` | `builder` | `gemini-3.8-flash` | `high` | `medium` | `completed` | 100% | $34.6686 | TASK-V32-13 | Remediate V32-SEC-03,05,06: routes/pm.py, pm_copilot.js, .gitignore, projectbrain.toml, tests |
| `TASK-V32-15` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $56.4818 | TASK-V32-14A, TASK-V32-14B | Re-verify all 6 findings -> GO sign-off in docs/security/local-moe-scale-and-silent-rag.security.md |
| `TASK-UX-01` | `builder` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $34.6686 | None | De-clutter header/Overview, add Quick Start, Help Drawer & KB Blind-Spot UI: index.html, style.css, help_guide.js, kb_blind_spots.js |
| `TASK-UX-02` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $34.6686 | None | Progressive Upload dropzone, fix vv1.0.0 bug & honest Copilot status: doc_hub.js, pm_copilot.js, doc_scope_picker.js |
| `TASK-UX-03` | `builder` | `gemini-4-neon` | `medium` | `medium` | `completed` | 100% | $34.6686 | None | Create USER_GUIDE_VI.md, DEPLOYMENT_LOCAL_OLLAMA_POSTGRES.md & update README.md |
| `OC-SPEC-01` | `spec-engineer` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-PLAN-01` | `task-planner` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-BUILD-01` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-BUILD-02` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-BUILD-03` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-BUILD-04` | `builder` | `gemini-4-hydrogen` | `medium` | `medium` | `completed` | 100% | $6.9612 | None |  |
| `OC-BUILD-05` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-DOC-01` | `doc-generator` | `gemini-3.8-flash` | `medium` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-BUILD-06` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-BUILD-07` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-DOC-02` | `doc-generator` | `gemini-3.8-flash` | `medium` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-TEST-01` | `test-engineer` | `gemini-4-hydrogen` | `high` | `medium` | `completed` | 100% | $6.9612 | None |  |
| `OC-TEST-02` | `test-engineer` | `gemini-3.8-flash` | `medium` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-REV-01` | `code-reviewer` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-SEC-01` | `security-auditor` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $16.7793 | None |  |
| `OC-FIX-01` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-FIX-02` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-FIX-03` | `test-engineer` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-SEC-FIX-01` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-SEC-FIX-02` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-SEC-FIX-03` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-SEC-FIX-04` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `OC-SMOKE-LIVE` | `scout` | `minimax-coding-plan/MiniMax-M4` | `high` | `medium` | `failed` | 25% | $0.0000 | None |  |
| `OC-SMOKE-LIVE-2` | `scout` | `minimax-coding-plan/MiniMax-M4` | `high` | `medium` | `completed` | 100% | $0.0000 | None |  |
| `B5a-T0` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0a-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `H0-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0a-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0a-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0a-WIRE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `H0-V` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T5` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T5` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T8` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T6` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T6` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T7` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T5` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T8` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T7` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-T9` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T6` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0b-WIRE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T7` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T8` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B0-V` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T9` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T9` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T10` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-T11` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B1-V` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T10` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-T11` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `B1-FIX` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-DOC` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5a-V` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `H1-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B5b-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `SPEC-GES-GATEWAY` | `spec-engineer` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $136.8553 | None | docs/specs/ges-odc-gateway-ecosystem.spec.md |
| `PLAN-GES-GATEWAY` | `task-planner` | `opencode-go/glm-5.4` | `high` | `high` | `completed` | 100% | $73.7532 | None | docs/plans/ges-odc-gateway-ecosystem.plan.md |
| `GES-01` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | core/db.py,core/tenant_manager.py,core/config.py |
| `GES-04-05-06` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | gateway/validators.py,gateway/dlp.py,gateway/presets.py |
| `GES-07` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.6357 | None | gateway/upstream_pool.py |
| `GES-08` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.6357 | None | gateway/quota.py |
| `GES-02-03` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | gateway/{__init__,db_tx,schema,config}.py,migrations/016_ges_odc_gateway_ecosystem.sql |
| `GES-09-10` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | gateway/offboarding.py,gateway/oauth_service.py |
| `GES-13-14-15` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | ai/runtime_settings.py,routes/kb.py,doc_scope_engine.py,routes/sources.py,routes/plugins_v3.py,routes/qa_uat.py |
| `GES-12` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | server/routes/auth.py |
| `GES-20-22` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | server/routes/oauth_broker.py,server/routes/pm_team.py |
| `GES-33` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | gateway/onboarding.py,routes/onboarding_hub.py,modules/onboarding_hub.js |
| `GES-46` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $75.1469 | None | deploy/ges/*,.gitignore |
| `GES-11-21` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | gateway/proxy.py,routes/gateway_v1.py |
| `GES-23` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | routes/admin_gateway.py |
| `GES-25` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | server/api.py |
| `GES-26` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | ai/runtime_settings.py |
| `GES-16` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | tests/ges_helpers.py,tests/ges_mock_upstream.py |
| `GES-34` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $75.1469 | None | static/{index.html,app.js,style.css},static/modules/persona_nav.js |
| `GES-40` | `test-engineer` | `opencode-go/hy4-flash` | `high` | `medium` | `cancelled` | 25% | $1.5780 | None | tests/test_ges_hierarchical_iam.py |
| `GES-41` | `test-engineer` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | tests/test_ges_oauth_broker.py |
| `GES-42` | `test-engineer` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.6357 | None | tests/test_ges_gateway_proxy.py |
| `GES-43` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | tests/test_ges_airgap_dlp_audit.py |
| `GES-45` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $136.8553 | None | docs/security/ges-odc-gateway-ecosystem.security_audit.md |
| `GES-47` | `builder` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $136.8553 | None | SEC-01..06,10,11 remediated + all 4 GES suites green |
| `GES-48` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | docs/reports/ges-odc-deploy-smoke.md |
| `GES-S1-S2` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | gateway/{schema,config,presets,upstream_pool,proxy}.py |
| `GES-S3-API` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | routes/admin_gateway.py,routes/pm_team.py |
| `GES-S4-UI` | `ui-builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.6357 | None | static/modules/admin_gateway_console.js,static/modules/pm_team_workbench.js,static/style.css |
| `GES-S5-TESTS` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | tests/test_ges_live_sessions_queue.py |
| `GES-S6-DEPLOY` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | docs/reports/ges-odc-deploy-smoke.md |
| `GES-AUTOSPLIT` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | main.py,graphify_engine/extractor.py,tests/test_ges_autosplit_sync.py |
| `GES-CIT-BE` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | routes/pm.py,routes/sources.py,tests/test_ges_copilot_citations.py |
| `GES-CIT-UI` | `ui-builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.6357 | None | static/modules/pm_copilot.js,static/style.css |
| `GES-MCP-PARSE` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $0.9707 | None | ai/mcp.py |
| `CODEVISTA-LIVE-TEST` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | CodeVista v2.4.5 Gateway + MCP E2E on hospital-suite |
| `INGEST-DOCS-SHARED` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | hospital-suite shared root & docs/ |
| `INGEST-DOCS-ZALO-REPOS` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | hospital-suite zalo-mini-app & repo docs |
| `INGEST-HS-OV` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | dsf-health-sale & hospital-overview code + docs |
| `GES-ROLES-BE` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | gateway/{default_roles_seed.json,role_catalog.py,schema.py},core/db.py,routes/{admin_gateway,pm_team}.py,tests/test_ges_role_catalog.py |
| `GES-ROLES-UI` | `ui-builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $5.3348 | None | static/modules/{admin_gateway_console,pm_team_workbench}.js,static/style.css |
| `GES-VIS-FIX` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None | routes/graphify.py,graphify_engine/doc_versioning.py,static/index.html,static/modules/doc_hub.js,.env.ges |
| `GES-MCP-ROLES-BE` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $136.8553 | None | gateway/{default_roles_seed.json,role_catalog.py,presets.py},routes/{admin_gateway,pm_team,onboarding_hub}.py,tests/test_ges_role_mcp_binding.py |
| `GES-MCP-ROLES-UI` | `ui-builder` | `opencode-go/gpt-5.6-luna` | `high` | `medium` | `cancelled` | 25% | $7.3730 | None | static/modules/{admin_gateway_console,pm_team_workbench}.js,static/style.css |
| `UX-SHELL-NAV` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `UX-ADMIN-PM-SIMPLIFY` | `ui-builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `GES-DEPLOY-VERIFY` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `FIX-PERM-SHELL` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `FIX-SEED-TOKEN-UX` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `QA-FIX-CLIPBOARD-SHELL` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `QA-FIX-BACKEND-STREAM` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `RES-HINDSIGHT-REPO` | `scout` | `gemini-4-helium` | `medium` | `medium` | `completed` | 100% | $3.1971 | None |  |
| `RES-PB-ARCH` | `codebase-researcher` | `opencode-go/glm-5.4` | `high` | `medium` | `completed` | 100% | $6.3120 | None |  |
| `GES-64K-COMPACTOR` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `SPEC-M8V2` | `spec-engineer` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $6.3943 | None | docs/specs/m8-v2-hindsight-self-learning.spec.md |
| `PLAN-M8V2` | `task-planner` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $6.3943 | None | docs/plans/m8-v2-hindsight-self-learning.plan.md |
| `BUILD-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | 017_m8_v2_self_learning.sql,core/db.py,core/tenant_manager.py |
| `BUILD-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | v31_contracts.py,security_guards.py,memory/hsg.py,memory/decay.py |
| `BUILD-03` | `builder` | `gemini-4-helium` | `xhigh` | `medium` | `completed` | 100% | $3.1971 | None | mistake_consolidator.py |
| `FIX-REAL-APP-BUGS` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `BUILD-04` | `builder` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $3.1971 | None | learning_engine.py,brain_consumer_plugins.py |
| `BUILD-05` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | runtime_settings.py,server/api.py |
| `BUILD-06` | `builder` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $3.1971 | None | routes/learning.py,routes/client_kit.py |
| `BUILD-07` | `builder` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $3.1971 | None | ai/mcp.py,learning_hub.js |
| `TEST-M8V2` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $3.1971 | None | tests/test_m8_v2_hindsight_self_learning.py,docs/reports/test_report.json |
| `REVIEW-M8V2` | `code-reviewer` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $6.3943 | None | docs/reviews/review_signoff.md |
| `SEC-M8V2` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $11.7956 | None | docs/security/m8-v2-hindsight-self-learning.security_audit.md |
| `SEC-FIX-01` | `builder` | `gemini-4-carbon` | `-` | `medium` | `completed` | 100% | $11.7956 | None | mistake_consolidator.py,living_pitfalls.py |
| `SEC-FIX-02` | `builder` | `gemini-4-carbon` | `-` | `medium` | `completed` | 100% | $11.7956 | None | security_guards.py,memory/hsg.py |
| `SEC-FIX-03` | `builder` | `gemini-4-carbon` | `-` | `medium` | `completed` | 100% | $11.7956 | None | ai/mcp.py,routes/learning.py,routes/client_kit.py |
| `COPILOT-CHAT-BE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | src/projectbrain/server/routes/pm.py,src/projectbrain/ai/runtime_settings.py,tests/test_ges_copilot_multiturn_learning.py |
| `COPILOT-CHAT-UI` | `ui-builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `INV-PG-REG` | `debugger` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | PG16 DDL/SQL & full regression audit |
| `INV-LOOP-STRESS` | `debugger` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | Multi-iteration duplicate/paraphrase/VI/LLM-quirks audit |
| `INV-E2E-UI` | `debugger` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $60.8154 | None | Live lifespan, REST, MCP & JS/Backend contract audit |
| `H-P6-EVAL-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `COPILOT-CODE-RAG-BE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `COPILOT-CODE-RAG-UI` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None |  |
| `FIX-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | src/projectbrain/core/tenant_manager.py,src/projectbrain/core/db.py,src/projectbrain/utils/text.py |
| `FIX-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None | src/projectbrain/graphify_engine/mistake_consolidator.py,src/projectbrain/graphify_engine/living_pitfalls.py |
| `FIX-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | src/projectbrain/graphify_engine/learning_engine.py,src/projectbrain/memory/hsg.py |
| `FIX-04` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None | role_catalog.py,default_roles_seed.json,mcp.py,runtime_settings.py,test_ges_role_mcp_binding.py |
| `FIX-05` | `builder` | `gemini-4-helium` | `-` | `medium` | `running` | 20% | $60.8154 | None | routes/learning.py,learning_hub.js |
| `H-P6-EVAL-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `COPILOT-CODE-RAG-VERIFY` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `H-P6-OBS-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `TEST-STRESS-M8V2` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $3.1971 | None | tests/test_m8_v2_hindsight_self_learning.py,tests/test_m8_v2_stress_and_duplicates.py,docs/reports/test_report.json |
| `H-P6-EVAL-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `B-P6-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B-P6-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `H-P6-EVAL-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `H-P6-EVAL-T5` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B-P6-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `H-P6-EVAL-CI` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `COPILOT-SPLIT-LAYOUT-UI` | `ui-builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `COPILOT-SPLIT-LAYOUT-VERIFY` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `MIG-W4-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B-P6-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `OPS-P6-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `B-P6-WIRE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `OPS-P6-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `OPS-P6-DOC` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `SPEC-GES-AUTOMATION` | `spec-engineer` | `gemini-4-carbon` | `-` | `high` | `completed` | 100% | $136.8553 | None | docs/specs/ges-live-graph-and-workflows.spec.md |
| `PLAN-GES-AUTOMATION` | `task-planner` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $75.1469 | SPEC-GES-AUTOMATION | docs/plans/ges-live-graph-and-workflows.plan.md,docs/plans/ges-live-graph-and-workflows.todo.md |
| `P1-05` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P1-06` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P1-04` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P1-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P1-09` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P1-07` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | src/projectbrain/graphify_engine/build_runner.py |
| `P1-08` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P1-10` | `builder` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $75.1469 | None | graphify.py,api.py,index.html,app.js |
| `P1-11` | `test-engineer` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $37.5735 | None | tests/test_ges_ui_graph_builder.py |
| `P1-12` | `test-engineer` | `gemini-4-helium` | `-` | `high` | `completed` | 100% | $37.5735 | None | docs/reports/phase1_test_report.json |
| `P1-13` | `code-reviewer` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $75.1469 | None | docs/reviews/phase1_review_signoff.md |
| `P1-14` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $136.8553 | None | docs/security/phase1_security_audit.md |
| `P1-HARDEN` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-04` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-05` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | src/projectbrain/workflows/lease.py |
| `P2-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-06` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-09` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-08` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | src/projectbrain/workflows/store.py,src/projectbrain/workflows/dag_engine.py |
| `P2-11` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-12-DAG` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-12-RUNNER` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-13` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | tests/test_wf_security.py |
| `P2-14` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-15` | `code-reviewer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P2-16` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $136.8553 | None | docs/security/phase2_security_audit.md |
| `H-C1-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `H-C4-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `H-C1-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `P2-HARDEN` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `H-C1-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `P3-05` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `P3-01` | `ui-builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | src/projectbrain/server/static/modules/workflow_canvas.js |
| `H-C1-T4` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `H-C1-PARITY` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `P3-06` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `FE-GC-WIRE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `P3-08` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `FE-GC-FIXES` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $121.6308 | None |  |
| `P3-09` | `code-reviewer` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $75.1469 | None | docs/reviews/phase3_review_signoff.md |
| `P3-10` | `security-auditor` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $140.1840 | None | docs/security/phase3_security_audit.md |
| `P4-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P4-03` | `builder` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $136.8553 | None | src/projectbrain/workflows/session_vault.py |
| `P3-HARDEN` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P4-06` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P4-09` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `P4-11` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $136.8553 | None | docs/security/phase4_security_audit.md |
| `P4-10` | `code-reviewer` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $75.1469 | None | docs/reviews/phase4_review_signoff.md |
| `P4-HARDEN` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-01` | `spec-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | Spec, Plan and To-Do Board for ges-doc-taxonomy-and-iam-consolidation |
| `D-04` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-05` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-06` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-10` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-12` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-07` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | src/projectbrain/graphify_engine/doc_folders.py |
| `D-08` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-09` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-11` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-13` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `blocked` | 95% | $75.1469 | None |  |
| `D-16` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $136.8553 | None | docs/security/doc_taxonomy_iam_security_audit.md |
| `D-15` | `code-reviewer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-14` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `D-HARDEN` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-01` | `spec-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-06` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-05` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-04` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-08` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-07` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-09` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-10-E2E` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-10` | `security-auditor` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `S-HARDEN` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `C-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `C-02` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `C-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `T-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `T-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `T-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `M-01` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `M-02` | `doc-generator` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `K-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `K-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `K-04` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `CV-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `PB-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `L-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `L-02` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `L-03` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `L-04` | `doc-generator` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `O-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `O-02` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `DOC-01` | `doc-generator` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `SANITIZE-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-00` | `spec-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-04` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-05` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-08` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-06` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-07` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-09` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-10` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-11` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `STG-W1-3427` | `builder` | `gemini-4-helium` | `xhigh` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `STG-W1-4852` | `builder` | `gemini-4-helium` | `xhigh` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `STG-W1-3599` | `builder` | `gemini-4-helium` | `xhigh` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `STG-W1-4743` | `builder` | `gemini-4-helium` | `xhigh` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `STG-W1-1340` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `STG-W1-4659` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `W-12` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-13` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `failed` | 100% | $75.1469 | None |  |
| `W-13-FIX` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None | BUG-01, BUG-02, AUDIT-01 + 16-suite pytest regression |
| `W-14` | `security-auditor` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `W-14-TEST` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $75.1469 | None |  |
| `STG-W2-4592` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.6357 | None |  |
| `STG-W2-4720` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.6357 | None |  |
| `STG-W2-3549` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.6357 | None |  |
| `STG-W2-1957` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `STG-W2-4803` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `STG-W2-3766` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $37.5735 | None |  |
| `STG-W3-4630` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $1.4520 | None |  |
| `STG-W3-3603` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $1.4520 | None |  |
| `STG-W3-3756` | `builder` | `opencode-go/gpt-5.6-luna` | `high` | `medium` | `completed` | 100% | $4.3297 | None |  |
| `STG-W3-4736` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $21.4639 | None |  |
| `STG-W3-5125` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $21.4639 | None |  |
| `STG-W3-4749` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $21.4639 | None |  |
| `STG-W4-4053` | `security-auditor` | `gemini-4-carbon` | `high` | `medium` | `running` | 15% | $82.8207 | None |  |
| `STG-W4-4632` | `builder` | `opencode-go/gpt-5.6-luna` | `high` | `medium` | `completed` | 100% | $4.3297 | None |  |
| `STG-W4-3619` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $1.4520 | None |  |
| `STG-W4-3615` | `builder` | `opencode-go/gpt-5.6-luna` | `high` | `medium` | `cancelled` | 25% | $4.3297 | None |  |
| `STG-W4-3544` | `builder` | `lan/qwen4-coding` | `-` | `medium` | `completed` | 100% | $0.0000 | None |  |
| `STG-W6-3425-3301` | `debugger` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $82.8207 | None |  |
| `STG-W7-4546` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $42.9278 | None |  |
| `SPEC-HYBRID-CACHE-P1P2` | `spec-engineer` | `gemini-4-carbon` | `-` | `high` | `completed` | 100% | $82.8207 | None | docs/specs/hybrid-caching-phase1-2.spec.md |
| `PLAN-HYBRID-CACHE-P1P2` | `task-planner` | `gemini-4-carbon` | `-` | `high` | `completed` | 100% | $16.4800 | None | docs/plans/hybrid-caching-phase1-2.plan.md |
| `SPEC-QC-TRANS-TPL` | `spec-engineer` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $3.8440 | None | docs/specs/qc_compare_translation_templates.spec.md |
| `PLAN-QC-TRANS-TPL` | `task-planner` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $3.8440 | None | docs/plans/qc_compare_translation_templates.plan.md |
| `BUILD-DB` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $3.8440 | None | 021 SQL, db.py, tenant_manager.py |
| `BUILD-TPL-ENGINE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $3.8440 | None | template_hub.py |
| `BUILD-TRANSLATE-ENGINE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $3.8440 | None | translator.py |
| `BUILD-AI-TPL-FIX` | `builder` | `gemini-4-carbon` | `-` | `medium` | `completed` | 100% | $6.1184 | None | runtime_settings.py, routes/pm.py, security_guards.py, presets.py, routes/auth.py |
| `BUILD-TPL-ROUTES` | `builder` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $1.9220 | None | routes/templates.py, routes/docs_governance.py |
| `BUILD-TRANSLATE-ROUTES` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $3.8440 | None | routes/translate.py |
| `BUILD-QC-ROUTES` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $3.8440 | None |  |
| `BUILD-UI-SHELL` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $3.8440 | None |  |
| `TEST-01` | `test-engineer` | `gemini-4-helium` | `-` | `medium` | `running` | 10% | $1.9220 | None | tests/test_qc_compare.py |
| `TEST-02` | `test-engineer` | `gemini-4-helium` | `-` | `medium` | `running` | 10% | $1.9220 | None | tests/test_translator_studio.py |
| `TEST-03` | `test-engineer` | `gemini-4-helium` | `-` | `medium` | `running` | 10% | $1.9220 | None | tests/test_template_hub.py |

## 2c. OpenCode Go CLI Execution Ledger

**1-Shot Failovers Triggered:** `96`

| Job ID | Task ID | Model | Effort | Status | Attempts | Failover | Duration (ms) | Tokens | Multiplier | Cost (USD) | Artifact |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `oc-20261225-034716-fce068` | `BUILD-QC-COMPARE-ENGINE` | `opencode-go/gpt-5.6-luna` | `high` | `failed` | 2 | `lan/qwen4-coding (timed_out)` | 619861 | 0 | x1 | $0.0000 | `-` |
| `oc-20261225-033349-852cba` | `SCOUT-02` | `opencode-go/gpt-6-luna` | `high` | `failed` | 2 | `opencode-go/hy4-flash (rate_limit)` | 42319 | 0 | x1 | $0.0000 | `-` |
| `oc-20261223-131920-db8f6f` | `AUDIT-BATCH-2` | `opencode-go/glm-5.4` | `high` | `queued` | 1 | `-` | 0 | 0 | x1 | $0.0000 | `-` |
| `oc-20261223-131915-963bdf` | `AUDIT-BATCH-1` | `opencode-go/deepseek-v4-pro` | `high` | `queued` | 1 | `-` | 0 | 0 | x1 | $0.0000 | `-` |
| `oc-20261223-085036-82c413` | `P1-EDGE-01` | `lan/qwen4-coding` | `-` | `cancelled` | 1 | `-` | 434906 | 145,608 | x1 | $0.0000 | `-` |
| `oc-20261223-082445-787736` | `wave20-op-4780` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 329678 | 298,294 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261223-082445-787736.md` |
| `oc-20261223-081322-b1bdb7` | `CACHE-AUDIT-BE` | `opencode-go/mimo-v2.6-pro` | `-` | `failed` | 2 | `opencode-go/minimax-m4 (rate_limit)` | 33576 | 0 | x1 | $0.0000 | `-` |
| `oc-20261223-073928-0df33f` | `wave19-op-4808` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 548362 | 555,127 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261223-073928-0df33f.md` |
| `oc-20261223-065117-9b0b15` | `wave18-op-4582` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 498529 | 500,585 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261223-065117-9b0b15.md` |
| `oc-20261223-061606-def3fa` | `wave17-op-4641` | `opencode-go/minimax-m3.1-flash` | `high` | `failed` | 2 | `opencode-go/gpt-5.6-luna (rate_limit)` | 44021 | 0 | x1 | $0.0000 | `-` |
| `oc-20261223-061605-ec2ce8` | `wave17-op-4005` | `opencode-go/minimax-m3.1-flash` | `high` | `failed` | 2 | `opencode-go/gpt-5.6-luna (rate_limit)` | 42831 | 0 | x1 | $0.0000 | `-` |
| `oc-20261223-061605-476f25` | `wave17-op-3713` | `opencode-go/gpt-5.6-luna` | `high` | `failed` | 2 | `lan/qwen4-coding (timed_out)` | 625978 | 191,813 | x1 | $0.0000 | `-` |
| `oc-20261223-061604-b100d2` | `wave17-op-4783` | `opencode-go/gpt-5.6-luna` | `high` | `failed` | 2 | `lan/qwen4-coding (timed_out)` | 627944 | 173,631 | x1 | $0.0000 | `-` |
| `oc-20261223-053241-e443a2` | `wave16-op-4814` | `opencode-go/gpt-5.6-luna` | `high` | `failed` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 688760 | 6,224,621 | x1 | $0.0890 | `-` |
| `oc-20261223-053241-eea4f6` | `wave16-op-4633` | `opencode-go/gpt-5.6-luna` | `high` | `failed` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 753678 | 2,904,422 | x1 | $0.0551 | `-` |
| `oc-20261223-053240-150638` | `wave16-op-4544` | `opencode-go/deepseek-v4.1-flash` | `high` | `failed` | 2 | `lan/qwen4-coding (timed_out)` | 705342 | 835,635 | x1 | $0.0117 | `-` |
| `oc-20261223-053240-851080` | `wave16-op-4346` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 661733 | 557,340 | x1 | $0.0076 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261223-053240-851080.md` |
| `oc-20261223-035215-aaa7ce` | `wave15-op-3563` | `opencode-go/minimax-m3.1-flash` | `high` | `failed` | 2 | `opencode-go/gpt-5.6-luna (rate_limit)` | 119946 | 376,222 | x1 | $0.0103 | `-` |
| `oc-20261223-035215-9d7631` | `wave15-op-3799` | `opencode-go/minimax-m3.1-flash` | `high` | `failed` | 2 | `opencode-go/gpt-5.6-luna (rate_limit)` | 143587 | 1,219,975 | x1 | $0.0296 | `-` |
| `oc-20261223-035214-a0cc21` | `wave15-op-3834` | `opencode-go/minimax-m3.1-flash` | `high` | `failed` | 2 | `opencode-go/gpt-5.6-luna (rate_limit)` | 120348 | 369,202 | x1 | $0.0106 | `-` |
| `oc-20261223-035214-fcd67a` | `wave15-op-3431` | `opencode-go/gpt-5.6-luna` | `high` | `failed` | 2 | `lan/qwen4-coding (timed_out)` | 627751 | 402,851 | x1 | $0.0000 | `-` |
| `oc-20261223-030008-7e59ca` | `STG-W14-4778-KANBAN` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1206160 | 6,953,502 | x1 | $0.1803 | `-` |
| `oc-20261223-030008-35741a` | `STG-W14-4390` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1205994 | 5,026,305 | x1 | $0.1396 | `-` |
| `oc-20261223-030007-f9b84f` | `STG-W14-4707` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1206270 | 11,618,210 | x1 | $0.2805 | `-` |
| `oc-20261223-030007-9be030` | `STG-W14-4754` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1205908 | 3,226,967 | x1 | $0.0762 | `-` |
| `oc-20261223-021510-6ff506` | `STG-W13-4833` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1205649 | 11,305,880 | x1 | $0.2434 | `-` |
| `oc-20261223-021509-399b40` | `STG-W13-4779` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1205951 | 2,730,602 | x1 | $0.0966 | `-` |
| `oc-20261223-021509-acdd22` | `STG-W13-4879` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1205014 | 4,787,715 | x1 | $0.1354 | `-` |
| `oc-20261223-021508-b12c32` | `STG-W13-4918` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1208206 | 6,337,701 | x1 | $0.1474 | `-` |
| `oc-20261223-013505-ea3d4c` | `STG-W12-4988` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1202395 | 14,638,887 | x1 | $0.3055 | `-` |
| `oc-20261223-013504-f2d662` | `STG-W12-4982` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1202389 | 12,890,759 | x1 | $0.3052 | `-` |
| `oc-20261223-013504-64b358` | `STG-W12-4942` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1202646 | 13,208,016 | x1 | $0.2812 | `-` |
| `oc-20261223-013503-080e30` | `STG-W12-4990` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1202547 | 5,068,047 | x1 | $0.1162 | `-` |
| `oc-20261223-005551-0d21bd` | `STG-W11-4948` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1204430 | 10,718,955 | x1 | $0.1958 | `-` |
| `oc-20261223-005550-84f427` | `STG-W11-4962` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1205655 | 16,223,661 | x1 | $0.1626 | `-` |
| `oc-20261223-005550-e7aa70` | `STG-W11-4980` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1204433 | 4,792,535 | x1 | $0.0955 | `-` |
| `oc-20261223-005549-06fb9a` | `STG-W11-4974` | `opencode-go/deepseek-v4.1-flash` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1205977 | 4,788,748 | x2 | $0.1189 | `-` |
| `oc-20261222-193909-a13f6d` | `STG-W9-4785` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1206032 | 10,318,866 | x1 | $0.1625 | `-` |
| `oc-20261222-193908-3a0e02` | `STG-W9-4870` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1207334 | 6,364,905 | x1 | $0.1088 | `-` |
| `oc-20261222-193908-9bec6e` | `STG-W9-4884` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1207345 | 5,376,884 | x1 | $0.1155 | `-` |
| `oc-20261222-193907-76c0a8` | `STG-W9-4518` | `opencode-go/deepseek-v4.1-flash` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1207861 | 3,695,476 | x1 | $0.0539 | `-` |
| `oc-20261222-185349-9a50d4` | `STG-W8-4760` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 747509 | 1,269,449 | x1 | $0.0186 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-185349-9a50d4.md` |
| `oc-20261222-185349-e120d3` | `STG-W8-4851` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1201525 | 12,762,929 | x1 | $0.1722 | `-` |
| `oc-20261222-185348-06c10e` | `STG-W8-4885` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1201735 | 8,344,879 | x1 | $0.1175 | `-` |
| `oc-20261222-185348-ac2b31` | `STG-W8-4972` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 359400 | 4,060,762 | x1 | $0.0543 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-185348-ac2b31.md` |
| `oc-20261222-181251-40b708` | `STG-W7-2125` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 585238 | 652,797 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-181251-40b708.md` |
| `oc-20261222-181251-22fbec` | `STG-W7-3545` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 345933 | 3,821,691 | x1 | $0.0512 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-181251-22fbec.md` |
| `oc-20261222-181250-422c0f` | `STG-W7-4546` | `opencode-go/gpt-5.6-luna` | `high` | `failed` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 871466 | 6,092,667 | x1 | $0.1264 | `-` |
| `oc-20261222-172528-0bfd03` | `STG-W6-3628` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 678458 | 397,409 | x1 | $0.0089 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-172528-0bfd03.md` |
| `oc-20261222-172527-828964` | `STG-W6-4591` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1204392 | 9,647,798 | x1 | $0.1735 | `-` |
| `oc-20261222-172527-e7b010` | `STG-W6-3378` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1204612 | 12,124,427 | x1 | $0.1846 | `-` |
| `oc-20261222-163839-935e95` | `STG-W5-3543` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 760529 | 1,119,062 | x1 | $0.0192 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-163839-935e95.md` |
| `oc-20261222-163839-7cf011` | `STG-W5-3542` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1203657 | 35,419,043 | x1 | $0.5222 | `-` |
| `oc-20261222-163838-a7428f` | `STG-W5-3477` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1203451 | 16,071,932 | x1 | $0.2109 | `-` |
| `oc-20261222-163838-3cc7b7` | `STG-W5-3671` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1203525 | 17,909,504 | x1 | $0.2378 | `-` |
| `oc-20261222-155455-e8e9c5` | `STG-W4-3544` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 501288 | 1,045,065 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-155455-e8e9c5.md` |
| `oc-20261222-155455-8c7e82` | `STG-W4-3615` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1124791 | 9,780,583 | x1 | $0.1846 | `-` |
| `oc-20261222-155454-70b6f9` | `STG-W4-3619` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 424379 | 3,155,193 | x1 | $0.0437 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-155454-70b6f9.md` |
| `oc-20261222-155453-581a09` | `STG-W4-4632` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1125742 | 7,741,071 | x1 | $0.1670 | `-` |
| `oc-20261222-151740-11c6b0` | `STG-W3-3756` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 465312 | 2,293,945 | x1 | $0.0289 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-151740-11c6b0.md` |
| `oc-20261222-151729-591327` | `STG-W3-4736` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1102155 | 21,187,643 | x1 | $0.3372 | `-` |
| `oc-20261222-151728-073fc3` | `STG-W3-3756` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1102079 | 13,757,202 | x1 | $0.2447 | `-` |
| `oc-20261222-151728-460431` | `STG-W3-3603` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 256739 | 1,992,800 | x1 | $0.0369 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-151728-460431.md` |
| `oc-20261222-151727-369445` | `STG-W3-4630` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 863746 | 2,108,463 | x1 | $0.0324 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-151727-369445.md` |
| `oc-20261222-143516-defa27` | `STG-W2-1957` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1136503 | 12,732,737 | x1 | $0.2406 | `-` |
| `oc-20261222-143515-b783fa` | `STG-W2-3549` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 416678 | 5,079,738 | x1 | $0.0542 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-143515-b783fa.md` |
| `oc-20261222-143515-56f99b` | `STG-W2-4720` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 952478 | 4,443,904 | x1 | $0.0455 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-143515-56f99b.md` |
| `oc-20261222-143514-8d50c3` | `STG-W2-4592` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 838144 | 1,467,865 | x1 | $0.0231 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-143514-8d50c3.md` |
| `oc-20261222-134727-5ef959` | `STG-W1-4743` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1202225 | 4,394,955 | x1 | $0.0927 | `-` |
| `oc-20261222-134727-c7ad79` | `STG-W1-3599` | `opencode-go/deepseek-v4.1-flash` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1201709 | 6,572,010 | x1 | $0.0665 | `-` |
| `oc-20261222-134726-dded32` | `STG-W1-4852` | `opencode-go/deepseek-v4.1-flash` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1201563 | 5,711,399 | x1 | $0.0717 | `-` |
| `oc-20261222-134726-acc700` | `STG-W1-3427` | `lan/qwen4-coding` | `-` | `failed` | 1 | `-` | 390087 | 256,585 | x1 | $0.0000 | `-` |
| `oc-20261222-041451-55ef87` | `eval-cli-arch` | `opencode-go/glm-5.3` | `high` | `completed` | 1 | `-` | 181416 | 1,491,426 | x1 | $0.5500 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261222-041451-55ef87.md` |
| `oc-20261222-033851-e59d97` | `S-02` | `lan/qwen4-coding` | `-` | `cancelled` | 1 | `-` | 590249 | 112,507 | x1 | $0.0000 | `-` |
| `oc-20261222-013547-8e70d8` | `D-02` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `lan/qwen4-coding (timed_out)` | 628931 | 344,296 | x1 | $0.0014 | `-` |
| `oc-20261221-094440-2d7329` | `P4-12` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 230228 | 370,358 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261221-094440-2d7329.md` |
| `oc-20261221-092935-c9ca5a` | `P4-01` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 581621 | 929,281 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261221-092935-c9ca5a.md` |
| `oc-20261221-083654-10ab89` | `P3-04` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 509604 | 437,842 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261221-083654-10ab89.md` |
| `oc-20261221-073824-bd70cc` | `P2-12-RUNNER` | `opencode-go/hy4-flash` | `high` | `cancelled` | 2 | `lan/qwen4-coding (timed_out)` | 641671 | 948,407 | x1 | $0.0041 | `-` |
| `oc-20261221-072111-62e5ba` | `P2-03` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `lan/qwen4-coding (timed_out)` | 639290 | 204,190 | x1 | $0.0019 | `-` |
| `oc-20261221-072110-20d863` | `P2-01` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 357334 | 271,179 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261221-072110-20d863.md` |
| `oc-20261221-062202-b5cb38` | `P1-08` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `lan/qwen4-coding (timed_out)` | 653012 | 871,146 | x1 | $0.0018 | `-` |
| `oc-20261221-061712-78c140` | `P1-03` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 388489 | 340,137 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261221-061712-78c140.md` |
| `oc-20261221-061711-806393` | `P1-02` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `lan/qwen4-coding (timed_out)` | 651038 | 428,356 | x1 | $0.0069 | `-` |
| `oc-20261221-061711-eedee1` | `P1-01` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 236857 | 87,995 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261221-061711-eedee1.md` |
| `oc-20261221-013812-9f7b06` | `B-P3a-T1-T2` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `lan/qwen4-coding (timed_out)` | 638766 | 303,379 | x1 | $0.0044 | `-` |
| `oc-20261220-163908-6d9223` | `COPILOT-CHAT-UI` | `opencode-go/gpt-5.6-luna` | `high` | `failed` | 2 | `opencode-go/deepseek-v4.1-flash (rate_limit)` | 40628 | 0 | x1 | $0.0000 | `-` |
| `oc-20261220-153445-1aecf7` | `BUILD-03` | `opencode-go/deepseek-v4.1-flash` | `high` | `failed` | 2 | `lan/qwen4-coding (timed_out)` | 625975 | 397,431 | x1 | $0.0000 | `-` |
| `oc-20261220-152237-f194b7` | `SPEC-M8V2` | `opencode-go/glm-5.3` | `high` | `failed` | 2 | `opencode-go/glm-5.4 (rate_limit)` | 300681 | 1,481,705 | x1 | $0.6385 | `-` |
| `oc-20261220-143002-3b9a20` | `QA-SUITE-04` | `opencode-go/gpt-5.6-luna` | `high` | `completed` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1037943 | 13,127,256 | x1 | $0.2322 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-143002-3b9a20.md` |
| `oc-20261220-143002-82cac4` | `QA-SUITE-03` | `opencode-go/deepseek-v4.1-flash` | `high` | `cancelled` | 2 | `lan/qwen4-coding (timed_out)` | 1161286 | 4,515,415 | x1 | $0.0594 | `-` |
| `oc-20261220-143001-83ac7d` | `QA-SUITE-02` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1200645 | 18,176,285 | x1 | $0.3470 | `-` |
| `oc-20261220-143001-37dfbf` | `QA-SUITE-01` | `opencode-go/gpt-5.6-luna` | `high` | `completed` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1000726 | 14,740,118 | x1 | $0.2152 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-143001-37dfbf.md` |
| `oc-20261220-142225-a55225` | `QA-LIB-CDP` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 398924 | 674,087 | x1 | $0.0275 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-142225-a55225.md` |
| `oc-20261220-142225-6abf3b` | `QA-LIB-ACCOUNTS` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 277952 | 1,019,878 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-142225-6abf3b.md` |
| `oc-20261220-140607-fe4412` | `QA-PKG-A` | `opencode-go/deepseek-v4.1-flash` | `high` | `cancelled` | 2 | `lan/qwen4-coding (timed_out)` | 974873 | 3,815,408 | x1 | $0.0413 | `-` |
| `oc-20261220-140209-cd4402` | `RES-PB-ARCH` | `opencode-go/glm-5.4` | `high` | `completed` | 1 | `-` | 209919 | 1,085,141 | x1 | $0.4710 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-140209-cd4402.md` |
| `oc-20261220-135734-7613e0` | `QA-VIDEO-RECORDER` | `lan/qwen4-coding` | `-` | `cancelled` | 1 | `-` | 257940 | 823,033 | x1 | $0.0000 | `-` |
| `oc-20261220-134604-755e5a` | `QA-FIX-MODULES-ALL` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 428782 | 2,734,871 | x1 | $0.0555 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-134604-755e5a.md` |
| `oc-20261220-125344-677a53` | `FIX-COPILOT-DOCHUB-POLISH` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 380864 | 2,967,771 | x1 | $0.0491 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-125344-677a53.md` |
| `oc-20261220-125344-c52926` | `FIX-PRO-VISUALS-CSS` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 549882 | 1,786,980 | x1 | $0.0516 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-125344-c52926.md` |
| `oc-20261220-121859-32cc8f` | `UX-THEME-DESIGN-SYSTEM` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 430963 | 740,937 | x1 | $0.0407 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-121859-32cc8f.md` |
| `oc-20261220-121859-e26cad` | `UX-KNOWLEDGE-FLOW` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 539629 | 6,626,586 | x1 | $0.0769 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-121859-e26cad.md` |
| `oc-20261220-120624-27243e` | `GES-MCP-ROLES-UI` | `opencode-go/gpt-5.6-luna` | `high` | `cancelled` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 696168 | 9,643,960 | x1 | $0.1122 | `-` |
| `oc-20261220-113059-c01f71` | `GES-ROLES-UI` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 517558 | 4,928,892 | x1 | $0.0682 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-113059-c01f71.md` |
| `oc-20261220-105556-73c1b1` | `GES-CIT-UI` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 395976 | 2,822,132 | x1 | $0.0472 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-105556-73c1b1.md` |
| `oc-20261220-100035-f03854` | `GES-S4-UI` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 549657 | 9,704,639 | x1 | $0.0908 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-100035-f03854.md` |
| `oc-20261220-092319-8d9440` | `GES-42` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 520781 | 1,868,105 | x1 | $0.0611 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-092319-8d9440.md` |
| `oc-20261220-092318-defac6` | `GES-40` | `opencode-go/hy4-flash` | `high` | `cancelled` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 650041 | 8,240,785 | x1 | $0.1088 | `-` |
| `oc-20261220-090705-522ed8` | `GES-32` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 329768 | 1,627,832 | x1 | $0.0432 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-090705-522ed8.md` |
| `oc-20261220-090704-b98a11` | `GES-31` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 529054 | 2,124,808 | x1 | $0.0569 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-090704-b98a11.md` |
| `oc-20261220-090704-111629` | `GES-30` | `opencode-go/gpt-5.6-luna` | `high` | `completed` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 715250 | 2,706,734 | x1 | $0.0982 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-090704-111629.md` |
| `oc-20261220-090309-f14b89` | `GES-08` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 211327 | 1,328,038 | x1 | $0.0282 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-090309-f14b89.md` |
| `oc-20261220-090309-49eaef` | `GES-07` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 317063 | 1,250,298 | x1 | $0.0390 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-090309-49eaef.md` |
| `oc-20261220-085332-9bcc00` | `GES-08` | `lan/qwen4-coding` | `-` | `cancelled` | 1 | `-` | 547312 | 153,595 | x1 | $0.0000 | `-` |
| `oc-20261220-085331-d2b867` | `GES-07` | `lan/qwen4-coding` | `-` | `cancelled` | 1 | `-` | 549366 | 147,654 | x1 | $0.0000 | `-` |
| `oc-20261220-084452-314982` | `PLAN-GES-GATEWAY` | `opencode-go/glm-5.4` | `high` | `completed` | 1 | `-` | 438380 | 1,211,488 | x1 | $0.6335 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-084452-314982.md` |
| `oc-20261220-084047-e73c33` | `SCOUT-GES-UI-DB` | `opencode-go/hy4-flash` | `none` | `completed` | 1 | `-` | 170399 | 1,152,425 | x1 | $0.0115 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261220-084047-e73c33.md` |
| `oc-20261219-133602-8350c5` | `FE-KARMA` | `opencode-go/hy4-flash` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1800803 | 5,087,259 | x1 | $0.0203 | `-` |
| `oc-20261219-104422-bdf0a0` | `FE4-T6a` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1202476 | 12,268,272 | x1 | $0.2486 | `-` |
| `oc-20261219-103428-5503ab` | `FE4-T4` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 583852 | 2,318,022 | x1 | $0.0582 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-103428-5503ab.md` |
| `oc-20261219-102407-ad9c0c` | `FE5-T4` | `opencode-go/deepseek-v4.1-flash` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 1800600 | 4,613,331 | x1 | $0.0790 | `-` |
| `oc-20261219-100310-21ebd2` | `FE5-T2-T3` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1200657 | 4,407,823 | x1 | $0.1420 | `-` |
| `oc-20261219-100305-6fa27f` | `FE4-T3-T5` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 1545665 | 5,253,678 | x1 | $0.0555 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-100305-6fa27f.md` |
| `oc-20261219-095255-d4ebd9` | `FE5-T1` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 588655 | 1,880,020 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-095255-d4ebd9.md` |
| `oc-20261219-093831-4a5961` | `H3-T1` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 350655 | 1,552,242 | x1 | $0.0468 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-093831-4a5961.md` |
| `oc-20261219-093730-2ba260` | `FE4-T2` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 1237721 | 5,931,946 | x1 | $0.0302 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-093730-2ba260.md` |
| `oc-20261219-092415-c97f2c` | `H2-FIX` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 694885 | 1,386,651 | x1 | $0.0143 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-092415-c97f2c.md` |
| `oc-20261219-092054-de32a1` | `H2-FIX` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 757183 | 1,952,125 | x1 | $0.0195 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-092054-de32a1.md` |
| `oc-20261219-090235-425ff5` | `FE4-T1` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 1469822 | 6,058,308 | x1 | $0.0445 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-090235-425ff5.md` |
| `oc-20261219-084710-e8f160` | `H2-T1-T3` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 1560591 | 7,555,271 | x1 | $0.0779 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-084710-e8f160.md` |
| `oc-20261219-083931-e9405a` | `W2-INT-BE` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 446845 | 770,535 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-083931-e9405a.md` |
| `oc-20261219-072436-f6edb3` | `B2-T9-T10` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 960556 | 9,146,358 | x1 | $0.1813 | `-` |
| `oc-20261219-065846-31a64a` | `B2-T6` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 960686 | 4,003,314 | x1 | $0.1191 | `-` |
| `oc-20261219-063833-8b0094` | `B2-T5-T7` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 1080992 | 6,592,100 | x1 | $0.1784 | `-` |
| `oc-20261219-062550-b65ece` | `B5b-FIX` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 960671 | 9,646,156 | x1 | $0.1848 | `-` |
| `oc-20261219-061845-ce658f` | `B5b-T3` | `opencode-go/deepseek-v4.1-flash` | `low` | `completed` | 1 | `-` | 245362 | 627,441 | x1 | $0.0151 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-061845-ce658f.md` |
| `oc-20261219-061529-9ec0a5` | `B2-T2-T3` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 960894 | 5,741,387 | x1 | $0.1280 | `-` |
| `oc-20261219-060338-94e7d2` | `H1-FIX` | `opencode-go/gpt-5.6-luna` | `high` | `completed` | 2 | `opencode-go/deepseek-v4.1-flash (timed_out)` | 762305 | 3,579,669 | x1 | $0.1129 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-060338-94e7d2.md` |
| `oc-20261219-055511-799a76` | `H1-V-FIX` | `opencode-go/gpt-5.6-luna` | `high` | `completed` | 2 | `opencode-go/deepseek-v4.1-flash (network_error)` | 344523 | 1,203,295 | x1 | $0.0359 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-055511-799a76.md` |
| `oc-20261219-055024-aced96` | `B5b-T1` | `opencode-go/gpt-5.6-luna` | `high` | `timed_out` | 2 | `opencode-go/deepseek-v4.1-flash (network_error)` | 1062695 | 7,864,099 | x1 | $0.1950 | `-` |
| `oc-20261219-054254-74132f` | `H1-T2-T3` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 1 | `-` | 437781 | 1,866,125 | x1 | $0.0463 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-054254-74132f.md` |
| `oc-20261219-053231-2c122d` | `B2-T1-T3` | `opencode-go/deepseek-v4.1-flash` | `high` | `timed_out` | 2 | `lan/qwen4-coding (network_error)` | 1517757 | 9,029,094 | x1 | $0.0967 | `-` |
| `oc-20261219-050056-8b8c3d` | `H1-T0-T3` | `opencode-go/deepseek-v4.1-flash` | `high` | `timed_out` | 2 | `lan/qwen4-coding (timed_out)` | 2400530 | 4,140,163 | x1 | $0.0771 | `-` |
| `oc-20261219-050039-fe4927` | `MIG-W1.5` | `opencode-go/deepseek-v4.1-flash` | `high` | `completed` | 2 | `lan/qwen4-coding (timed_out)` | 1166104 | 2,724,490 | x1 | $0.0335 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-050039-fe4927.md` |
| `oc-20261219-050034-6ff2c4` | `W1-INT-BE` | `opencode-go/deepseek-v4.1-flash` | `high` | `failed` | 2 | `lan/qwen4-coding (timed_out)` | 1675880 | 1,981,420 | x1 | $0.0088 | `-` |
| `oc-20261219-042112-6e72c5` | `OC-QWEN4-LIVE` | `lan/qwen4-coding` | `-` | `completed` | 1 | `-` | 19392 | 12,250 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261219-042112-6e72c5.md` |
| `oc-20261218-154659-5c89ae` | `OC-SMOKE-LIVE-2` | `minimax-coding-plan/MiniMax-M4` | `high` | `completed` | 1 | `-` | 19853 | 11,904 | x1 | $0.0000 | `/home/andrew/.gemini/docs/reports/opencode_worker/oc-20261218-154659-5c89ae.md` |
| `oc-20261218-154401-157908` | `OC-SMOKE-LIVE` | `minimax-coding-plan/MiniMax-M4` | `high` | `failed` | 1 | `-` | 15975 | 0 | x1 | $0.0000 | `-` |

## 3. Mission Verification & Compliance Signatures
- **Architecture & Spec Signoff**: Verified clean DAG, zero circular dependencies.
- **Security & Policy Audit**: Verified compliance with zero external dependencies and least-privilege token access.
- **Verification Status**: `PASS` (Automated Audit Signoff)
