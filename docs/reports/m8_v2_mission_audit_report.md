# Antigravity Multi-Agent Orchestrator - Mission Audit Report
**Generated:** `2026-12-21T02:04:51.342424+00:00` | **Total Tasks:** `185` | **Completed:** `179`
**Total Spend:** `$8597.5913` (218,378,832 VND) | **Cache Savings:** `$31339.5787` (796,025,345 VND) | **Desktop Offload Quota Saved:** `$0.0000` (0 VND)

## 1. Per-Model Consumption & Financial Ledger

| Model | Tasks | Input Tokens | Output Tokens | Cache Tokens | Total Tokens | Cache Hit % | Cost (USD) | Cost (VND) | Saved (USD) |
|---|---|---|---|---|---|---|---|---|---|
| **gemini-4-carbon** | 27 | 88,078,974 | 10,321,369 | 2,370,582,799 | 2,468,983,142 | 96.4% | $1464.6628 | 37,202,450 ₫ | $3555.8738 |
| **gemini-4-neon** | 114 | 1,599,587,478 | 34,477,231 | 8,462,395,557 | 10,096,460,266 | 84.1% | $6585.2799 | 167,266,122 ₫ | $24117.8271 |
| **gemini-4-helium** | 32 | 154,687,163 | 9,825,766 | 2,306,676,573 | 2,471,189,502 | 93.7% | $478.7250 | 12,159,608 ₫ | $3287.0138 |
| **opencode-go/glm-5.4** | 2 | 4,237,132 | 555,108 | 124,332,088 | 129,124,328 | 96.7% | $40.7008 | 1,033,800 ₫ | $141.7386 |
| **opencode-go/glm-5.3** | 0 | 0 | 0 | 0 | 0 | 0.0% | $0.0000 | 0 ₫ | $0.0000 |
| **opencode-go/deepseek-v4.1-flash** | 31 | 49,697,342 | 3,962,753 | 705,574,826 | 759,234,921 | 93.4% | $21.7092 | 551,410 ₫ | $192.6454 |
| **opencode-go/gpt-5.6-luna** | 17 | 6,326,131 | 1,246,198 | 215,421,314 | 222,993,643 | 97.1% | $5.7894 | 147,046 ₫ | $37.1859 |
| **opencode-go/hy4-flash** | 3 | 3,754,334 | 512,033 | 111,460,715 | 115,727,082 | 96.7% | $0.7242 | 18,396 ₫ | $7.2941 |
| **minimax-coding-plan/MiniMax-M4** | 2 | 6,477,986 | 185,842 | 37,488,224 | 44,152,052 | 85.3% | $0.0000 | 0 ₫ | $0.0000 |
| **lan/qwen4-coding** | 5 | 184,164 | 55,740 | 4,265,812 | 4,505,716 | 95.9% | $0.0000 | 0 ₫ | $0.0000 |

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
| `B5a-T0` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0a-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `H0-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0a-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0a-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0a-WIRE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `H0-V` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T5` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T5` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T8` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T6` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T6` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T7` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T5` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T8` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T7` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-T9` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T6` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0b-WIRE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T7` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T8` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B0-V` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T9` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T9` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T10` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-T11` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B1-V` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T10` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-T11` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $13.9224 | None |  |
| `B1-FIX` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-DOC` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5a-V` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `H1-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B5b-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `SPEC-GES-GATEWAY` | `spec-engineer` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $64.3958 | None | docs/specs/ges-odc-gateway-ecosystem.spec.md |
| `PLAN-GES-GATEWAY` | `task-planner` | `opencode-go/glm-5.4` | `high` | `high` | `completed` | 100% | $34.3888 | None | docs/plans/ges-odc-gateway-ecosystem.plan.md |
| `GES-01` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | core/db.py,core/tenant_manager.py,core/config.py |
| `GES-04-05-06` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | gateway/validators.py,gateway/dlp.py,gateway/presets.py |
| `GES-07` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.2422 | None | gateway/upstream_pool.py |
| `GES-08` | `builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.2422 | None | gateway/quota.py |
| `GES-02-03` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | gateway/{__init__,db_tx,schema,config}.py,migrations/016_ges_odc_gateway_ecosystem.sql |
| `GES-09-10` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | gateway/offboarding.py,gateway/oauth_service.py |
| `GES-13-14-15` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | ai/runtime_settings.py,routes/kb.py,doc_scope_engine.py,routes/sources.py,routes/plugins_v3.py,routes/qa_uat.py |
| `GES-12` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | server/routes/auth.py |
| `GES-20-22` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | server/routes/oauth_broker.py,server/routes/pm_team.py |
| `GES-33` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | gateway/onboarding.py,routes/onboarding_hub.py,modules/onboarding_hub.js |
| `GES-46` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $33.2936 | None | deploy/ges/*,.gitignore |
| `GES-11-21` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | gateway/proxy.py,routes/gateway_v1.py |
| `GES-23` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | routes/admin_gateway.py |
| `GES-25` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | server/api.py |
| `GES-26` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | ai/runtime_settings.py |
| `GES-16` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | tests/ges_helpers.py,tests/ges_mock_upstream.py |
| `GES-34` | `builder` | `gemini-4-neon` | `high` | `medium` | `completed` | 100% | $33.2936 | None | static/{index.html,app.js,style.css},static/modules/persona_nav.js |
| `GES-40` | `test-engineer` | `opencode-go/hy4-flash` | `high` | `medium` | `cancelled` | 25% | $0.6924 | None | tests/test_ges_hierarchical_iam.py |
| `GES-41` | `test-engineer` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | tests/test_ges_oauth_broker.py |
| `GES-42` | `test-engineer` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.2422 | None | tests/test_ges_gateway_proxy.py |
| `GES-43` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | tests/test_ges_airgap_dlp_audit.py |
| `GES-45` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $64.3958 | None | docs/security/ges-odc-gateway-ecosystem.security_audit.md |
| `GES-47` | `builder` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $64.3958 | None | SEC-01..06,10,11 remediated + all 4 GES suites green |
| `GES-48` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | docs/reports/ges-odc-deploy-smoke.md |
| `GES-S1-S2` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | gateway/{schema,config,presets,upstream_pool,proxy}.py |
| `GES-S3-API` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | routes/admin_gateway.py,routes/pm_team.py |
| `GES-S4-UI` | `ui-builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.2422 | None | static/modules/admin_gateway_console.js,static/modules/pm_team_workbench.js,static/style.css |
| `GES-S5-TESTS` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | tests/test_ges_live_sessions_queue.py |
| `GES-S6-DEPLOY` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | docs/reports/ges-odc-deploy-smoke.md |
| `GES-AUTOSPLIT` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | main.py,graphify_engine/extractor.py,tests/test_ges_autosplit_sync.py |
| `GES-CIT-BE` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | routes/pm.py,routes/sources.py,tests/test_ges_copilot_citations.py |
| `GES-CIT-UI` | `ui-builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $2.2422 | None | static/modules/pm_copilot.js,static/style.css |
| `GES-MCP-PARSE` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $0.9707 | None | ai/mcp.py |
| `CODEVISTA-LIVE-TEST` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | CodeVista v2.4.5 Gateway + MCP E2E on hospital-suite |
| `INGEST-DOCS-SHARED` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | hospital-suite shared root & docs/ |
| `INGEST-DOCS-ZALO-REPOS` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | hospital-suite zalo-mini-app & repo docs |
| `INGEST-HS-OV` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | dsf-health-sale & hospital-overview code + docs |
| `GES-ROLES-BE` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | gateway/{default_roles_seed.json,role_catalog.py,schema.py},core/db.py,routes/{admin_gateway,pm_team}.py,tests/test_ges_role_catalog.py |
| `GES-ROLES-UI` | `ui-builder` | `opencode-go/deepseek-v4.1-flash` | `high` | `medium` | `completed` | 100% | $9.2927 | None | static/modules/{admin_gateway_console,pm_team_workbench}.js,static/style.css |
| `GES-VIS-FIX` | `builder` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $16.6468 | None | routes/graphify.py,graphify_engine/doc_versioning.py,static/index.html,static/modules/doc_hub.js,.env.ges |
| `GES-MCP-ROLES-BE` | `builder` | `gemini-4-carbon` | `high` | `medium` | `completed` | 100% | $64.3958 | None | gateway/{default_roles_seed.json,role_catalog.py,presets.py},routes/{admin_gateway,pm_team,onboarding_hub}.py,tests/test_ges_role_mcp_binding.py |
| `GES-MCP-ROLES-UI` | `ui-builder` | `opencode-go/gpt-5.6-luna` | `high` | `medium` | `cancelled` | 25% | $3.3664 | None | static/modules/{admin_gateway_console,pm_team_workbench}.js,static/style.css |
| `UX-SHELL-NAV` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `UX-ADMIN-PM-SIMPLIFY` | `ui-builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `GES-DEPLOY-VERIFY` | `test-engineer` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `FIX-PERM-SHELL` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `FIX-SEED-TOKEN-UX` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `QA-FIX-CLIPBOARD-SHELL` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `QA-FIX-BACKEND-STREAM` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `RES-HINDSIGHT-REPO` | `scout` | `gemini-4-helium` | `medium` | `medium` | `completed` | 100% | $3.1971 | None |  |
| `RES-PB-ARCH` | `codebase-researcher` | `opencode-go/glm-5.4` | `high` | `medium` | `completed` | 100% | $6.3120 | None |  |
| `GES-64K-COMPACTOR` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `SPEC-M8V2` | `spec-engineer` | `gemini-4-neon` | `high` | `high` | `completed` | 100% | $6.3943 | None | docs/specs/m8-v2-hindsight-self-learning.spec.md |
| `PLAN-M8V2` | `task-planner` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $6.3943 | None | docs/plans/m8-v2-hindsight-self-learning.plan.md |
| `BUILD-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | 017_m8_v2_self_learning.sql,core/db.py,core/tenant_manager.py |
| `BUILD-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None | v31_contracts.py,security_guards.py,memory/hsg.py,memory/decay.py |
| `BUILD-03` | `builder` | `gemini-4-helium` | `xhigh` | `medium` | `completed` | 100% | $3.1971 | None | mistake_consolidator.py |
| `FIX-REAL-APP-BUGS` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `BUILD-04` | `builder` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $3.1971 | None | learning_engine.py,brain_consumer_plugins.py |
| `BUILD-05` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | runtime_settings.py,server/api.py |
| `BUILD-06` | `builder` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $3.1971 | None | routes/learning.py,routes/client_kit.py |
| `BUILD-07` | `builder` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $3.1971 | None | ai/mcp.py,learning_hub.js |
| `TEST-M8V2` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $3.1971 | None | tests/test_m8_v2_hindsight_self_learning.py,docs/reports/test_report.json |
| `REVIEW-M8V2` | `code-reviewer` | `gemini-4-neon` | `-` | `high` | `completed` | 100% | $6.3943 | None | docs/reviews/review_signoff.md |
| `SEC-M8V2` | `security-auditor` | `gemini-4-carbon` | `high` | `critical` | `completed` | 100% | $11.6171 | None | docs/security/m8-v2-hindsight-self-learning.security_audit.md |
| `SEC-FIX-01` | `builder` | `gemini-4-carbon` | `-` | `medium` | `completed` | 100% | $11.7956 | None | mistake_consolidator.py,living_pitfalls.py |
| `SEC-FIX-02` | `builder` | `gemini-4-carbon` | `-` | `medium` | `completed` | 100% | $11.7956 | None | security_guards.py,memory/hsg.py |
| `SEC-FIX-03` | `builder` | `gemini-4-carbon` | `-` | `medium` | `completed` | 100% | $11.7956 | None | ai/mcp.py,routes/learning.py,routes/client_kit.py |
| `COPILOT-CHAT-BE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None | src/projectbrain/server/routes/pm.py,src/projectbrain/ai/runtime_settings.py,tests/test_ges_copilot_multiturn_learning.py |
| `COPILOT-CHAT-UI` | `ui-builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `INV-PG-REG` | `debugger` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3315 | None | PG16 DDL/SQL & full regression audit |
| `INV-LOOP-STRESS` | `debugger` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None | Multi-iteration duplicate/paraphrase/VI/LLM-quirks audit |
| `INV-E2E-UI` | `debugger` | `gemini-4-helium` | `-` | `medium` | `completed` | 100% | $51.5081 | None | Live lifespan, REST, MCP & JS/Backend contract audit |
| `H-P6-EVAL-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `COPILOT-CODE-RAG-BE` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `COPILOT-CODE-RAG-UI` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3315 | None |  |
| `FIX-01` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | src/projectbrain/core/tenant_manager.py,src/projectbrain/core/db.py,src/projectbrain/utils/text.py |
| `FIX-02` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None | src/projectbrain/graphify_engine/mistake_consolidator.py,src/projectbrain/graphify_engine/living_pitfalls.py |
| `FIX-03` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $6.3943 | None | src/projectbrain/graphify_engine/learning_engine.py,src/projectbrain/memory/hsg.py |
| `FIX-04` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $2.1542 | None | role_catalog.py,default_roles_seed.json,mcp.py,runtime_settings.py,test_ges_role_mcp_binding.py |
| `FIX-05` | `builder` | `gemini-4-helium` | `-` | `medium` | `running` | 20% | $51.5081 | None | routes/learning.py,learning_hub.js |
| `H-P6-EVAL-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `COPILOT-CODE-RAG-VERIFY` | `builder` | `gemini-4-neon` | `-` | `medium` | `running` | 25% | $6.3315 | None |  |
| `H-P6-OBS-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `TEST-STRESS-M8V2` | `test-engineer` | `gemini-4-helium` | `high` | `medium` | `completed` | 100% | $3.1971 | None | tests/test_m8_v2_hindsight_self_learning.py,tests/test_m8_v2_stress_and_duplicates.py,docs/reports/test_report.json |
| `H-P6-EVAL-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `B-P6-T1` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $2.1542 | None |  |
| `B-P6-T2` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $2.1542 | None |  |
| `H-P6-EVAL-T4` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $33.2936 | None |  |
| `H-P6-EVAL-T5` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |
| `B-P6-T3` | `builder` | `gemini-4-neon` | `-` | `medium` | `running` | 10% | $2.1542 | None |  |
| `H-P6-EVAL-CI` | `builder` | `gemini-4-neon` | `-` | `medium` | `completed` | 100% | $103.0161 | None |  |

## 2c. OpenCode Go CLI Execution Ledger

**1-Shot Failovers Triggered:** `34`

| Job ID | Task ID | Model | Effort | Status | Attempts | Failover | Duration (ms) | Tokens | Multiplier | Cost (USD) | Artifact |
|---|---|---|---|---|---|---|---|---|---|---|---|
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
