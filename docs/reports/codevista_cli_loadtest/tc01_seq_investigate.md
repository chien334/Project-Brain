# TC-01 — Investigate Source & Execution Flow (pb-investigate)

## Run Metadata
- **Model:** `codevista-gateway/ges-coder-fast`
- **User / Project:** `dev_pilot` (`developer`) / `hospital-suite`
- **Active `gw.smart_context_profile`:** `balanced`
- **Exit Code:** `124` (timed_out=`True`)
- **Wall Time:** `300076 ms` (`300.08 s`)
- **Session ID(s):** `ses_d6380364dffekQK5cAyDHheoBv`
- **Skills Loaded:** `pb-investigate`
- **MCP Tools Called (incl. inside CodeMode `execute`):** `4` (projectbrain_get_project_pitfalls, projectbrain_list_sources, projectbrain_query_codegraph, projectbrain_query_learned_rules; errors=`0`, 403s=`0`)
- **CodeMode `execute` Wrappers:** `5` (search calls=`2`, wrapper errors=`2`)
- **CLI Retry Events:** `0`
- **LLM Turns (`/v1/chat/completions`, within run window):** `10`
- **Smart Context Tokens:** before=`165479`, after=`155820`, saved=`9659` (`5.84%`), deduped_tools=`0`
- **Upstream Tokens:** prompt=`116589`, completion=`2385`, cached=`62952` (`53.99%`)
- **Queue & Errors:** max_queue_wait=`30307 ms`, avg_queue_wait=`5757.3 ms`, http_429=`1`, http_5xx=`0`
- **Grounded Real Refs:** `1` (1 files, 0 symbols)
- **Pass:** `False`

## Prompt
> Use the pb-investigate skill on project hospital-suite (read-only analysis, do NOT modify files): Investigate how ContextForwarder forwards auth/context headers between hospital-agent-hub and downstream services, trace the exact call flow (file:line) and check zero-direct-DB rules & any past pitfalls. Return the concise 4-section pb-investigate report.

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
- If `projectbrain_list_sources` returns empty, **stop** and ask an Admin
```

### Step 2: STEP_FINISH (reason=`tool-calls`, in=83, out=52, cache_read=6563)

### Step 3: ASSISTANT TEXT
I'll follow the pb-investigate workflow. First, let me find the ProjectBrain tools and check for local sources in parallel.

### Step 4: TOOL `execute` (status=`completed`, out=74 chars)
- **Input:** `{"code": "const results = [];\nresults.push(await tools.projectbrain.search ? null : null).catch(()=>null);\n// Find projectbrain tools\nconst s1 = await tools.projectbrain_search ?? null;\nreturn s1;"}`
- **Error / Notice:** `TypeError: results.push(...).catch is not a function.`
```text
TypeError: results.push(...).catch is not a function.
    at <program>:2:1
```

### Step 5: STEP_FINISH (reason=`tool-calls`, in=957, out=301, cache_read=6697)

### Step 6: TOOL `execute` (status=`completed`, out=76 chars)
- **Input:** `{"code": "const s = await search(\"projectbrain list sources\", { limit: 10 });\nreturn s;"}`
- **Error / Notice:** `Error: Tool 'search' expects at most one input object.`
```text
Error: Tool 'search' expects at most one input object.
    at <program>:1:17
```

### Step 7: TOOL `glob` (status=`completed`, out=14 chars)
- **Input:** `{"pattern": "**/*ContextForward*"}`
```text
No files found
```

### Step 8: STEP_FINISH (reason=`tool-calls`, in=33, out=94, cache_read=7954)

### Step 9: TOOL `execute` (status=`completed`, out=5929 chars)
- **Input:** `{"code": "const s = await search({ query: \"projectbrain list sources\", limit: 10 });\nreturn s;"}`
```text
{"items":[{"path":"tools.projectbrain.projectbrain_list_sources","description":"List all registered sub-sources for a ProjectBrain multi-source project.","signature":"tools.projectbrain.projectbrain_list_sources({\n  project_id: string,\n}): Promise<{\n  result: string,\n}>"},{"path":"tools.projectbrain.projectbrain_list_document_versions","description":"List version history for a versioned document (doc_key) in a ProjectBrain project, optional branch, and optional source_id.","signature":"tools.projectbrain.projectbrain_list_document_versions({\n  doc_key: string,\n  /** @default null */\n  p
```

### Step 10: STEP_FINISH (reason=`tool-calls`, in=1459, out=50, cache_read=6642)

### Step 11: TOOL `grep` (status=`completed`, out=16 chars)
- **Input:** `{"pattern": "ContextForwarder"}`
```text
No matches found
```

### Step 12: TOOL `execute` (status=`completed`, out=8327 chars)
- **Input:** `{"code": "const src = await tools.projectbrain.projectbrain_list_sources({ project_id: \"hospital-suite\" });\nreturn src;"}`
```text
{"result":"{\n  \"status\": \"ok\",\n  \"project_id\": \"hospital-suite\",\n  \"sources\": [\n    {\n      \"id\": \"src_c9dd1c10a802b7e2\",\n      \"project_id\": \"hospital-suite\",\n      \"source_id\": \"hospital-fe\",\n      \"display_name\": \"Hospital Frontend (Angular)\",\n      \"source_type\": \"frontend\",\n      \"tech_stack_json\": \"[\\\"angular\\\", \\\"typescript\\\"]\",\n      \"repo_url\": null,\n      \"workspace_subpath\": \"/home/andrew/hospital-suite/hospital-fe\",\n      \"root_branch\": \"main\",\n      \"root_schema\": \"pb_src_hospital_fe_516dfc_root\",\n      \"curre
```

### Step 13: STEP_FINISH (reason=`tool-calls`, in=1889, out=121, cache_read=7585)

### Step 14: TOOL `shell` (status=`completed`, out=927 chars)
- **Input:** `{"command": "ls /home/andrew/hospital-suite/ 2>/dev/null && ls /home/andrew/hospital-suite/hospital-agent-hub 2>/dev/null"}`
```text
AI_HANDOFF_SUMMARY.md
BIỂU MẪU TỔNG HỢP KHO.xlsx
BRD - A&T Medical.xlsx
CLAUDE.md
Dsf-SalesAndAttendance-FE
GEMINI.md
LESSONS_LEARNED.md
ORIGINAL_REQUEST.md
PROJECT.md
TEST_INFRA.md
TEST_READY.md
__pycache__
agent
chatwoot
design-system
docs
dsf-gdrive-sync
dsf-health-sale
dsf-manifest
dsf-migration-service
dsf-notification-service
graphify-out
hospital-agent-hub
hospital-be
hospital-fe
hospital-overview
hospital-saas-admin
hospital.sln
incognito_preview.png
infoserver.txt
mcp.json
node_modules
notebooklm_mcp_server.py
openproject-mcp
package.json
packages
pnpm-lock.yaml
pnpm-workspace.yaml
ru
```

### Step 15: TOOL `execute` (status=`completed`, out=51343 chars)
- **Input:** `{"code": "const [pitfalls, rules, cg] = await Promise.all([\n  tools.projectbrain.projectbrain_get_project_pitfalls({ project_id: \"hospital-suite\", source_id: \"hospital-agent-hub\" }),\n  tools.projectbrain.projectbrain_query_learned_rules({ project_id: \"hospital-suite\", query: \"ContextForwarder auth header forwarding downstream\", limit: 15 }),\n  tools.projectbrain.projectbrain_query_codegraph({ project_id: \"hospital-suite\", query: \"ContextForwarder\", follow_connections: true, source_id: \"hospital-agent-hub\" }),\n]);\nreturn { pitfalls, rules, cg };"}`
```text
{"pitfalls":{"result":"{\n  \"status\": \"success\",\n  \"page\": {\n    \"page_id\": \"pg_b94493ba416b488d82dbf9fea29c0743\",\n    \"project_id\": \"hospital-suite\",\n    \"source_id\": \"__shared__\",\n    \"branch\": \"main\",\n    \"slug\": \"pitfalls\",\n    \"title\": \"Project Pitfalls & Lessons\",\n    \"content_md\": \"# Project Pitfalls & Lessons (v1)\\n\\n## local_rag / rag\\nFallback triggered: Upstream request timed out (proof_count: 1, severity: low).\\n- **Sources**: `obs_3e617001657e4d0a8e68b8f331b70101` | **Visibility**: `internal`\\n\",\n    \"blocks\": [\n      {\n        \
```

### Step 16: STEP_FINISH (reason=`tool-calls`, in=4601, out=430, cache_read=7585)

### Step 17: ASSISTANT TEXT
The codegraph found `src/core/contextForwarder.ts` in the `hospital-agent-hub` source. Now let me read the actual file and find all callers.

### Step 18: TOOL `read` (status=`completed`, out=10719 chars)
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
8: export const HEADER_AUTHORIZATION = '[REDACTED]';
9: export const HEADER_TENANT_ID = 'X-Tenant-ID';
10: export const HEADER_TENANT_ID_ALT = 'X-TenantId';
11: export const HEADER_CLINIC_CODE = 'ClinicCode';
12: export const HEADER_CLINIC_CODE_ALT =
```

### Step 19: TOOL `grep` (status=`completed`, out=2544 chars)
- **Input:** `{"pattern": "contextForwarder|ContextForwarder", "path": "/home/andrew/hospital-suite/hospital-agent-hub/src"}`
```text
Found 17 matches
/home/andrew/hospital-suite/hospital-agent-hub/src/core/resilientHttpClient.ts:
  Line 5:   ContextForwarder,

  Line 8: } from './contextForwarder.js';

  Line 307:     const headers = ContextForwarder.buildHeaders(config.context, {


/home/andrew/hospital-suite/hospital-agent-hub/src/core/contextForwarder.ts:
  Line 174: export class ContextForwarder {


/home/andrew/hospital-suite/hospital-agent-hub/src/core/compensationRunner.ts:
  Line 14: import type { ForwardableContext } from './contextForwarder.js';


/home/andrew/hospital-suite/hospital-agent-hub/src/core/tenantEntit
```

### Step 20: STEP_FINISH (reason=`tool-calls`, in=18071, out=246, cache_read=6642)

### Step 21: TOOL `read` (status=`completed`, out=3548 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/hospital-agent-hub/src/core/resilientHttpClient.ts", "offset": 280, "limit": 90}`
```text
Read file /home/andrew/hospital-suite/hospital-agent-hub/src/core/resilientHttpClient.ts, lines 280-369
280:     if (status && this.retryStatusCodes.has(status)) {
281:       return true;
282:     }
283:     if (
284:       errCode &&
285:       ['ECONNREFUSED', 'ETIMEDOUT', 'ECONNRESET', 'ENOTFOUND', 'EAI_AGAIN'].includes(errCode)
286:     ) {
287:       return true;
288:     }
289:     return false;
290:   }
291: 
292:   /**
293:    * Core request dispatcher with retry, jitter, circuit breaker, and context forwarding.
294:    */
295:   public async request<T = any>(config: HttpRequestConfig)
```

### Step 22: TOOL `read` (status=`completed`, out=2344 chars)
- **Input:** `{"path": "/home/andrew/hospital-suite/hospital-agent-hub/src/mcp/domains/spa/spaHttpExecutors.ts", "offset": 330, "limit": 70}`
```text
Read file /home/andrew/hospital-suite/hospital-agent-hub/src/mcp/domains/spa/spaHttpExecutors.ts, lines 330-399
330:   if (!token) {
331:     throw new SpaValidationError(
332:       'Missing required context.token for Authorization header',
333:       'MISSING_AUTH_TOKEN'
334:     );
335:   }
336:   if (/[\r\n\0]/.test(token)) {
337:     throw new SpaValidationError(
338:       'Invalid characters in context.token',
339:       'INVALID_AUTH_TOKEN'
340:     );
341:   }
342:   return { tenantId, token };
343: }
344: 
345: function buildVerifiedAuthHeaders(
346:   context: McpUserContext,
347:
```

### Step 23: TOOL `grep` (status=`completed`, out=2955 chars)
- **Input:** `{"pattern": "extractContext|verifyAuthToken|validateRequestTenantHeaders|assertTenantAiAgentEnabled", "path": "/home/andrew/hospital-suite/hospital-agent-hub/src", "include": "*.ts"}`
```text
Found 34 matches
/home/andrew/hospital-suite/hospital-agent-hub/src/core/contextForwarder.ts:
  Line 245:   public static extractContext(


/home/andrew/hospital-suite/hospital-agent-hub/src/server.ts:
  Line 24:   validateRequestTenantHeaders,

  Line 26:   verifyAuthToken,

  Line 32: import { assertTenantAiAgentEnabled, TenantAiAgentDisabledError } from './core/tenantEntitlement.js';

  Line 524:       const verified = verifyAuthToken(rawToken);

  Line 537:           const headerCheck = validateRequestTenantHeaders(c.req.raw.headers, claims);

  Line 721:       const verification = verifyA
```

### Step 24: STEP_FINISH (reason=`tool-calls`, in=20415, out=302, cache_read=6642)

## Exact PostgreSQL Gateway Audit Rows (`projectbrain_ges.gateway_audit_logs`)

| # | audit_id | endpoint | status | http | profile | ctx_before | ctx_after | deduped | prompt | compl | cached | queue_ms | lat_ms | error |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `gwa_befa782c57054e38a0f8d544a725aa7f` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 8397 | 8397 | 0 | 6646 | 52 | 6563 | 0 | 5002 |  |
| 2 | `gwa_d2ecc93e21aa46f1b9e5ef093f0d82b7` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 9576 | 9576 | 0 | 7654 | 301 | 6697 | 0 | 29472 |  |
| 3 | `gwa_de8f688eb97b4af688b8693892a13155` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 10050 | 10050 | 0 | 7987 | 94 | 7954 | 0 | 49647 |  |
| 4 | `gwa_aff07bfdfebd42eab438d95a098b7a6d` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 10245 | 10212 | 0 | 8101 | 50 | 6642 | 0 | 3386 |  |
| 5 | `gwa_d7da894647b745fd9e2a78c8373f1cc0` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 12183 | 11856 | 0 | 9474 | 121 | 7585 | 0 | 5961 |  |
| 6 | `gwa_5affb3ce57e1448793fa4b1362848143` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 14996 | 14643 | 0 | 12186 | 430 | 7585 | 0 | 36903 |  |
| 7 | `gwa_4ac83007f6fe4b5b8ae37076052f507a` | `/v1/chat/completions` | `rate_limited` | 429 | `balanced` | 15851 | 15498 | 0 | 0 | 0 | 0 | 0 | 54 | Request cooldown exceeded; minimum interval is 300ms. |
| 8 | `gwa_bdf00849f8aa4d2195a9939104f7a9bf` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 31912 | 29021 | 0 | 24713 | 246 | 6642 | 0 | 29524 |  |
| 9 | `gwa_a4b07edcb6304f22831de9455b95ea8f` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 15851 | 15498 | 0 | 12771 | 789 | 6642 | 27266 | 57827 |  |
| 10 | `gwa_84cf969cbf0249b8bcf1f0fff5c38453` | `/v1/chat/completions` | `ok` | 200 | `balanced` | 36418 | 31069 | 0 | 27057 | 302 | 6642 | 30307 | 68337 |  |

### Note: Post-Timeout Orphaned Daemon Rows (same `session_id`, after 300s CLI kill)
| # | audit_id | status | http | ctx_before | ctx_after | prompt | compl | cached | queue_ms | lat_ms | error |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `gwa_e3f4a67ab76d4e4094e38d79ce647104` | `ok` | 200 | 39579 | 18684 | 16609 | 280 | 6642 | 0 | 112632 |  |
| 2 | `gwa_34e8c798ec0e447c9fa5bb7b44d25ff8` | `ok` | 200 | 40980 | 20085 | 17954 | 355 | 16605 | 7758 | 38936 |  |
| 3 | `gwa_a95e7300771a4197a36afad731a42dd2` | `ok` | 200 | 42929 | 21390 | 19106 | 307 | 6642 | 25157 | 129035 |  |
| 4 | `gwa_9e99f3f90d204940bbca86a5d84145aa` | `ok` | 200 | 60478 | 31582 | 28931 | 287 | 6642 | 34547 | 110444 |  |
| 5 | `gwa_9c5fdae354524d28b8a80adff86a7b8d` | `error` | 504 | 61224 | 30857 | 0 | 0 | 0 | 0 | 60240 | Timed out waiting in upstream concurrency queue. |
| 6 | `gwa_2994df67636e4185b3a0fbac2303d275` | `ok` | 200 | 61224 | 30857 | 28189 | 137 | 6642 | 55455 | 174641 |  |
| 7 | `gwa_c311eada14804e8d941fc05f500e4a81` | `ok` | 200 | 63350 | 21309 | 18817 | 266 | 6563 | 43487 | 90999 |  |
| 8 | `gwa_191e55d06c664941ac7b0ca699b91015` | `cancelled` | 499 | 63662 | 21480 | 0 | 0 | 0 | 0 | 2880 | Stream cancelled. |
| 9 | `gwa_83b4bf28a618424f8fe7099ab1016d80` | `ok` | 200 | 63701 | 21519 | 19034 | 243 | 6563 | 0 | 25093 |  |
| 10 | `gwa_b344178883d84f01a164a5736d79f8c5` | `ok` | 200 | 64984 | 22557 | 19916 | 2315 | 6563 | 36047 | 168354 |  |

## Final Answer (Sanitized)

I'll follow the pb-investigate workflow. First, let me find the ProjectBrain tools and check for local sources in parallel.

The codegraph found `src/core/contextForwarder.ts` in the `hospital-agent-hub` source. Now let me read the actual file and find all callers.
