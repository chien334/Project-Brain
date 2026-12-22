# post_opt_tc01_investigate — Post-Opt TC-01 Investigate (Compact MCP + 3-Layer Tuning + 600s)

## Run Metadata
- **Model:** `codevista-gateway/ges-coder-fast`
- **User / Project:** `dev_pilot` (`developer`) / `hospital-suite`
- **Active `gw.smart_context_profile`:** `off`
- **Timeout Config:** `cli=600s`, `upstream_queue=600s`, `upstream_req=600s`
- **Exit Code:** `124` (timed_out=`True`)
- **Wall Time:** `600053 ms` (`600.05 s`)
- **Session ID(s):** `ses_d632f98aeffex03z3AS8m3DAzP`
- **Deleted Sessions on Timeout:** `[{"session_id": "ses_d632f98aeffex03z3AS8m3DAzP", "rc": 0, "stderr": ""}]`
- **Skills Loaded:** `pb-investigate` (expected `pb-investigate`: `True`)
- **MCP Tools Called:** `11` (projectbrain_cross_source_impact, projectbrain_discover_documents, projectbrain_get_project_pitfalls, projectbrain_list_sources, projectbrain_query_codegraph, projectbrain_query_graphify, projectbrain_query_learned_rules, projectbrain_trace_code_and_docs; errors=`0`, 403s=`0`, max_wrapper_output=`15997` chars)
- **CodeMode `execute` Wrappers:** `8` (search calls=`0`, wrapper errors=`0`)
- **LLM Turns (audit rows):** `21` (200=`20`, 429=`0`, 504=`0`, 5xx=`0`, 499=`1`)
- **Smart Context Tokens:** before=`525904`, after=`525904`, saved=`0` (`0.0%`), profiles=`['off']`
- **Upstream Tokens:** prompt=`459609` (max single turn=`43551`), completion=`19518`, cached=`324937` (raw=`70.7%`, HTTP-200=`75.26%`, monotonic=`False`)
- **Cached Tokens HTTP-200 Seq:** `[0, 0, 6738, 8207, 8520, 15118, 18207, 19728, 0, 28501, 24226, 33962, 38525, 6130, 13520, 19930, 22957, 25699, 6563, 28406]`
- **Queue Wait:** total=`0 ms`, max=`0 ms`, avg=`0.0 ms`
- **LLM Latency:** total=`858378 ms`, max=`184429 ms`
- **Final Answer Chars:** `159`
- **Pass:** `False`

## Prompt
> Use the pb-investigate skill on project hospital-suite (read-only analysis, do NOT modify files): Investigate how ContextForwarder forwards auth/context headers between hospital-agent-hub and downstream services, trace the exact call flow (file:line) and check zero-direct-DB rules & any past pitfalls. Return the concise 4-section pb-investigate report.

## Final Assistant Output
All elements have been verified. Final round — the .NET canonical string format, the origin of `McpUserContext` in the MCP server, and the anti-spoofing check:

## Audit Rows (PostgreSQL `gateway_audit_logs`)
| id | http | prompt | max_ctx_before | completion | cached | queue_wait_ms | latency_ms | profile |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `gwa_25e3b78543284b299186ea3f7ff0996e` | `200` | 546 | 714 | 67 | 0 | 0 | 10967 | `off` |
| `gwa_e7b2b107b0824d0a9088531ac2a5e934` | `200` | 6646 | 8397 | 93 | 0 | 0 | 11556 | `off` |
| `gwa_038d1dd2160f4901b264cff1ef021c82` | `200` | 7695 | 9639 | 513 | 6738 | 0 | 14011 | `off` |
| `gwa_45962efbc0a84feaa2e4477386ebedb6` | `200` | 8405 | 10389 | 116 | 8207 | 0 | 3969 | `off` |
| `gwa_a98ceb563cf844f896d1588cfc82e343` | `200` | 14638 | 17714 | 481 | 8520 | 0 | 19805 | `off` |
| `gwa_f996541402fa48519737171de52de790` | `200` | 17856 | 21193 | 352 | 15118 | 0 | 12336 | `off` |
| `gwa_0846805e0cfb46de86867607be443d6b` | `200` | 19246 | 22462 | 483 | 18207 | 0 | 13225 | `off` |
| `gwa_7d2742efa4a14bc69c33c95b5dd58220` | `200` | 24230 | 28114 | 860 | 19728 | 0 | 26771 | `off` |
| `gwa_6bd35ce832694b338d3a9d64cd8e8b57` | `200` | 28078 | 32334 | 424 | 0 | 0 | 48565 | `off` |
| `gwa_730658ed472747de9a868250d189c1aa` | `200` | 33281 | 37435 | 682 | 28501 | 0 | 26067 | `off` |
| `gwa_2ce37f54bbd74888970cea135eba3cd3` | `200` | 24815 | 28969 | 1435 | 24226 | 0 | 88129 | `off` |
| `gwa_d8d4925be7d643c3823d34b8d718299f` | `200` | 37834 | 42145 | 692 | 33962 | 0 | 23442 | `off` |
| `gwa_205737d257414105ba650a261efdaedf` | `200` | 43551 | 48069 | 470 | 38525 | 0 | 18410 | `off` |
| `gwa_c5c4020d5ea54942b12198bccf1ca0c9` | `200` | 13033 | 15407 | 488 | 6130 | 0 | 20445 | `off` |
| `gwa_5b7850e447b1400e89ffb6cc2ce8ee55` | `200` | 18469 | 20719 | 1462 | 13520 | 0 | 73911 | `off` |
| `gwa_74789657dd4147379fdfbbf1a46c2b74` | `200` | 21626 | 23982 | 1332 | 19930 | 0 | 35042 | `off` |
| `gwa_d9267da74a7e4eb6983e08c466c4ece2` | `200` | 25157 | 27990 | 543 | 22957 | 0 | 16366 | `off` |
| `gwa_cb1872004e304e88ada86231615c59ff` | `200` | 28410 | 31710 | 381 | 25699 | 0 | 13111 | `off` |
| `gwa_59e205ed70264761a5582ba27a318011` | `200` | 29112 | 32575 | 153 | 6563 | 0 | 34251 | `off` |
| `gwa_4b5ee230ba804a40b7576b60c97f6bd2` | `200` | 29113 | 32760 | 4499 | 28406 | 0 | 184429 | `off` |
| `gwa_8a4f457754704667b905ba52c36f910f` | `499` | 27868 | 33187 | 3992 | 0 | 0 | 163570 | `off` |

## Step-by-Step Execution Trace

### Step 1: TOOL `skill` (status=`completed`, out=3476 chars)
- **Input:** `{"id": "pb-investigate"}`
```text
<skill_content name="pb-investigate">
# Skill: pb-investigate

# `pb-investigate` — Bug & Source Investigation

Read-only, evidence-first investigation for any ODC role (`developer`, `dev_fe`, `dev_be`, `tech_lead`, `ba`, `qc`). Optimized for small/local LLMs: follow steps in order, cite exact `file:line`, and never guess unseen code.

## Scope Guard
- Resolve `project_id`, `source_id`, and `branch` (e.g., `proj@backend:main`).
- Never invent files, symbols, or API behavior you did not read from MCP output or local disk.
- If `projectbrain_list_sources` returns empty, **stop** and ask an Admin/Tech Lead to initialize the hub via the UI Live Graph Builder (do not call admin setup tools).

## 
```

### Step 2: STEP_FINISH (reason=`tool-calls`, in=6646, out=93, cache_read=0)

### Step 3: ASSISTANT TEXT
Loaded the pb-investigate skill. Next, I'll check the skill's sub-overrides and look for the ProjectBrain tool.

### Step 4: TOOL `execute` (status=`completed`, out=11 chars)
- **Input:** `{"code": "const res = await tools.projectbrain.search === undefined ? null : null;\nconst found = await tools.search === undefined ? null : null;\n// Use the search tool to find projectbrain tools\nconst r1 = await tools.projectbrain ? null : null;\nreturn \"placeholder\";"}`
```text
placeholder
```

### Step 5: TOOL `shell` (status=`completed`, out=323 chars)
- **Input:** `{"command": "ls -la /home/andrew/.cache/codevista/skills/9ee69c4e865ad2b70ac61fd288cab3c8340d3e5c/pb-investigate/ && find /home/andrew/.cache/codevista/skills/9ee69c4e865ad2b70ac61fd288cab3c8340d3e5c/pb-investigate -name \"*.md\" -not -name \"README.md\""}`
```text
total 16
drwxrwxr-x 2 andrew andrew 4096 Dec 22 13:38 .
drwxrwxr-x 6 andrew andrew 4096 Dec 22 13:38 ..
-rw-rw-r-- 1 andrew andrew   12 Dec 22 13:38 .opencode-version
-rw-rw-r-- 1 andrew andrew 3191 Dec 22 13:38 SKILL.md
/home/andrew/.cache/codevista/skills/9ee69c4e865ad2b70ac61fd288cab3c8340d3e5c/pb-investigate/SKILL.md

```

### Step 6: STEP_FINISH (reason=`tool-calls`, in=957, out=513, cache_read=6738)

### Step 7: ASSISTANT TEXT
No sub-overrides for this skill. Now let me locate the ProjectBrain MCP tools via search.

### Step 8: TOOL `execute` (status=`completed`, out=22872 chars)
- **Input:** `{"code": "const results = await tools.search({ query: \"projectbrain list sources\", limit: 30 });\nreturn results;"}`
```text
{"items":[{"path":"tools.projectbrain.projectbrain_list_sources","description":"List all registered sub-sources for a ProjectBrain multi-source project.","signature":"tools.projectbrain.projectbrain_list_sources({\n  project_id: string,\n}): Promise<{\n  result: string,\n}>"},{"path":"tools.projectbrain.projectbrain_list_document_versions","description":"List version history for a versioned document (doc_key) in a ProjectBrain project, optional branch, and optional source_id.","signature":"tools.projectbrain.projectbrain_list_document_versions({\n  doc_key: string,\n  /** @default null */\n  project_id?: string | null,\n  /** @default null */\n  branch?: string | null,\n  /** @default null *
```

### Step 9: STEP_FINISH (reason=`tool-calls`, in=198, out=116, cache_read=8207)

### Step 10: ASSISTANT TEXT
Found the tool paths. Now running Step 1 of the workflow (sources + pitfalls + learned rules) in parallel, plus a workspace scan and the remaining tool catalog page.

### Step 11: TOOL `read` (status=`completed`, out=123 chars)
- **Input:** `{"path": "/home/andrew/Documents/local-device/codevista-pilot-ws"}`
```text
Read directory /home/andrew/Documents/local-device/codevista-pilot-ws, entries 1-4
.agents/
.codevista/
.mcp.json
AGENTS.md
```

### Step 12: TOOL `execute` (status=`completed`, out=8828 chars)
- **Input:** `{"code": "const [sources, moreTools] = await Promise.allSettled([\n  tools.projectbrain.projectbrain_list_sources({ project_id: \"hospital-suite\" }),\n  tools.search({ query: \"learned rules pitfalls query\", limit: 10, offset: 0 }),\n]);\nreturn { sources: sources.status === \"fulfilled\" ? sources.value : String(sources.reason), moreTools: moreTools.status === \"fulfilled\" ? moreTools.value.items.map(i => i.path) : \"err\" };"}`
```text
{"sources":{"result":"{\n  \"status\": \"ok\",\n  \"project_id\": \"hospital-suite\",\n  \"sources\": [\n    {\n      \"id\": \"src_c9dd1c10a802b7e2\",\n      \"project_id\": \"hospital-suite\",\n      \"source_id\": \"hospital-fe\",\n      \"display_name\": \"Hospital Frontend (Angular)\",\n      \"source_type\": \"frontend\",\n      \"tech_stack_json\": \"[\\\"angular\\\", \\\"typescript\\\"]\",\n      \"repo_url\": null,\n      \"workspace_subpath\": \"/home/andrew/hospital-suite/hospital-fe\",\n      \"root_branch\": \"main\",\n      \"root_schema\": \"pb_src_hospital_fe_516dfc_root\",\n      \"current_version\": \"1.0.0\",\n      \"sync_generation\": 0,\n      \"last_commit_sha\": null,
```

### Step 13: STEP_FINISH (reason=`tool-calls`, in=6118, out=481, cache_read=8520)

### Step 14: TOOL `execute` (status=`completed`, out=2565 chars)
- **Input:** `{"code": "const [pitfalls, rules] = await Promise.allSettled([\n  tools.projectbrain.projectbrain_get_project_pitfalls({ project_id: \"hospital-suite\", source_id: \"hospital-agent-hub\" }),\n  tools.projectbrain.projectbrain_query_learned_rules({ project_id: \"hospital-suite\", query: \"ContextForwarder auth context header forwarding downstream\", limit: 15 }),\n]);\nreturn {\n  pitfalls: pitfalls.status === \"fulfilled\" ? pitfalls.value : String(pitfalls.reason),\n  rules: rules.status === \"`
```text
{"pitfalls":{"result":"{\n  \"status\": \"success\",\n  \"page\": {\n    \"page_id\": \"pg_b94493ba416b488d82dbf9fea29c0743\",\n    \"project_id\": \"hospital-suite\",\n    \"source_id\": \"__shared__\",\n    \"branch\": \"main\",\n    \"slug\": \"pitfalls\",\n    \"title\": \"Project Pitfalls & Lessons\",\n    \"content_md\": \"# Project Pitfalls & Lessons (v1)\\n\\n## local_rag / rag\\nFallback triggered: Upstream request timed out (proof_count: 1, severity: low).\\n- **Sources**: `obs_3e617001657e4d0a8e68b8f331b70101` | **Visibility**: `internal`\\n\",\n    \"blocks\": [\n      {\n        \"block_id\": \"blk_obs_3e617001657e4d0a8e68b8f331b70101\",\n        \"heading\": \"local_rag / rag\"
```

### Step 15: STEP_FINISH (reason=`tool-calls`, in=2738, out=352, cache_read=15118)

### Step 16: ASSISTANT TEXT
Pitfalls page has only one low-severity RAG-fallback note; no learned rules yet. Now Step 2 — trace the call flow via CodeGraph, Graphify, and cross-source impact in parallel:

### Step 17: TOOL `execute` (status=`completed`, out=15997 chars)
- **Input:** `{"code": "const [cg, gf, csi] = await Promise.allSettled([\n  tools.projectbrain.projectbrain_query_codegraph({ project_id: \"hospital-suite\", query: \"ContextForwarder\", follow_connections: true, source_id: \"hospital-agent-hub\" }),\n  tools.projectbrain.projectbrain_query_graphify({ query: \"ContextForwarder\", project_id: \"hospital-suite\", action: \"callers\", target_symbol: \"ContextForwarder\", source_id: \"hospital-agent-hub\" }),\n  tools.projectbrain.projectbrain_cross_source_impact`
```text
{"codegraph":"{\"project_id\":\"hospital-suite@hospital-agent-hub\",\"source_id\":\"hospital-agent-hub\",\"nodes_count\":42,\"edges_count\":78,\"nodes\":[{\"id\":\"core_contextforwarder\",\"label\":\"contextForwarder.ts\",\"name\":\"contextForwarder.ts\",\"qualified_name\":\"core_contextforwarder\",\"kind\":\"file\",\"title\":\"contextForwarder.ts (src/core/contextForwarder.ts)\",\"group\":\"code\",\"source_file\":\"src/core/contextForwarder.ts\",\"file_path\":\"src/core/contextForwarder.ts\",\"source_location\":\"L1\",\"start_line\":null,\"end_line\":null,\"source_id\":\"hospital-agent-hub\",\"scope\":\"source\",\"metadata\":{\"scope\":\"source\",\"source_id\":\"hospital-agent-hub\"}},{\"id
```

### Step 18: STEP_FINISH (reason=`tool-calls`, in=1039, out=483, cache_read=18207)

### Step 19: ASSISTANT TEXT
Identified `src/core/contextForwarder.ts` via CodeGraph. Confirmed `HmacHeaders` schema sharing with `notification-service` (ZaloBridge hmac-verifier) via cross-source impact analysis. Currently tracing code and documents while verifying locally in parallel:

### Step 20: TOOL `shell` (status=`completed`, out=739 chars)
- **Input:** `{"command": "ls /home/andrew/hospital-suite/hospital-agent-hub/ && grep -rn \"contextForwarder\\|ContextForwarder\" /home/andrew/hospital-suite/hospital-agent-hub/src --include=\"*.ts\" -l"}`
```text
AGENTS.md
Dockerfile
Jenkinsfile
README.md
cordis.patch.yml
data
dist
docs
node_modules
package-lock.json
package.json
run.sh
scripts
src
test-runner.ts
tests
tsconfig.json
/home/andrew/hospital-suite/hospital-agent-hub/src/services/sessionPersistenceClient.ts
/home/andrew/hospital-suite/hospital-agent-hub/src/routes/actionConfirmRoutes.ts
/home/andrew/hospital-suite/hospital-agent-hub/src/mcp/domains/spa/spaHttpExecutors.ts
/home/andrew/hospital-suite/hospital-agent-hub/src/core/compensationRunner.ts
/home/andrew/hospital-suite/hospital-agent-hub/src/core/tenantEntitlement.ts
/home/andrew/hospital-suite/hospital-agent-hub/src/core/contextForwarder.ts
/home/andrew/hospital-suite/hospital-age
```

### Step 21: TOOL `execute` (status=`completed`, out=9116 chars)
- **Input:** `{"code": "const [trace, gfCallees] = await Promise.allSettled([\n  tools.projectbrain.projectbrain_trace_code_and_docs({ target: \"ContextForwarder\", project_id: \"hospital-suite\", source_id: \"hospital-agent-hub\", include_shared_docs: true, relation_depth: 2 }),\n  tools.projectbrain.projectbrain_query_graphify({ query: \"forwardAuthHeaders ContextForwarder\", project_id: \"hospital-suite\", action: \"callees\", target_symbol: \"ContextForwarder\", source_id: \"hospital-agent-hub\" }),\n]);\`
```text
{"trace":"{\"query\":\"ContextForwarder\",\"code_nodes\":[{\"id\":\"core_contextforwarder_contextforwarder\",\"project_id\":\"hospital-suite\",\"label\":\"ContextForwarder\",\"file_type\":\"code\",\"source_file\":\"src/core/contextForwarder.ts\",\"source_location\":\"L174\",\"metadata\":{\"scope\":\"source\",\"source_id\":\"hospital-agent-hub\"},\"created_at\":\"2026-12-20T10:59:51.431947+00:00\",\"updated_at\":\"2026-12-20T10:59:51.431947+00:00\",\"source_id\":\"hospital-agent-hub\",\"scope\":\"source\"}],\"doc_chunks\":[],\"tests\":[],\"callers\":[\"mcp_domains_spa_spahttpexecutors\",\"core_resilienthttpclient\"],\"callees\":[],\"coverage_status\":\"undocumented\",\"drift\":[],\"project_id
```

### Step 22: STEP_FINISH (reason=`tool-calls`, in=4502, out=860, cache_read=19728)

### Step 23: ASSISTANT TEXT
Identified callers from the trace: `spaHttpExecutors.ts` and `resilientHttpClient.ts` (the symbol is at `contextForwarder.ts:L174`). Currently verifying locally — reading the core file and checking all references:

### Step 24: TOOL `read` (status=`completed`, out=10722 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/hospital-agent-hub/src/core/contextForwarder.ts"}`
```text
Read file /home/andrew/hospital-suite/hospital-agent-hub/src/core/contextForwarder.ts, lines 1-313
1: import crypto from 'node:crypto';
2: import { UserContext as BaseUserContext } from '../types/index.js';
3: 
4: /**
5:  * Standard Header Names for Hospital Suite Agent Hub
6:  * Invariant: Context Propagation across Backend REST boundaries
7:  */
8: export const HEADER_AUTHORIZATION = 'Authorization';
9: export const HEADER_TENANT_ID = 'X-Tenant-ID';
10: export const HEADER_TENANT_ID_ALT = 'X-TenantId';
11: export const HEADER_CLINIC_CODE = 'ClinicCode';
12: export const HEADER_CLINIC_CODE_ALT = 'X-Clinic-Code';
13: export const HEADER_USER_ID = 'X-User-Id';
14: export const HEADER_USER_NAM
```

### Step 25: TOOL `shell` (status=`completed`, out=3785 chars)
- **Input:** `{"command": "grep -rn \"contextForwarder\\|ContextForwarder\\|forwardAuth\\|buildHmac\\|HmacHeaders\" /home/andrew/hospital-suite/hospital-agent-hub/src /home/andrew/hospital-suite/hospital-agent-hub/tests --include=\"*.ts\" | grep -v \"^Binary\""}`
```text
/home/andrew/hospital-suite/hospital-agent-hub/src/services/sessionPersistenceClient.ts:15:import type { ForwardableContext } from '../core/contextForwarder.js';
/home/andrew/hospital-suite/hospital-agent-hub/src/routes/actionConfirmRoutes.ts:7:import type { ForwardableContext } from '../core/contextForwarder.js';
/home/andrew/hospital-suite/hospital-agent-hub/src/mcp/domains/spa/spaHttpExecutors.ts:13:  ContextForwarder,
/home/andrew/hospital-suite/hospital-agent-hub/src/mcp/domains/spa/spaHttpExecutors.ts:16:} from '../../../core/contextForwarder.js';
/home/andrew/hospital-suite/hospital-agent-hub/src/mcp/domains/spa/spaHttpExecutors.ts:351:  const headers = ContextForwarder.buildHeaders(

```

### Step 26: STEP_FINISH (reason=`tool-calls`, in=28078, out=424, cache_read=0)

### Step 27: ASSISTANT TEXT
The core file has been verified (313 lines, class is at L174, the comment for "Enforces Zero DB access" is at L172). Currently tracing the two call sites and the source of the context, and also checking the zero-direct-DB rule:

### Step 28: TOOL `read` (status=`completed`, out=3054 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/hospital-agent-hub/src/core/resilientHttpClient.ts", "offset": 270, "limit": 80}`
```text
Read file /home/andrew/hospital-suite/hospital-agent-hub/src/core/resilientHttpClient.ts, lines 270-349
270:   }
271: 
272:   private sleep(ms: number): Promise<void> {
273:     return new Promise((resolve) => setTimeout(resolve, ms));
274:   }
275: 
276:   /**
277:    * Determines if an error or status code is retryable.
278:    */
279:   private isRetryable(status?: number, errCode?: string): boolean {
280:     if (status && this.retryStatusCodes.has(status)) {
281:       return true;
282:     }
283:     if (
284:       errCode &&
285:       ['ECONNREFUSED', 'ETIMEDOUT', 'ECONNRESET', 'ENOTFOUND', 'EAI_AGAIN'].includes(errCode)
286:     ) {
287:       return true;
288:     }
289:     retur
```

### Step 29: TOOL `read` (status=`completed`, out=2662 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/hospital-agent-hub/src/mcp/domains/spa/spaHttpExecutors.ts", "offset": 320, "limit": 80}`
```text
Read file /home/andrew/hospital-suite/hospital-agent-hub/src/mcp/domains/spa/spaHttpExecutors.ts, lines 320-399
320:       'MISSING_TENANT_ID'
321:     );
322:   }
323:   if (!/^[A-Za-z0-9_-]{1,64}$/.test(tenantId)) {
324:     throw new SpaValidationError(
325:       'Invalid context.tenantId format for X-Tenant-ID header',
326:       'INVALID_TENANT_ID'
327:     );
328:   }
329:   const token = (context?.token || '').trim();
330:   if (!token) {
331:     throw new SpaValidationError(
332:       'Missing required context.token for Authorization header',
333:       'MISSING_AUTH_TOKEN'
334:     );
335:   }
336:   if (/[\r\n\0]/.test(token)) {
337:     throw new SpaValidationError(
338:       
```

### Step 30: TOOL `shell` (status=`completed`, out=6706 chars)
- **Input:** `{"command": "grep -rn \"extractContext\" /home/andrew/hospital-suite/hospital-agent-hub/src --include=\"*.ts\"; echo \"---ZERO-DB---\"; grep -rni \"zero.db\\|zero-db\\|no direct db\\|direct database\\|direct db\" /home/andrew/hospital-suite/hospital-agent-hub/src /home/andrew/hospital-suite/hospital-agent-hub/docs /home/andrew/hospital-suite/hospital-agent-hub/AGENTS.md /home/andrew/hospital-suite/hospital-agent-hub/README.md 2>/dev/null | head -40"}`
```text
/home/andrew/hospital-suite/hospital-agent-hub/src/core/contextForwarder.ts:245:  public static extractContext(
---ZERO-DB---
/home/andrew/hospital-suite/hospital-agent-hub/src/services/apiPlaybookStore.ts:2: * ARCHITECTURAL INVARIANT 1: ZERO DIRECT DATABASE CONNECTIONS
/home/andrew/hospital-suite/hospital-agent-hub/src/services/apiPlaybookStore.ts:4: * Direct database driver imports (pg, mysql, mssql, typeorm, prisma) are STRICTLY FORBIDDEN.
/home/andrew/hospital-suite/hospital-agent-hub/src/services/sessionPersistenceClient.ts:5: * - Zero Direct DB Connections: 100% REST communication with `hospital-be` via `ResilientHttpClient`.
/home/andrew/hospital-suite/hospital-agent-hub/src/services/
```

### Step 31: STEP_FINISH (reason=`tool-calls`, in=4780, out=682, cache_read=28501)

### Step 32: ASSISTANT TEXT
The zero-direct-DB invariant has been widely documented ("ARCHITECTURAL INVARIANT 1"). Notable point: `extractContext` has **no callers in src** — only tests. Currently tracing where the actual context originates, and how `ResilientHttpClient` obtains it, and also checking downstream consumers:

### Step 33: TOOL `read` (status=`completed`, out=12323 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/hospital-agent-hub/src/core/tenantEntitlement.ts"}`
```text
Read file /home/andrew/hospital-suite/hospital-agent-hub/src/core/tenantEntitlement.ts, lines 1-332
1: import { config, isProduction, isSimulationRuntimeEnabled } from '../config/index.js';
2: import { normalizeTenantType } from './auth.js';
3: import type { ForwardableContext } from './contextForwarder.js';
4: import {
5:   createResilientHttpClient,
6:   ResilientHttpClient,
7:   ResilientHttpError,
8: } from './resilientHttpClient.js';
9: import { tenantLogger } from './tenantLogger.js';
10: import type { TenantType } from '../types/index.js';
11: 
12: export const TENANT_ENTITLEMENT_CACHE_TTL_MS = 30_000;
13: export const TENANT_ENTITLEMENT_TIMEOUT_MS = 3_000;
14: export const TENANT_ENT
```

### Step 34: TOOL `shell` (status=`completed`, out=3566 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite/hospital-agent-hub && grep -rn \"new ResilientHttpClient\\|beClient\" src --include=\"*.ts\" | head -30; echo \"---McpUserContext origin---\"; grep -rn \"McpUserContext\" src/mcp/domains/spa/spaHttpExecutors.ts | head -5; grep -rn \"interface McpUserContext\\|type McpUserContext\" src --include=\"*.ts\""}`
```text
src/routes/actionConfirmRoutes.ts:417:    const beClient = getDynamicBeClient();
src/routes/actionConfirmRoutes.ts:424:    const existingRes = await beClient.get('/api/BillSettings/ServiceDepartments', {
src/routes/actionConfirmRoutes.ts:471:    const deptsRes = await beClient.get('/api/Settings/Departments', {
src/routes/actionConfirmRoutes.ts:518:    const createRes = await beClient.post('/api/BillSettings/ServiceDepartment', createPayload, {
src/plugins/hospital-tools/customerTools.ts:2:import { beClient } from '../../core/beClient.js';
src/plugins/hospital-tools/customerTools.ts:238:  void beClient
src/plugins/hospital-tools/customerTools.ts:247:      // Best-effort only; beClient.postAu
```

### Step 35: STEP_FINISH (reason=`tool-calls`, in=3872, out=692, cache_read=33962)

### Step 36: ASSISTANT TEXT
`tenantEntitlement.ts` confirms that entitlement checks are done 100% via REST (`/api/Security/AiAgentEntitlement`, fail-closed). Currently checking `beClient.ts`, where the context comes from in the HTTP routes, and downstream consumers:

### Step 37: TOOL `shell` (status=`completed`, out=3600 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite/hospital-agent-hub && sed -n 1,80p src/core/beClient.ts; echo \"===AUTH.MIDDLEWARE===\"; ls src/routes/ src/middleware 2>/dev/null; grep -rn \"userContext\\s*=\\|buildUserContext\\|toUserContext\\|fromHeaders\" src/routes src/core/auth.ts src/index.ts src/app.ts 2>/dev/null | head -25"}`
```text
import axios, { AxiosInstance, AxiosError } from 'axios';
import { config } from '../config/index.js';
import type { AgentApprovalDto, RiskLevel, UserContext } from '../types/index.js';
import { BE_CODE_PATTERN, ErrorCodes, ToolError } from './errors.js';
import { logger } from './logger.js';

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export interface BeRequestOptions {
  method: HttpMethod;
  path: string;
  query?: Record<string, string | number | boolean | undefined>;
  body?: unknown;
  headers?: Record<string, string>;
  /** default 5000 ms; customer tools pass 8000 */
  timeoutMs?: number;
  /** approval routes marker (bypasses hub identity cache in auth la
```

### Step 38: TOOL `shell` (status=`completed`, out=165 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite && ls NotificationService 2>/dev/null || find . -maxdepth 2 -iname \"*notification*\" -type d 2>/dev/null | head; echo \"---HMAC VERIFIER---\"; find /home/andrew/hospital-suite -path \"*ZaloBridge/src/security/hmac-verifier.ts\" 2>/dev/null | head -3"}`
```text
./dsf-notification-service
---HMAC VERIFIER---
/home/andrew/hospital-suite/dsf-notification-service/src/NotificationService.ZaloBridge/src/security/hmac-verifier.ts

```

### Step 39: STEP_FINISH (reason=`tool-calls`, in=5026, out=470, cache_read=38525)

### Step 40: TOOL `read` (status=`completed`, out=10722 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/hospital-agent-hub/src/core/contextForwarder.ts"}`
```text
Read file /home/andrew/hospital-suite/hospital-agent-hub/src/core/contextForwarder.ts, lines 1-313
1: import crypto from 'node:crypto';
2: import { UserContext as BaseUserContext } from '../types/index.js';
3: 
4: /**
5:  * Standard Header Names for Hospital Suite Agent Hub
6:  * Invariant: Context Propagation across Backend REST boundaries
7:  */
8: export const HEADER_AUTHORIZATION = 'Authorization';
9: export const HEADER_TENANT_ID = 'X-Tenant-ID';
10: export const HEADER_TENANT_ID_ALT = 'X-TenantId';
11: export const HEADER_CLINIC_CODE = 'ClinicCode';
12: export const HEADER_CLINIC_CODE_ALT = 'X-Clinic-Code';
13: export const HEADER_USER_ID = 'X-User-Id';
14: export const HEADER_USER_NAM
```

### Step 41: TOOL `shell` (status=`completed`, out=4207 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite/hospital-agent-hub && grep -rn \"extractContext\\|buildHeaders\\|buildHmacHeaders\\|verifyHmacHeaders\\|HmacHeaders\" src tests --include=\"*.ts\" | grep -v \"core/contextForwarder.ts:\" | head -40"}`
```text
src/mcp/domains/cashierV2Tools.ts:183:function buildHeadersWithBranch(
src/mcp/domains/cashierV2Tools.ts:406:        headers: buildHeadersWithBranch(branchScope.effectiveBranchId),
src/mcp/domains/cashierV2Tools.ts:517:          headers: buildHeadersWithBranch(branchScope.effectiveBranchId),
src/mcp/domains/cashierV2Tools.ts:610:        headers: buildHeadersWithBranch(branchScope.effectiveBranchId),
src/mcp/domains/cashierV2Tools.ts:781:        headers: buildHeadersWithBranch(branchScope.effectiveBranchId, {
src/mcp/domains/crmGrowthTools.ts:428:function buildHeadersWithBranch(
src/mcp/domains/crmGrowthTools.ts:693:        headers: buildHeadersWithBranch(branchScope.effectiveBranchId),
src/m
```

### Step 42: STEP_FINISH (reason=`tool-calls`, in=6903, out=488, cache_read=6130)

### Step 43: ASSISTANT TEXT
The full picture of `contextForwarder.ts` has been verified (313 lines; class at L174, `buildHeaders` at L178-240, `extractContext` at L245-312 — note: `extractContext` is only called from tests, not called from src). Currently verifying the main call site in `resilientHttpClient.ts`, the downstream HMAC consumer, and the zero-DB rule:

### Step 44: TOOL `read` (status=`completed`, out=2317 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/hospital-agent-hub/src/core/resilientHttpClient.ts", "offset": 295, "limit": 55}`
```text
Read file /home/andrew/hospital-suite/hospital-agent-hub/src/core/resilientHttpClient.ts, lines 295-349
295:   public async request<T = any>(config: HttpRequestConfig): Promise<HttpResponse<T>> {
296:     // 1. Guard against open circuit breaker
297:     this.checkCircuitBreaker();
298: 
299:     const { fullUrl, pathAndQuery } = this.resolveUrlAndPath(config.url, config.params);
300:     const method = (config.method || 'GET').toUpperCase();
301:     const timeout =
302:       this.hasExplicitTimeout && config.timeoutMs !== undefined
303:         ? Math.min(config.timeoutMs, this.defaultTimeoutMs)
304:         : (config.timeoutMs ?? this.defaultTimeoutMs);
305: 
306:     // 2. Prepare heade
```

### Step 45: TOOL `read` (status=`completed`, out=2538 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/dsf-notification-service/src/NotificationService.ZaloBridge/src/security/hmac-verifier.ts"}`
```text
Read file /home/andrew/hospital-suite/dsf-notification-service/src/NotificationService.ZaloBridge/src/security/hmac-verifier.ts, lines 1-76
1: import crypto from 'crypto';
2: 
3: export interface HmacHeaders {
4:   keyId: string;
5:   timestamp: string;
6:   nonce: string;
7:   signature: string;
8: }
9: 
10: export class HmacVerifier {
11:   static sign(secret: string, keyId: string, timestamp: string, nonce: string, body: string): HmacHeaders {
12:     const payload = `${timestamp}.${nonce}.${body}`;
13:     const signature = crypto.createHmac('sha256', secret).update(payload).digest('hex');
14:     return {
15:       keyId,
16:       timestamp,
17:       nonce,
18:       signature,
19:   
```

### Step 46: TOOL `shell` (status=`completed`, out=230 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite/hospital-agent-hub && grep -rln \"contextForwarder\" tests --include=\"*.ts\"; echo \"---AGENTS/DOCS ZERO-DB---\"; grep -n -i \"zero.*db\\|database\" AGENTS.md | head -20; ls docs 2>/dev/null | head -20"}`
```text
tests/orchestrator/perEmployeeRbacAbac.unit.test.ts
tests/resilientHttpClient.empirical.test.ts
---AGENTS/DOCS ZERO-DB---
53:1. **Zero Direct Database Connections & 100% `hospital-be` Proxy**:
RUNBOOK_AI_AGENT_ROLLBACK.md
rollout

```

### Step 47: STEP_FINISH (reason=`tool-calls`, in=4949, out=1462, cache_read=13520)

### Step 48: ASSISTANT TEXT
Important finding: The downstream ZaloBridge's `hmac-verifier.ts` uses a **different** HMAC scheme (payload is `${timestamp}.${nonce}.${body}`, headers are `x-zalo-personal-*`), and it's only a name-level match with the hub's `HmacHeaders`. The hub's actual contract is on the .NET side (`DsfEMR.Infrastructure.Security.HmacSignerService`). Currently verifying the .NET-side counterpart, the zero-DB rules in AGENTS.md, and the origin of the context:

### Step 49: TOOL `execute` (status=`completed`, out=229 chars)
- **Input:** `{"code": "const docs = await tools.projectbrain.projectbrain_discover_documents({ project_id: \"hospital-suite\" });\nconst rules = await tools.projectbrain.projectbrain_query_learned_rules({ project_id: \"hospital-suite\", query: \"database access policy direct DB forbidden proxy hospital-be\" });\nreturn { docs: String(docs.result ?? docs).slice(0, 3000), rules: String(rules.result ?? rules).slice(0, 1500) };"}`
```text
Error: Invalid arguments for tool "projectbrain_projectbrain_discover_documents":
- query: Missing key

Arguments provided:
{
  "project_id": "hospital-suite"
}

Update the arguments and call the tool again.
    at <program>:1:20
```

### Step 50: TOOL `shell` (status=`completed`, out=2288 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite/hospital-agent-hub && grep -rn \"getDynamicBeClient\" src --include=\"*.ts\" | head -5; echo \"---McpUserContext---\"; grep -rn \"McpUserContext\" src/mcp --include=\"*.ts\" | grep -i \"interface\\|type \\|import\" | head -8; echo \"---spaHttp imports---\"; sed -n 1,30p src/mcp/domains/spa/spaHttpExecutors.ts"}`
```text
src/routes/actionConfirmRoutes.ts:38:function getDynamicBeClient(): ResilientHttpClient {
src/routes/actionConfirmRoutes.ts:417:    const beClient = getDynamicBeClient();
---McpUserContext---
src/mcp/auditInterceptor.ts:10:import { McpAuditLogEntry, McpUserContext } from '../types/mcp.js';
src/mcp/toolCatalog.ts:11:import { McpToolDefinition, McpUserContext } from '../types/mcp.js';
src/mcp/toolCatalog.ts:981:    async execute(args: z.infer<typeof ImportServiceCatalogSchema>, context: McpUserContext, httpClient: ResilientHttpClient) {
src/mcp/domains/cashierV2Tools.ts:26:import type { McpToolDefinition, McpUserContext } from '../../types/mcp.js';
src/mcp/domains/systemApiTools.ts:32:import t
```

### Step 51: TOOL `shell` (status=`completed`, out=4771 chars)
- **Input:** `{"command": "sed -n 45,70p /home/andrew/hospital-suite/hospital-agent-hub/AGENTS.md; echo \"---SOURCES DIRS---\"; ls /home/andrew/hospital-suite/; echo \"---NET HMAC---\"; grep -rn \"CanonicalEmptyBodyHash\\|BuildCanonicalString\" /home/andrew/hospital-suite/hospital-be --include=\"*.cs\" -l 2>/dev/null | head -5"}`
```text
| `tests` | [`tests/MODULE_GUIDE.md`](tests/MODULE_GUIDE.md) | **79** test suites (`tests/*.ts`, `tests/registry/*`, `tests/orchestrator/*` + 7 `workflows/cluster*.test.ts`, `tests/spa/*.unit.test.ts`, `tests/e2e/*`), `AGENT_HUB_SIMULATION_MODE=true` vs `false` |

> Entrypoints gốc: [`src/server.ts`](src/server.ts) (Hono HTTP server + `/ws/webmcp` WS + process error handlers) và [`src/index.ts`](src/index.ts) (Cordis `dsh-plugin` entrypoint).

---

## 4. Các Bất Biến Kiến Trúc & Bảo Mật Không Được Phép Vi Phạm

1. **Zero Direct Database Connections & 100% `hospital-be` Proxy**:
   - Nghiêm cấm import SQL/ORM driver (`pg`, `mysql`, `mssql`, `typeorm`, `prisma`). Mọi dữ liệu và mutation đi qua
```

### Step 52: STEP_FINISH (reason=`tool-calls`, in=1696, out=1332, cache_read=19930)

### Step 53: TOOL `shell` (status=`completed`, out=4319 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite/hospital-agent-hub && sed -n 75,135p tests/resilientHttpClient.empirical.test.ts; echo \"===RbacAbac===\"; sed -n 1085,1115p tests/orchestrator/perEmployeeRbacAbac.unit.test.ts"}`
```text
    userId: 42,
    userName: 'Dr. Nguyen Van A',
    role: 'Doctor',
    hmacCredentials: {
      appKey: 'ak_mobile_demo_key_99',
      appSecret: 'secret_hmac_signing_key_456!',
    },
  };

  const dummyData = { patientId: 'BN-1049', note: 'SOAP Synthesis' };
  const headers = ContextForwarder.buildHeaders(testContext, {
    method: 'POST',
    pathAndQuery: '/api/v1/clinical/soap/synthesize',
    data: dummyData,
  });

  assert.strictEqual(headers[HEADER_AUTHORIZATION], 'Bearer [REDACTED]');
  assert.strictEqual(headers[HEADER_TENANT_ID], 'spademo');
  assert.strictEqual(headers[HEADER_CLINIC_CODE], 'CLINIC-HCM-01');
  assert.strictEqual(headers['X-User-Id'], '42');
  assert.strictEqua
```

### Step 54: TOOL `shell` (status=`completed`, out=1259 chars)
- **Input:** `{"command": "grep -n \"CanonicalEmptyBodyHash\\|BuildCanonicalString\\|X-App-Key\\|X-Tenant\" /home/andrew/hospital-suite/hospital-be/Components/DsfEMR.Infrastructure/Security/HmacSignerService.cs | head -15; echo \"---validateRequestTenantHeaders---\"; cd /home/andrew/hospital-suite/hospital-agent-hub && grep -rn \"validateRequestTenantHeaders\" src --include=\"*.ts\" | head -6; echo \"---McpUserContext def---\"; grep -n \"McpUserContext\" src/types/mcp.ts | head -3"}`
```text
8:        public const string CanonicalEmptyBodyHash = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";
10:        public string EmptyBodyHash => CanonicalEmptyBodyHash;
16:                return CanonicalEmptyBodyHash;
26:                return CanonicalEmptyBodyHash;
54:        public string BuildCanonicalString(string method, string pathAndQuery, string timestamp, string nonce, string bodySha256)
64:            var bHash = string.IsNullOrWhiteSpace(bodySha256) ? CanonicalEmptyBodyHash : bodySha256.Trim().ToLowerInvariant();
---validateRequestTenantHeaders---
src/orchestrator/callerAuthScope.ts:13:  validateRequestTenantHeaders,
src/orchestrator/callerAuthScope.ts:507:  
```

### Step 55: TOOL `execute` (status=`completed`, out=4000 chars)
- **Input:** `{"code": "const docs = await tools.projectbrain.projectbrain_discover_documents({ project_id: \"hospital-suite\", query: \"architecture zero direct database ContextForwarder header forwarding invariant\" });\nreturn String(docs.result ?? docs).slice(0, 4000);"}`
```text
{
  "status": "ok",
  "project_id": "hospital-suite",
  "branch": "main",
  "source_id": null,
  "query": "architecture zero direct database ContextForwarder header forwarding invariant",
  "total_project_docs": 101,
  "authorized_docs_count": 101,
  "matched_docs_count": 77,
  "candidates": [
    {
      "doc_key": "docs_01-hindsight-memory_04-key-decisions-and-rationale",
      "version": "v1",
      "title": "04-key-decisions-and-rationale",
      "folder_path": "/",
      "doc_role": "general",
      "doc_group": "11-general",
      "scope": "source",
      "source_id": "hospital-overview",
      "branch": "main",
      "approval_status": "auto_approved",
      "relevance_score": 0.9006,
```

### Step 56: STEP_FINISH (reason=`tool-calls`, in=2200, out=543, cache_read=22957)

### Step 57: ASSISTANT TEXT
All elements have been verified. Final round — the .NET canonical string format, the origin of `McpUserContext` in the MCP server, and the anti-spoofing check:

### Step 58: TOOL `shell` (status=`completed`, out=847 chars)
- **Input:** `{"command": "sed -n 50,75p /home/andrew/hospital-suite/hospital-be/Components/DsfEMR.Infrastructure/Security/HmacSignerService.cs"}`
```text
            byte[] bBytes = Encoding.UTF8.GetBytes(b.ToLowerInvariant());
            return CryptographicOperations.FixedTimeEquals(aBytes, bBytes);
        }

        public string BuildCanonicalString(string method, string pathAndQuery, string timestamp, string nonce, string bodySha256)
        {
            var verb = (method ?? "GET").Trim().ToUpperInvariant();
            var target = (pathAndQuery ?? "/").Trim();
            if (!target.StartsWith("/"))
            {
                target = "/" + target;
            }
            var ts = (timestamp ?? string.Empty).Trim();
            var n = (nonce ?? string.Empty).Trim();
            var bHash = string.IsNullOrWhiteSpace(bodySha25
```

### Step 59: TOOL `shell` (status=`completed`, out=327 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite/hospital-agent-hub && grep -n \"McpUserContext\\|buildMcpUserContext\\|contextFromRequest\\|userContextFrom\" src/mcp/mcpServer.ts | head -10; echo \"---auth.ts tenant headers---\"; grep -n \"validateRequestTenantHeaders\\|TENANT_HEADER_MISMATCH\" src/core/auth.ts | head -6"}`
```text
24:  McpUserContext,
76:  ctx: Partial<McpUserContext> = {}
699:    contextOverride?: McpUserContext
724:    contextOverride?: McpUserContext
776:          const effectiveContext: McpUserContext = contextOverride
1125:    const headerContext: McpUserContext = {
---auth.ts tenant headers---
656:  validateRequestTenantHeaders,

```

### Step 60: STEP_FINISH (reason=`tool-calls`, in=2711, out=381, cache_read=25699)

### Step 61: TOOL `shell` (status=`completed`, out=1268 chars)
- **Input:** `{"command": "cd /home/andrew/hospital-suite/hospital-agent-hub && sed -n 1110,1145p src/mcp/mcpServer.ts; echo \"---where defined---\"; grep -rn \"export function validateRequestTenantHeaders\\|export const validateRequestTenantHeaders\" src --include=\"*.ts\""}`
```text
        userRole: claims.role,
        sessionId: getHeader('x-session-id') || undefined,
        route: '/mcp',
        component: 'mcp',
        message,
        claimedTenant,
        clientIp: getHeader('x-forwarded-for') || getHeader('x-real-ip') || 'unknown',
        userAgent: getHeader('user-agent') || 'unknown',
      });
      return this.createErrorResponse(rpcId, {
        code: JSONRPC_ERRORS.ERR_INSUFFICIENT_PERMISSIONS,
        message,
      });
    }

    const headerContext: McpUserContext = {
      token: verified.token,
      tenantId: claims.tenantId,
      userId: claims.userId,
      userName: claims.userName,
      role: claims.role,
      permissions: claims.permissi
```

### Step 62: STEP_FINISH (reason=`tool-calls`, in=22549, out=153, cache_read=6563)

