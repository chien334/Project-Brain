# Technical Specification: GES ODC Local AI Gateway & Hierarchical IAM Ecosystem

> **Specification ID**: `SPEC-GES-GATEWAY`
> **Revision**: `v1.0 — Implementation-Ready Specification (Stage 1 Output)`
> **Target Branch**: `develop-ges` (Project-Brain)
> **Approved Architecture Blueprint**: `ges_odc_architecture_plan.md`
> **Deployment Mode**: **Option A** — Parallel instance on Ubuntu `192.168.80.70:8090`, Master DB `projectbrain_ges` on existing `projectbrain-postgres` (`127.0.0.1:5432`), SQLite parity for automated tests
> **Author**: Principal Security & Systems Specification Engineer (`spec-engineer`)
> **Status**: `READY FOR STAGE 2 PLANNING (workflow-plan)`
> **Artifact Path**: `docs/specs/ges-odc-gateway-ecosystem.spec.md`

---

## 0. Grounded Codebase Audit Summary & Critical Integration Findings

Every schema, route, capability, middleware invariant, and protocol contract in this specification has been verified directly against the live source code of both repositories:

| Repository / File | Verified Symbols & Contracts | Critical Finding Addressed by This Spec |
| :--- | :--- | :--- |
| `Project-Brain/src/projectbrain/server/routes/auth.py` | `PERSONA_CAPABILITIES` (7 keys: `developer`, `pm`, `ba`, `qc`, `tech_lead`, `client`, `admin`), `PERSONA_DEFAULT_ROUTES`, `_ROLE_RANK = {"reader": 1, "collaborator": 2, "admin": 3}`, `_READER_INTERNAL_CAPABILITIES`, `_CLIENT_ALLOWED_CAPABILITIES`, `_clamp_persona_capabilities`, `_require_capability`, `_enforce_rest_auth_if_configured`, `require_authenticated_user`, `extract_bearer_token`, `_PBKDF2_ITERATIONS = 310_000`, `_hash_password`, `_verify_password`, `_hash_token`, `_intersect_scopes`, `_lower_role`, `is_project_allowed`, `ensure_auth_schema`, `init_auth_system`, `_log_audit` | 1. Existing `mcp_accounts.status` uses `'active'` / `'suspended'` (HTTP `403` on `/auth/login`). New offboarding adds `'disabled'` while preserving `'suspended'` semantics.<br>2. `_READER_INTERNAL_CAPABILITIES` currently grants `export:download`; `trainee` and `auditor` must NOT inherit `export:download`.<br>3. `mcp_accounts.email` is nullable, whereas CodeVista's `TokenUserSchema` / `UserInfoSchema` require non-null `user.email`.<br>4. `extract_bearer_token()` accepts `?token=` and `pb_session` cookies; `/v1/*` and `/oauth/userinfo` must accept `Authorization: Bearer` header ONLY. |
| `Project-Brain/src/projectbrain/server/api.py` | `_McpAsgiMiddleware`, `rest_auth_middleware`, `add_security_headers`, `add_sse_headers`, `_DEFAULT_CSP_HEADER`, `_READ_ONLY_POST_ROUTES`, `_PROTECTED_REST_PREFIXES`, `_PROJECT_SCOPED_PREFIXES`, `create_app` | 1. Starlette `BaseHTTPMiddleware` breaks ASGI streaming responses (same reason `/mcp` and `/mcp-http` use `_McpAsgiMiddleware`). `/v1/*` streaming SSE must use pure-ASGI middleware (`_GatewayAsgiMiddleware`).<br>2. `/oauth/*` and `/device*` must bypass `rest_auth_middleware` and set strict nonce-based CSP headers (`default-src 'none'`, `Cache-Control: no-store`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`) so `add_security_headers.setdefault()` does not weaken them.<br>3. `POST /pm/search/stream` must be added to `_READ_ONLY_POST_ROUTES` so `trainee` (base `role='reader'`) can use Copilot streaming Q&A. |
| `Project-Brain/src/projectbrain/server/security_guards.py` | `encrypt_secret`, `decrypt_secret` (`pbenc:v1:`), `validate_outbound_url`, `SlidingWindowRateLimiter`, `default_rate_limiter` | `validate_outbound_url()` blocks private IPs (SSRF protection for external trackers). The LLM upstream registry needs the **inverse** validator (`validate_internal_upstream_url()`) that allows **only** RFC1918/loopback/ULA/internal hostnames and blocks public IPs, IMDS, and redirects. |
| `Project-Brain/src/projectbrain/core/db.py` & `core/tenant_manager.py` | `_MASTER_ONLY_TABLES`, `DB.is_postgres`, `_last_rowcount`, `PRAGMA foreign_keys=OFF`, `_adapt_ddl_for_postgres`, `master_projects`, `project_governance_policies` | Every new Master DB table MUST be appended to `_MASTER_ONLY_TABLES` so multi-DB routing never sends it to a tenant DB (`pb_proj_*`). Canonical DDL must avoid `AUTOINCREMENT`, `JSONB`, `TEXT[]`, `TIMESTAMPTZ`, `UUID`, and `BOOLEAN` so SQLite 3 and PostgreSQL 16 execute identical SQL. Referential integrity is enforced transactionally in Python because SQLite runs with `PRAGMA foreign_keys=OFF`. |
| `Project-Brain/src/projectbrain/core/config.py` & `ai/runtime_settings.py` | `EnvConfig`, `VALID_AI_PROVIDERS`, `VALID_EMB_KINDS`, `_read_db_ai_settings`, `_upsert_db_ai_settings`, `_call_explicit_provider`, `_select_auto_llm_candidate`, `update_ai_settings`, `sync_ai_settings_from_db`, `test_ai_provider`, `mask_secret`, `sanitize_secret` | `auth_settings` already stores key-value overrides (`ai.*` prefix). Gateway/ODC settings reuse `auth_settings` with `gw.*` / `odc.*` prefixes rather than introducing a duplicate settings table. `PB_ODC_LOCAL_ONLY=true` must override `auto` mode and explicit calls even if cloud API keys exist in env or DB. |
| `Project-Brain/src/projectbrain/server/routes/kb.py` & `routes/pm.py` | `_authorize_kb`, `POST /kb/export`, `GET /kb/exports/list`, `GET /kb/exports/download`, `GET /kb/blind-spots`, `POST /kb/synthesize-module-doc`, `_authorize_pm`, `GET/PUT /pm/ai-settings`, `POST /pm/ai-settings/test` | `kb.py:480` (`GET /kb/exports/list`) and `kb.py:522` (`GET /kb/exports/download`) currently check only `min_role="reader"` and omit `capability="export:download"`. Both (and `POST /kb/export`) must enforce `capability="export:download"` so `trainee` and `auditor` cannot bulk-export. |
| `Project-Brain/src/projectbrain/server/routes/sources.py`, `plugins_v3.py`, `qa_uat.py` | `POST /sources/{source}/ingest` (`github`, `notion`, `google_drive`, `google_sheets`, `google_slides`, `onedrive`, `web_crawler`), `POST /sources/webhook/github`, `POST /sources/webhook/notion`, `POST /v3/webhooks/tracker/{provider}` | All internet-facing connectors and webhooks must fail closed with HTTP `403` when `PB_ODC_LOCAL_ONLY=true`. Tracker bridges must reject non-internal URLs when `PB_ODC_LOCAL_ONLY=true`. |
| `Project-Brain/src/projectbrain/server/routes/client_kit.py` | `/client-kit/*` (unauthenticated in `rest_auth_middleware`) | Existing `/client-kit/*` routes remain untouched for backward compatibility. The new CodeVista Onboarding Kit endpoint MUST be authenticated, project-scoped, and mounted under `/pm/projects/{project_id}/onboarding-kit`. |
| `Project-Brain/tests/test_security_iam_v31.py` | `test_canonical_persona_capabilities_matrix`, `test_q4_locked_option_a_unprofiled_reader_defaults_to_client` | Unprofiled `reader` MUST continue resolving to `client` (`portal:only`); existing `PERSONA_CAPABILITIES` assertions for `pm`, `ba`, `qc`, `tech_lead`, `developer`, `admin`, `client` MUST remain 100% intact. |
| `code-ges-gen/services/gateway-broker/src/routes/oauth.ts`, `validators.ts`, `crypto.ts`, `headers.ts`, `store.ts` | Exact OAuth 2.0 + PKCE `S256`, RFC 8628 Device Flow, refresh rotation with family reuse detection, RFC 8252 loopback redirect validation, CSRF nonce + `context_hash` binding, `validateInternalApiBase` | Exact wire-format compatibility required so unmodified `code-ges-gen` CLI, VS Code VSIX, and Desktop clients run `codevista login`, `codevista login --device`, `codevista whoami`, `codevista auth status --verify`, and `codevista logout`. |
| `code-ges-gen/packages/core/src/gateway.ts` & `packages/schema/src/config/{gateway,mcp}.ts` | `TokenBundleSchema`, `UserInfoSchema`, `DeviceCodeResponseSchema`, `OpenAIModelsSchema`, `OAuthErrorBodySchema`, `ConfigGateway.Info`, `ConfigMCP.Info`, `lockdownStatements()` | **Critical catch**: When `lockProviders: true` is enabled in `codevista.json`, `lockdownStatements()` (`gateway.ts:314-324`) denies `integration.connect` and `integration.use` for everything except `codevista-gateway#*`. Onboarding kit docs must explicitly document MCP configuration options alongside `lockProviders`. |
| `code-ges-gen/deploy/gateway/litellm/masked_langfuse.py` | `PEM_BLOCK_RE`, `PEM_TRUNCATED_RE`, `DB_PASSWORD_RE`, `STRUCTURED_SECRET_PATTERNS`, `BEARER_RE`, `HIGH_ENTROPY_QUOTED_RE`, `HIGH_ENTROPY_UNQUOTED_RE`, `SECRET_DICT_KEY_RE`, `BLOCKING_SECRET_RULES`, `SHANNON_THRESHOLD = 3.8`, `MIN_HIGH_ENTROPY_LEN = 20`, `is_placeholder()`, `MAX_DEPTH = 16`, `MAX_STRING_BYTES = 128 * 1024`, `SAFE_HEADER_TOKEN_RE` | Port verbatim into `src/projectbrain/gateway/dlp.py`, extend with `projectbrain-token` (`pb_tok_`, `pb_pat_`, `pb_sess_`, `pb_gw_`, `pbrt_`, `pbac_`, `pbdc_`, plus existing `cvrt_`, `cvac_`, `cvdc_`) and bounded custom project regexes with ReDoS safety guards. |

### Locked Design Decisions

1. **Q-D1 (`base_role` for `pm`, `trainee`, `auditor`)**: Preserve the 3-tier `_ROLE_RANK = {"reader": 1, "collaborator": 2, "admin": 3}` to avoid breaking existing middleware and test assertions. Map `pm` to `base_role="collaborator"` with delegated capability `iam:manage_team` (NOT `iam:admin`). Map `trainee` and `auditor` to `base_role="reader"` with explicit persona-scoped capability allowlists (excluding `export:download` and `portal:only`).
2. **Q-D2 (`status='disabled'` vs `'suspended'`)**: Extend `mcp_accounts.status` to `('active', 'suspended', 'disabled')`. `'suspended'` preserves legacy temporary pause behavior (`403` on `/auth/login`, `401` on revoked tokens / Bearer auth). `'disabled'` denotes permanent 1-Click Offboarding: revokes all credentials, rotates `mcp_accounts.token` to a random unmatchable revoked sentinel, returns HTTP `401` across all Bearer/Gateway/MCP/OAuth endpoints, and can only be reactivated by `admin`.
3. **Q-D3 (`auth_settings` Reuse)**: Store global runtime Gateway/ODC settings inside existing Master DB `auth_settings` using `gw.*` and `odc.*` key prefixes (mirroring `ai.*` in `runtime_settings.py`), with `os.environ` taking precedence during tests when explicitly set (matching `_is_rest_auth_required()`).
4. **Q-D4 (No Foreign Keys in SQLite-Compatible DDL)**: Follow `auth.py` and `014_*.sql` conventions — omit SQL `FOREIGN KEY` constraints (since `core/db.py` sets `PRAGMA foreign_keys=OFF` on SQLite) and enforce referential integrity inside atomic Python service transactions.

---

## 1. Background, Architecture & Deployment Mode (Option A)

### 1.1 Business & Architectural Goal

Instead of operating two disjoint identity systems and a 9-container LiteLLM/Langfuse/ClickHouse stack alongside Project-Brain, **Project-Brain (`develop-ges`)** acts as the single **Unified Control Plane** for the 100% local ODC ecosystem:

1. **Hierarchical Multi-Tier IAM** (`admin` → `pm` → project members + `auditor`) using existing Project-Brain accounts and PBKDF2-HMAC-SHA256 (`310,000` iterations) password hashes.
2. **CodeVista-Native OAuth 2.0 PKCE + RFC 8628 Device Flow Broker** so unmodified `code-ges-gen` clients (CLI, VS Code VSIX, Desktop) authenticate directly against Project-Brain.
3. **Local LLM API Gateway (`/v1/*`)** proxying OpenAI-compatible inference to the **Mac Mini M5 Pro 48 GB** running **LM Studio Server**, with alias masking, fair concurrency queueing, disconnect cancellation, quotas, DLP secret masking/blocking, and metadata-first audit logging.
4. **Multi-Role Knowledge Base & MCP (`/mcp`, `/mcp-http`)** preserving strict 3-tier DB isolation (`projectbrain_ges` Master + `pb_proj_*` per-project DBs) and M9 Document ACLs, shared by both human workbenches and `code-ges-gen`.

### 1.2 System Topology Diagram

```mermaid
flowchart TB
    subgraph Clients["ODC Internal Developer Workstations (LAN)"]
        CV["CodeVista (code-ges-gen)\nCLI · VS Code VSIX · Desktop\n(requireAuth + lockProviders)"]
        WEB["Project-Brain Web Workbench\nAdmin · PM · Tech Lead · BA · Dev · QC · Trainee · Auditor"]
    end

    subgraph Ubuntu["Ubuntu Server (192.168.80.70 · Xeon 16 vCPU · 30 GB RAM)"]
        PB["Project-Brain GES Instance (develop-ges)\nListen: 0.0.0.0:8090 (Option A Parallel)"]
        subgraph Subsystems["Unified Control Plane Subsystems"]
            IAM["1. Hierarchical IAM & ODC Auth\n8 Role Presets · PM Delegation\n1-Click Offboarding Kill Switch"]
            OAUTH["2. CodeVista OAuth/Device Broker\n/oauth/* · /device* · PKCE S256\nRefresh Rotation + Reuse Detection"]
            GW["3. Local LLM Gateway (/v1/*)\nPure-ASGI Middleware · Alias Map\nFair Queue · Quotas · DLP Engine"]
            KB["4. Multi-Role KB & MCP\nCodeGraph AST · Silent RAG · M9 ACL\nOnboarding/Handover · /mcp-http"]
        end
        PG[("Existing projectbrain-postgres\n127.0.0.1:5432 (PG 16 + pgvector + pg_trgm)\nMaster DB: projectbrain_ges\nTenant DBs: pb_proj_*")]
        LEGACY["Existing Project-Brain Instance\nPort: 8080 · Master DB: projectbrain\n(Untouched / Isolated)"]
    end

    subgraph MacMini["Mac Mini M5 Pro 48 GB (LAN Inference Node)"]
        PF["macOS pf Firewall\nAllow TCP 1234 ONLY from 192.168.80.70\n(Block direct dev workstation access)"]
        LMS["LM Studio Server (:1234/v1)\nOpenAI-Compatible Chat + Tools + Embeddings"]
        PF --> LMS
    end

    CV -->|"OAuth /oauth/* · LLM /v1/* · MCP /mcp-http"| PB
    WEB -->|"HTTP/HTTPS REST + SSE (:8090)"| PB
    PB --> IAM & OAUTH & GW & KB
    IAM & OAUTH & GW & KB --> PG
    GW -->|"LAN HTTP (follow_redirects=False)"| PF
    KB -->|"Internal Copilot / BA / QC / Blind-Spot"| GW
    LEGACY --- PG
```

> [!IMPORTANT]
> **Zero-Bypass Network Enforcement**: On the Mac Mini M5 Pro host, `pf` (and/or LM Studio network ACL) MUST restrict inbound connections to LM Studio port `1234` strictly to `192.168.80.70`. Developer workstations MUST never reach LM Studio directly; all inference transits Project-Brain Gateway (`:8090`).

### 1.3 Option A Parallel Deployment Specification

The `develop-ges` instance runs side-by-side with the existing Project-Brain instance on Ubuntu `192.168.80.70` with zero shared state except the PostgreSQL 16 engine process:

| Parameter | Existing Instance (Untouched) | GES ODC Instance (`develop-ges`) | Automated Test Mode (SQLite Parity) |
| :--- | :--- | :--- | :--- |
| Host / Bind | `192.168.80.70:8080` | `192.168.80.70:8090` (`0.0.0.0:8090` behind Nginx) | FastAPI `TestClient` / ASGI in-process |
| Metadata Backend (`OM_METADATA_BACKEND`) | `postgres` | `postgres` | `sqlite` |
| Master DB | `projectbrain` (`127.0.0.1:5432`) | `projectbrain_ges` (`127.0.0.1:5432`) | Temporary file `sqlite:///<tmp>/ges_test.db` |
| Tenant DB Prefix | `pb_proj_*` | `pb_ges_proj_*` (recommended via env `PB_PROJECT_DB_PREFIX` if sharing PG cluster with identical `project_id`s, else distinct `project_id`s; see `T-15` in Threat Matrix) | `sqlite:///<tmp>/tenants/pb_proj_*.db` |
| Public Base URL (`PB_PUBLIC_BASE_URL`) | `http://192.168.80.70:8080` | `http://192.168.80.70:8090` (or internal HTTPS origin) | `http://testserver` |
| Public Gateway URL (`PB_PUBLIC_GATEWAY_URL`) | N/A | `http://192.168.80.70:8090/v1` | `http://testserver/v1` |
| Air-Gap Lock (`PB_ODC_LOCAL_ONLY`) | `false` (default) | **`true`** | Tested both `true` and `false` |
| Self-Registration (`PB_ALLOW_REGISTRATION`) | configurable | **`false`** (hard-locked when `PB_ODC_LOCAL_ONLY=true`) | Tested both |
| Mandatory REST Auth (`PB_REQUIRE_REST_AUTH`) | configurable | **`true`** (hard-locked when `PB_ODC_LOCAL_ONLY=true`) | Tested both |
| Upstream Inference | Ollama / Cloud | Mac Mini M5 Pro LM Studio (`http://<MAC_MINI_LAN_IP>:1234/v1`) | Mock OpenAI HTTP/SSE server on `127.0.0.1:<ephemeral>` |
| Secret Encryption Key (`PB_SECRET_KEY`) | Instance-specific | Unique 32-byte random CSPRNG secret in `.env.ges` (never committed) | Fixed test fixture secret |
| `PB_NO_PROXY` | Internal CIDRs | Must include `localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12` | Loopback |

> [!WARNING]
> **Shared PostgreSQL Cluster Tenant DB Name Collision Check**: In `core/tenant_manager.py:146-162`, `sanitize_project_db_name(project_id)` deterministically produces `pb_proj_{clean_proj[:36]}_{hash8}` without scoping by Master DB name. Because Option A shares `projectbrain-postgres` (`127.0.0.1:5432`) between `projectbrain` and `projectbrain_ges`, creating a project with the **same `project_id`** on both instances would map to the same tenant DB name unless either: (a) `PB_PROJECT_DB_PREFIX` (default `pb_proj_`, set to `pb_ges_proj_` on the `:8090` instance) is honored in `sanitize_project_db_name()`, or (b) project IDs are strictly disjoint (e.g., `ges-*`). Option (a) is **mandatory** for safe isolation in Option A.

### 1.4 Proposed Code Layout & Module DAG (3 Phases)

New packages follow Project-Brain's existing layering (`src/projectbrain/`):

- `src/projectbrain/gateway/` (new cohesive package):
  - `config.py` — Typed resolution of `PB_ODC_*`, `PB_GATEWAY_*`, `PB_OAUTH_*` env + `auth_settings` overrides (`gw.*`, `odc.*`) with fail-closed `PB_ODC_LOCAL_ONLY` locking.
  - `validators.py` — `validate_internal_upstream_url()`, DNS rebinding resolver guard, `validate_redirect_uri()`, `validate_authorize_params()`, `verify_pkce_s256()`, `validate_user_code()`.
  - `dlp.py` — Port of `masked_langfuse.py` (`mask_text`, `mask_object`, `scan_blocking_secrets`, `shannon_entropy`, `is_placeholder`, `sanitize_header_token`, `SecretBlockedError`, safe custom regex compiler).
  - `schema.py` — Idempotent `ensure_gateway_schema()` (SQLite + PostgreSQL 16 dual-compat) matching migration `016_ges_odc_gateway_ecosystem.sql`.
  - `presets.py` — Canonical 8 ODC Role Presets definition (`ODC_ROLE_PRESETS`), anti-escalation validation helpers (`validate_pm_target_scope`, `validate_pm_role_assignment`, `validate_quota_ceiling`).
  - `offboarding.py` — Atomic `offboard_user()` Kill Switch + in-process `ActiveStreamRegistry` for immediate cancellation of in-flight SSE streams.
  - `oauth_service.py` — Authorization codes, RFC 8628 device codes, refresh token rotation with atomic family reuse detection, CSRF nonce challenges, token issuance (`pb_gw_`, `pbrt_`, `pbac_`, `pbdc_`).
  - `upstream_pool.py` — `UpstreamRegistry`, LM Studio `/v1/models` sync, health probes, `FairConcurrencyQueue` (bounded semaphore + per-user fair FIFO + disconnect cancellation).
  - `quota.py` — Sliding-window RPM/TPM enforcement + atomic `gateway_usage_daily` token accounting.
  - `proxy.py` — OpenAI-compatible async proxy (`httpx.AsyncClient(follow_redirects=False)`), streaming SSE passthrough with `include_usage` injection, tool calls, `reasoning_content`, embeddings, error sanitization, and `gateway_audit_logs` writer + retention purge.
  - `onboarding.py` — Project-scoped CodeVista Onboarding Kit (`codevista.json` + MCP config) & Role-based Onboarding/Handover Hub Pack generator.
- `src/projectbrain/server/routes/`:
  - `oauth_broker.py` — `/oauth/*` and `/device*` routes + minimal CSP-nonced bilingual (EN/VI) HTML templates.
  - `gateway_v1.py` — Pure-ASGI `_GatewayAsgiMiddleware` handling `/v1/models`, `/v1/chat/completions`, `/v1/embeddings` (Phase 2: `/v1/responses`).
  - `pm_team.py` — `/pm/team/*` delegated user lifecycle, key management, usage, and project audit endpoints.
  - `admin_gateway.py` — `/admin/gateway/*` upstream registry, model aliases, project policy ceilings, queue status, audit viewer/purge, and `/audit/*` read-only auditor endpoints.
- `src/projectbrain/migrations/016_ges_odc_gateway_ecosystem.sql` — Canonical dual-compat migration SQL.
- Minimal targeted updates to existing files: `core/db.py` (`_MASTER_ONLY_TABLES`), `core/tenant_manager.py` (`PB_PROJECT_DB_PREFIX`), `core/config.py` (new env fields), `server/routes/auth.py` (extend `PERSONA_CAPABILITIES`, `PERSONA_DEFAULT_ROUTES`, `_READER_INTERNAL_CAPABILITIES`, `_clamp_persona_capabilities`, `status='disabled'`, `PB_ODC_LOCAL_ONLY` locks), `server/api.py` (mount `_GatewayAsgiMiddleware` + routers + `/oauth/*`, `/device*` bypass + `/pm/search/stream` in `_READ_ONLY_POST_ROUTES`), `ai/runtime_settings.py` (air-gap lock + shared Gateway internal client hook), `server/routes/kb.py` (`capability="export:download"` enforcement), `server/routes/sources.py` & `plugins_v3.py` (connector/webhook air-gap lock).

```mermaid
flowchart LR
    subgraph P1["Phase 1: Core Pilot (IAM + OAuth + Gateway + Air-Gap/DLP)"]
        M1["gateway/schema + presets + offboarding"]
        M2["gateway/validators + dlp + config"]
        M3["gateway/oauth_service + routes/oauth_broker"]
        M4["gateway/upstream_pool + quota + proxy + routes/gateway_v1"]
        M5["routes/pm_team + routes/admin_gateway (API)"]
    end
    subgraph P2["Phase 2: Console UI, PM Workbench & Onboarding Kit"]
        M6["Admin Gateway Console UI"]
        M7["PM Team Delegation UI"]
        M8["gateway/onboarding (codevista.json + MCP)"]
    end
    subgraph P3["Phase 3: Handover Hub & Ubuntu Hardening"]
        M9["Onboarding / Handover Hub Pack"]
        M10["Ubuntu :8090 + Mac Mini pf + E2E pytest"]
    end
    M1 --> M3 & M5
    M2 --> M3 & M4
    M4 --> M5
    M1 & M4 & M5 --> M6 & M7
    M3 & M4 --> M8
    M8 --> M9
    M6 & M7 & M9 --> M10
```

---

## 2. Formal Verification Invariants (`INV-01` through `INV-12`)

Every invariant below is **mandatory** and must have automated positive and negative regression tests in Stage 4.

### `INV-01`: Hierarchical IAM & Project Boundary Lock
- **Delegation Tree**: `admin` (Tier 1) → `pm` (Tier 2) → `{tech_lead, ba, developer, qc, trainee}` (Tier 3). `auditor` is created and managed exclusively by `admin`. Legacy `client` (`portal:only`) is managed exclusively by `admin` (preserving Q4 Locked Option A).
- **Formal Condition**: For every request by actor $a$ with `primary_persona == "pm"` (and `role != "admin"`) operating on target user $t$ via `/pm/team/*`:
  1. $a.\text{allowed\_projects}$ MUST NOT be `'__none__'` or `'*'` (a `pm` must hold an explicit non-empty set of project IDs $P_a$; wildcard `'*'` on a `pm` fails closed on team management with HTTP `403`).
  2. **Create**: Requested `allowed_projects` $P_{\text{req}}$ MUST be non-empty, MUST NOT contain `'*'`, and MUST satisfy $P_{\text{req}} \subseteq P_a$. If omitted, default is the single active project context (if unambiguous and in $P_a$), else HTTP `400`.
  3. **Read / List**: `pm` may list/inspect user $t$ iff $P_t \neq \emptyset$ and ($P_t \subseteq P_a$ OR ($P_t \cap P_a \neq \emptyset$ for read-only membership visibility, clearly flagging external project count without leaking foreign project names/IDs)).
  4. **Update / Reset Password / Suspend / Offboard / Key Revoke**: $a$ may mutate target $t$ iff **all** of:
     - $t.\text{username} \neq a.\text{username}$ (no self-modification of scope/quota/status via PM endpoint),
     - $t.\text{role\_preset} \in \{\text{tech\_lead}, \text{ba}, \text{developer}, \text{qc}, \text{trainee}\}$,
     - $P_t \neq \emptyset$ and `'*'` $\notin P_t$ and $P_t \subseteq P_a$ (strict subset — prevents a PM of project A from disabling or resetting a shared developer who also belongs to project B outside PM A's scope; returns HTTP `403` and logs `pm_cross_project_denied`!).
     - Exception for **shared developer key/membership removal**: A PM of project A MAY revoke a `gateway_keys` entry whose `project_id` is in $P_a$ or remove project A from a user's `allowed_projects` (only if `t.role_preset` is Tier 3) without touching project B access.
- **Violation Response**: HTTP `403` + `auth_audit_logs` record (`status='denied'`).

### `INV-02`: Strict Role & Capability Ceiling (Anti-Escalation)
- **Formal Condition**:
  1. When actor $a$ is `pm` (`role != "admin"`):
     - Requested `role_preset` MUST be in `{"tech_lead", "ba", "developer", "qc", "trainee"}`. Any attempt to assign `"admin"`, `"pm"`, `"auditor"`, `"client"`, or arbitrary custom `capabilities` / `base_role` returns HTTP `403` (never silently downgraded!).
     - `pm` can NEVER assign `iam:admin`, `iam:manage_team`, `gateway:admin`, `audit:read_global`, or `portal:only`.
     - `pm` can NEVER mutate `/auth/accounts*`, `/auth/personas*`, `/auth/settings*`, `/admin/gateway/*`, or `/pm/ai-settings` (HTTP `403`).
     - `pm` can NEVER grant MCP `allowed_tools` outside the target preset's allowed MCP scope or wider than `a.allowed_tools` (`_intersect_scopes`).
     - `pm` can NEVER reactivate a user whose `status == 'disabled'` (permanently offboarded); only `admin` can reactivate `'disabled'` accounts.
  2. `_clamp_persona_capabilities()` MUST enforce role ceiling on every token resolution so manual DB edits to `account_persona_profiles.capabilities_json` cannot escalate privileges:
     - `effective_role == "reader"`: if `primary_persona == "client"`, retain only `_CLIENT_ALLOWED_CAPABILITIES` (always containing `"portal:only"`); if `primary_persona == "trainee"`, retain only `_TRAINEE_ALLOWED_CAPABILITIES`; if `primary_persona == "auditor"`, retain only `_AUDITOR_ALLOWED_CAPABILITIES`; otherwise retain only `_READER_INTERNAL_CAPABILITIES`.
     - `effective_role == "collaborator"`: strip `"iam:admin"`, `"gateway:admin"`, `"audit:read_global"`, and `"portal:only"`.
     - `primary_persona != "client"`: `"portal:only"` is forbidden (HTTP `400` on write, stripped on read).
     - `primary_persona == "admin"` or `base_role == "admin"`: cannot demote, suspend, disable, or delete the last active `admin` account (HTTP `400`).
     - **Default Seed Token Guard**: `pb_tok_admin` (`has_default_token == True`) is rejected with HTTP `403` on governance signing, PM/Admin Gateway upstream mutations, and offboarding when `PB_ODC_LOCAL_ONLY=true` (forcing rotation on Day 0).

### `INV-03`: 8 Pre-Configured ODC Role Presets (Exact Capability Matrix)

All 8 ODC presets live in `src/projectbrain/gateway/presets.py` and synchronize into `auth.PERSONA_CAPABILITIES` and `auth.PERSONA_DEFAULT_ROUTES`. Legacy `client` stays intact for backward compatibility with Q4 Locked Option A (`test_security_iam_v31.py`).

| `role_preset` (`primary_persona`) | `base_role` | Creatable By | Exact Capabilities Tuple | `default_route` | Default MCP `allowed_tools` | Default LLM Gateway Access | Doc / KB / Export ACL |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`admin`** (`odc_admin` alias) | `admin` | `admin` only | All existing `admin` caps + `"iam:manage_team"`, `"gateway:admin"`, `"audit:read_global"`, `"audit:read"`, `"dlp:read"`, `"usage:read"`, `"iam:read"`, `"onboarding:read"`, `"copilot:ask"` | `/app/overview` | `*` | All enabled aliases; global quota admin | Full access; seed token blocked on destructive/signing ops |
| **`pm`** | `collaborator` | `admin` only | `"doc:write"`, `"doc:approve"`, `"doc:baseline"`, `"doc:comment"`, `"release:gate"`, `"release:waive"`, `"learning:approve"`, `"learning:submit_feedback"`, `"uat:signoff"`, `"tracker:sync"`, `"export:download"`, `"iam:manage_team"`, `"audit:read_project"`, `"dlp:read_project"`, `"usage:read_project"`, `"onboarding:read"`, `"copilot:ask"` | `/app/pm/release-gate` | Read + PM/Doc/KB tools (excluding `projectbrain_toggle_plugin`) | Chat/Copilot + optional Coding aliases (≤ project ceiling) | Full project KB/Doc hub; delegated user mgmt strictly within `allowed_projects` |
| **`tech_lead`** | `collaborator` | `admin`, `pm` | `"doc:write"`, `"doc:approve"`, `"doc:baseline"`, `"doc:comment"`, `"adr:approve"`, `"contract:approve"`, `"release:waive"`, `"learning:approve"`, `"learning:submit_feedback"`, `"code:sync"`, `"export:download"`, `"onboarding:read"`, `"copilot:ask"` | `/app/docs?view=approvals` | `*` minus admin tools | Full Coding + Architect aliases (high tier, ≤ project ceiling) | Full CodeGraph + approve ADR/Contract/Learned Rules + Handover Pack |
| **`ba`** | `collaborator` | `admin`, `pm` | `"doc:write"`, `"doc:approve"`, `"doc:baseline"`, `"doc:comment"`, `"req:write"`, `"rtm:export"`, `"copilot:publish"`, `"learning:approve"`, `"learning:submit_feedback"`, `"export:download"`, `"onboarding:read"`, `"copilot:ask"` | `/app/ba/requirements` | Doc/Req/RTM/Memory read+write (no `code:sync` by default) | Analysis/Writer aliases (Copilot & BA extract) | BA Workspace, Spec Studio, RTM; no CodeGraph write by default |
| **`developer`** | `collaborator` | `admin`, `pm` | `"doc:write"`, `"doc:comment"`, `"code:sync"`, `"kb:build"`, `"qa:run"`, `"export:download"`, `"learning:submit_feedback"`, `"onboarding:read"`, `"copilot:ask"` | `/app/overview` | CodeGraph + Memory + Doc draft/comment + Sync | Coding aliases via `code-ges-gen` (scoped, expiring keys) | CodeGraph + draft Docs + MCP; no `doc:approve` or `release:gate` |
| **`qc`** | `collaborator` | `admin`, `pm` | `"doc:comment"`, `"qa:etl"`, `"qa:oracle"`, `"qa:rca"`, `"qa:run"`, `"uat:write"`, `"uat:signoff"`, `"tracker:push"`, `"export:download"`, `"learning:submit_feedback"`, `"onboarding:read"`, `"copilot:ask"` | `/app/qa/workbench` | QA/UAT/RTM/Memory read + QA write | QC/Testcase aliases (≤ project ceiling) | QC Workbench, UAT, RCA; cannot edit `approved` documents |
| **`trainee`** *(new)* | `reader` | `admin`, `pm` | `"doc:read_approved"`, `"onboarding:read"`, `"copilot:ask"` | `/app/onboarding` | Read-only allowlist (`memory_search`, `codegraph_query`, `graphify_query`, `doc_list_accessible`, `doc_read_approved`) | Small/fast aliases ONLY; low quota (e.g., 10 RPM / 20K TPM / 200K daily tokens) | **Approved docs only** + Onboarding Pack + Copilot Q&A; **NO** `export:download`, **NO** KB/Doc/Code write, **NO** bulk export (`POST /kb/export`, `GET /kb/exports/*` → `403`) |
| **`auditor`** *(new)* | `reader` | `admin` only | `"audit:read"`, `"audit:read_global"`, `"dlp:read"`, `"usage:read"`, `"iam:read"` *(if `allowed_projects != '*'`, scoped to assigned projects without `audit:read_global`)* | `/app/admin/audit` | `__none__` (MCP blocked by default; read-only REST audit APIs only) | **DENY** (`llm_enabled = 0`; `/v1/chat/completions` & `/v1/embeddings` → HTTP `403`) | Read-only Audit Logs, DLP Alerts, Usage & Access Matrix; **NO** `export:download`, **NO** document content mutation, **NO** inference |
| *`client` (legacy compat)* | `reader` | `admin` only | `"portal:only"`, `"doc:read_approved"`, `"doc:comment"`, `"learning:submit_feedback"`, `"uat:client_signoff"`, `"export:download"` | `/app/portal` | Blocked by `_McpAsgiMiddleware` | **DENY** (`llm_enabled = 0`) | Strictly `portal:only` (Q4 Locked Option A preserved unchanged) |

**Exact Existing Code Enforcement Alignment**:
- Expand `auth._READER_INTERNAL_CAPABILITIES` carefully or replace single-set clamping in `_clamp_persona_capabilities()` with per-persona reader allowlists:
  - `_TRAINEE_ALLOWED_CAPABILITIES = frozenset({"doc:read_approved", "onboarding:read", "copilot:ask"})`
  - `_AUDITOR_ALLOWED_CAPABILITIES = frozenset({"audit:read", "audit:read_global", "audit:read_project", "dlp:read", "dlp:read_project", "usage:read", "usage:read_project", "iam:read"})`
  - `_READER_INTERNAL_CAPABILITIES = frozenset({"doc:read_approved", "export:download"})` (unchanged fallback for unknown internal reader personas)
- In `server/routes/kb.py`, add `capability="export:download"` to `POST /kb/export`, `GET /kb/exports/list`, and `GET /kb/exports/download`.
- In `server/api.py`, add `"/pm/search/stream"` to `_READ_ONLY_POST_ROUTES`, and keep `role == "reader"` mutation blocking active for `trainee` and `auditor`.
- In `graphify_engine/doc_scope_engine.py`, treat `norm_persona in ("client", "trainee")` as `eff_approved_only = True` so trainees only read approved documents.
- Note: `auditor` must also be blocked from `/sources/documents/*/download` unless explicitly granted; default `auditor` sees metadata/audit rows, NOT raw source documents/code.

### `INV-04`: Quota & Model Ceiling Delegation
- **Formal Condition**: For every user $u$ with `user_llm_policies` row $U$ in project $p$ having `project_policies` row $P$:
  1. Effective model set: $M_{\text{eff}}(u, p) = M_{\text{enabled\_global}} \cap M_P \cap M_U$, where an empty/NULL $M_P$ means `[]` (no models allowed) unless `project_policies.allow_all_models == 1`, and NULL $M_U$ inherits $M_P$.
  2. When a `pm` creates or updates $U$ for user $u$ in project $p$:
     - Every model alias in $M_U$ MUST be in $M_P$; otherwise HTTP `403` (`model_exceeds_project_ceiling`).
     - If $P.\text{max\_rpm\_limit}$ is non-NULL, $U.\text{rpm\_limit}$ MUST be non-NULL (or inherit $P.\text{max\_rpm\_limit}$) and satisfy $0 \le U.\text{rpm\_limit} \le P.\text{max\_rpm\_limit}$.
     - Same rule for `tpm_limit ≤ P.max_tpm_limit`, `daily_token_limit ≤ P.max_daily_token_limit`, `max_concurrent_requests ≤ P.max_concurrent_requests`.
     - Submitting `null` or a negative number to bypass a cap returns HTTP `400`/`403`.
  3. **Hard-Deny for `auditor` & `client`**: `llm_enabled` is forced `0` regardless of request body; gateway calls return HTTP `403 {"error": {"message": "Role is not permitted to invoke LLM inference", "type": "permission_error", "code": "llm_forbidden"}}`.
  4. **Project-Level Aggregate Daily Cap**: Even if individual user caps have headroom, if $\sum_{u \in p} \text{tokens\_used\_today}(u, p) \ge P.\text{project\_daily\_token\_limit}$, requests for project $p$ return HTTP `429` (`project_quota_exceeded`).
  5. **Key Expiry Ceiling**: For non-admin roles (especially `developer` and `trainee`), `gateway_keys` and `auth_api_keys` issued by a PM MUST have an explicit `expires_at` capped at `P.max_key_ttl_days` (default `30` days, hard max `90` days unless Admin overrides).

### `INV-05`: 1-Click Offboarding Kill Switch (Immediate HTTP 401)
- **Trigger**: `POST /pm/team/users/{username}/offboard` (Admin or authorized PM per `INV-01`) or `POST /auth/accounts/{username}/offboard` (Admin).
- **Atomic Transaction** (single DB commit, all-or-nothing, `now = int(time.time())`):
  1. Verify caller authority (`INV-01`, `INV-02`, not last active `admin`).
  2. `UPDATE mcp_accounts SET status = 'disabled', token = ?, disabled_at = ?, disabled_by = ?, disabled_reason = ?, updated_at = ? WHERE username = ?` where new `token` is `f"__revoked__{secrets.token_hex(24)}"` (preserving `UNIQUE` constraint while permanently invalidating any cached primary `pb_tok_*`).
  3. `UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL`.
  4. `UPDATE auth_api_keys SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL`.
  5. `UPDATE oauth_refresh_tokens SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL`.
  6. `UPDATE gateway_keys SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL`.
  7. `UPDATE oauth_codes SET consumed_at = ? WHERE username = ? AND consumed_at IS NULL`.
  8. `UPDATE oauth_device_codes SET status = 'denied', decided_at = ? WHERE username = ? AND consumed_at IS NULL AND status IN ('pending', 'approved')`.
  9. Write `user_offboarded` audit event into `auth_audit_logs` with counts (`sessions_revoked`, `api_keys_revoked`, `refresh_tokens_revoked`, `gateway_keys_revoked`, `oauth_codes_invalidated`, `device_codes_denied`).
  10. Immediately cancel all active in-flight SSE/LLM streams belonging to `username` via `ActiveStreamRegistry.cancel_user(username)`.
- **Post-Condition**: Zero token/account caching on auth lookup! The very next request using ANY prior Web session cookie/token (`pb_sess_*`), PAT/MCP key (`pb_pat_*`), primary account token (`pb_tok_*`), OAuth refresh token (`pbrt_*`), or Gateway access key (`pb_gw_*`) against `/v1/*`, `/oauth/userinfo`, `/oauth/token` (refresh/code/device), `/mcp`, `/mcp-http`, or protected REST routes MUST return **HTTP `401`** immediately.
  - Note: `/oauth/userinfo` and `/v1/*` return `401 {"error": "invalid_token"}` (or OpenAI error envelope on `/v1/*`), matching `gateway.ts:720` (`isInvalidGrantError` treats `401`, `invalid_grant`, `invalid_token` as revoked so CodeVista clears its local credential and prompts re-login).
  - `/oauth/token` returns `400 {"error": "invalid_grant"}` on revoked refresh/auth code and `400 {"error": "access_denied"}` on disabled device code (matching `oauth.ts:795-797`, `837-839`, `896-900`).
  - `/auth/login` returns `403` for `'suspended'` (preserving existing test expectations) and `401` (or generic auth failure without leaking disabled status) / `403` for `'disabled'` — specifically: **POST `/auth/login` MUST return HTTP `403`** with detail `"Account is disabled."` ONLY after password verification succeeds (to prevent username enumeration!), and `401` if password fails or user is unknown. On `/oauth/login` and `/device/approve`, return HTTP `401` with generic message `"Invalid username/email, password, or account disabled."` (exact parity with `oauth.ts:478-484` & `683-689`).

### `INV-06`: CodeVista Native OAuth 2.0 PKCE (`S256`) & RFC 8628 Device Flow Parity
- Exact wire-format compatibility with `code-ges-gen/services/gateway-broker/src/routes/oauth.ts` and `code-ges-gen/packages/core/src/gateway.ts`:
  - `client_id` MUST equal `"codevista"`.
  - `response_type` MUST equal `"code"`.
  - `code_challenge_method` MUST equal `"S256"`. Plain PKCE is strictly rejected (`400`).
  - `code_challenge` regex: `^[A-Za-z0-9_-]{43,128}$`.
  - `code_verifier` regex: `^[A-Za-z0-9._~-]{43,128}$`; verify `base64url_nopad(SHA256(ascii(code_verifier))) == code_challenge` using `hmac.compare_digest()`.
  - `state`: printable string length `8..256`, no ASCII control chars (`[\x00-\x1f\x7f]`).
  - `redirect_uri`: strict RFC 8252 loopback regex matching `validators.ts:15`:
    `^http://(127\.0\.0\.1|localhost|\[::1\]):([1-9]\d{0,4})/callback$`
    with `1 <= port <= 65535`, no userinfo (`@`), no query (`?`), no fragment (`#`), no control chars, length `<= 512`.
  - `device_id`: optional, max 128 chars, no control chars. `client_type`: optional, max 64 chars, no control chars.
  - **CSRF Double-Submit + Context Binding**:
    - `GET /oauth/authorize` issues random 32-byte hex `csrf_token` (hidden form field) + random 32-byte hex `nonce` (`HttpOnly`, `SameSite=Lax`, `Path=/oauth`, `Secure` iff HTTPS, `Max-Age=900` cookie `pb_oauth_nonce`). Stores SHA-256 hashes + `context_hash = SHA256(canonical_json(authorize_params))` in `oauth_csrf_tokens`.
    - `POST /oauth/login` atomically consumes matching row in `oauth_csrf_tokens` (`used_at IS NULL AND expires_at > now`) before checking credentials; mismatch returns HTTP `403`.
    - `GET /device` / `POST /device/approve` use identical CSRF flow with `flow='device_approve'`, `Path=/device`, cookie `pb_device_nonce`, `context_hash=NULL`.
  - **Timing-Safe Password Check & Rate Limiting**:
    - Login form accepts `identifier` OR `email` OR `username`, resolves `LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)` (matching `auth.py:1649`).
    - Unknown account performs a dummy PBKDF2-HMAC-SHA256 (`310,000` iterations) verification to mitigate timing side-channels.
    - Respects existing account lockout (`auth_lockout_max_attempts=5`, `auth_lockout_seconds=300`) AND sliding-window rate limiters per IP (`PB_OAUTH_RATE_LIMIT_IP_MAX=20` per 900s) and per identifier (`PB_OAUTH_RATE_LIMIT_USER_MAX=10` per 900s).
  - **Authorization Code TTL**: `PB_OAUTH_AUTH_CODE_TTL_SECONDS` (default `60`). Single-use atomic claim (`UPDATE oauth_codes SET consumed_at=? WHERE code_hash=? AND consumed_at IS NULL AND expires_at > ?`). Redirect URI must match byte-for-byte.
  - **Device Flow (RFC 8628)**:
    - `device_code`: `f"pbdc_{secrets.token_urlsafe(32)}"` (stored as SHA-256 hex).
    - `user_code`: 8 chars from unambiguous 32-char alphabet `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`, formatted `XXXX-XXXX`; normalized case-insensitively on input stripping dashes/spaces.
    - TTL: `PB_OAUTH_DEVICE_CODE_TTL_SECONDS` (default `600`). Poll interval: `PB_OAUTH_DEVICE_POLL_INTERVAL_SECONDS` (default `5`).
    - Polling faster than `interval_seconds` (tracked via `last_polled_at`) increments `slow_down_count` and returns HTTP `400 {"error": "slow_down"}` (increasing effective required interval by `+5s` up to `30s`).
    - Unapproved returns HTTP `400 {"error": "authorization_pending"}`; denied returns `400 {"error": "access_denied"}`; expired returns `400 {"error": "expired_token"}`; already consumed/unknown returns `400 {"error": "invalid_grant"}`.
    - `PB_OAUTH_ALLOW_DEVICE_FLOW=false` disables `/oauth/device/code` and `/device*` with HTTP `403`.
  - **Required `user.email` Guarantee**: CodeVista's `TokenUserSchema` and `UserInfoSchema` require `user.email: string`. If `mcp_accounts.email` is NULL/empty, synthesize `f"{username}@{PB_OAUTH_FALLBACK_EMAIL_DOMAIN}"` (default `odc.local`).
  - **Strict OAuth Security Headers**: Every HTML response on `/oauth/authorize`, `/oauth/login`, `/device`, `/device/approve` emits:
    `Content-Security-Policy: default-src 'none'; script-src 'nonce-<rand>'; style-src 'nonce-<rand>'; img-src 'self' data:; connect-src 'self'; form-action 'self' <redirect_origin_if_authorize>; base-uri 'none'; frame-ancestors 'none'`
    plus `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, `Pragma: no-cache`. Every JSON response on `/oauth/*` emits `default-src 'none'; frame-ancestors 'none'` and `Cache-Control: no-store`.
  - **Token Secret Storage**: ZERO plaintext tokens stored. `oauth_codes.code_hash`, `oauth_device_codes.device_code_hash`, `oauth_refresh_tokens.token_hash`, `gateway_keys.token_hash`, and `oauth_csrf_tokens.{token_hash,nonce_hash}` store SHA-256 hex digests only.
  - **Key Formats**: Access key `pb_gw_<base64url_32B>`, refresh token `pbrt_<base64url_32B>`, auth code `pbac_<base64url_32B>`, device code `pbdc_<base64url_32B>`.

### `INV-07`: Refresh Token Rotation with Atomic Family Reuse Detection
- Every `authorization_code` or `device_code` exchange creates a new `family_id = f"fam_{uuid4().hex}"`.
- Every `refresh_token` exchange executes inside a single atomic DB transaction:
  1. Look up `oauth_refresh_tokens` by `token_hash = SHA256(refresh_token)`. If not found → HTTP `400 {"error": "invalid_grant"}`.
  2. **Reuse Detection**: If `consumed_at IS NOT NULL` OR `revoked_at IS NOT NULL`:
     - Immediately revoke the **entire family**:
       - `UPDATE oauth_refresh_tokens SET revoked_at = ? WHERE family_id = ? AND revoked_at IS NULL`
       - `UPDATE gateway_keys SET revoked_at = ? WHERE family_id = ? AND revoked_at IS NULL`
     - Emit `security.refresh_token_reuse` into `auth_audit_logs` (`status='warning'`, `actor_username=row.username`, `details={"family_id": ..., "revoked_keys_count": n}`).
     - Return HTTP `400 {"error": "invalid_grant", "error_description": "Refresh token reuse detected; session revoked"}`.
  3. **Atomic Claim (Race-Condition Guard)**:
     Execute `UPDATE oauth_refresh_tokens SET consumed_at = ? WHERE token_id = ? AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at > ?`.
     If `rowcount == 0` (concurrent duplicate refresh race or expired):
     - Re-read row; if `consumed_at IS NOT NULL` or `revoked_at IS NOT NULL`, trigger step 2 (family revoke + reuse alert).
     - Else if expired → revoke family's expired keys and return HTTP `400 {"error": "invalid_grant"}`.
  4. Verify user still exists and `status == 'active'` and role permits LLM (or keep login scoped; `auditor` / `client` cannot obtain LLM gateway keys — wait: return HTTP `403`/`invalid_grant` if `llm_enabled == 0`, preventing `auditor`/`client` from logging into CodeVista for inference).
  5. Insert new `oauth_refresh_tokens` (`parent_id = old.token_id`, same `family_id`) and new `gateway_keys` (`refresh_token_id = new_refresh_id`, same `family_id`), revoke the old `gateway_keys` associated with `old.token_id` (`revoked_at = now`).
  6. Note: Concurrent refresh protection MUST be serialized properly on both SQLite (via `BEGIN IMMEDIATE` or process mutex) and PostgreSQL (`SELECT ... FOR UPDATE` inside transaction).
- **Access & Refresh TTLs**:
  - `PB_OAUTH_ACCESS_TOKEN_TTL_SECONDS`: default `28800` (8h), matching `code-ges-gen/services/gateway-broker/src/config.ts:67`.
  - `PB_OAUTH_REFRESH_TOKEN_TTL_SECONDS`: default `2592000` (30d), matching `config.ts:68`.

### `INV-08`: Local LLM API Gateway Contract, Upstream Registry, Aliasing & Zero-Leakage
- **Endpoints** (pure-ASGI `_GatewayAsgiMiddleware` bypassing Starlette `BaseHTTPMiddleware`):
  - `GET /v1/models`
  - `POST /v1/chat/completions` (non-streaming JSON and streaming SSE `stream: true`, preserving `tools`, `tool_choice`, `parallel_tool_calls`, `response_format`, `reasoning_content`, `finish_reason`, `usage`)
  - `POST /v1/embeddings`
  - `POST /v1/responses` *(Phase 2 extension placeholder — returns HTTP `501` if disabled)*
- **Authentication**: Accepts **exclusively** `Authorization: Bearer <token>` header (rejects `?token=`, `?api_key=`, and `pb_session` cookie with HTTP `401` on `/v1/*` and `/oauth/userinfo`). Accepted token types:
  - `pb_gw_*` (CodeVista OAuth access key from `gateway_keys` — checks `revoked_at IS NULL`, `expires_at > now`, user `status == 'active'`, and `project_id` bound to key).
  - `pb_pat_*` (Project-Brain PAT ONLY when explicitly scoped with `llm:use` or created for programmatic gateway use, AND subject to same `project_id` + quota + role ceiling; `role='reader'` with `auditor`/`client` rejected with `403`).
- **Model Aliasing & Zero-Leakage**:
  - `gateway_models` maps public `alias_id` (e.g., `ges-coder-fast`, `ges-coder-pro`, `ges-ba-writer`, `ges-embed-local`) to `(upstream_id, upstream_model_name)`.
  - Client-requested `model` MUST match an enabled `alias_id` allowed for `(user, project)`. Direct requests using raw LM Studio model names, upstream IDs, or URLs are rejected with HTTP `404 {"error": {"message": "Model not found or not permitted", "type": "invalid_request_error", "code": "model_not_found"}}`.
  - Responses rewrite `model` field back to `alias_id` and strip upstream-identifying headers (`Server`, `X-LMStudio-*`, internal hostnames/IPs).
  - Upstream API keys (`gateway_upstreams.api_key_enc`) are encrypted at rest via `security_guards.encrypt_secret()` (`pbenc:v1:...`), decrypted only in-memory inside `proxy.py`, and masked on all Admin API responses.
  - All outbound `httpx` requests use `follow_redirects=False` and `trust_env=False` (or honor `PB_NO_PROXY` so corporate proxies never hijack LAN inference traffic!).
- **Unified Internal Consumption**: Project-Brain's internal AI pipelines (Workspace Copilot, BA Requirement Extractor, QC Testcase Generator, Blind-Spot Spec Synthesizer) call `gateway.proxy.invoke_internal_chat()` (pointing to the same active Mac Mini upstream registry & concurrency queue) when `ai.provider == "gateway"` or `local_ai` is configured against a registered upstream — eliminating any need to run Ollama on Ubuntu `192.168.80.70`.

### `INV-09`: Fair Concurrency Queue, Disconnect Cancellation & Quotas
- **Mac Mini 48 GB Protection**: Unified memory degrades severely under >2–3 concurrent long-context prompts. Each `gateway_upstreams` row configures:
  - `max_concurrent_requests` (default `2`, range `1..16`)
  - `max_queue_size` (default `20`, range `0..200`)
  - `queue_timeout_seconds` (default `60`, range `1..600`)
  - `request_timeout_seconds` (default `180`, range `5..900`)
- **Fair Scheduling**: When all `max_concurrent_requests` slots are busy on an upstream:
  - Queue enforces per-user fairness via round-robin across waiting `username` buckets (a single developer firing 10 rapid requests cannot starve 5 teammates).
  - If total queued waiters `>= max_queue_size` → immediately return HTTP `429` with `Retry-After: 5` and `code: "queue_full"`, audit `status='rate_limited'`.
  - If waiter exceeds `queue_timeout_seconds` → remove from queue, return HTTP `504` with `code: "queue_timeout"`, audit `status='error'`.
- **Disconnect Cancellation (Anti-DoS)**:
  - While queued OR streaming, an async disconnect monitor watches ASGI `receive()` for `{"type": "http.disconnect"}`.
  - On client disconnect (or `ActiveStreamRegistry.cancel_user()` from Offboarding Kill Switch):
    1. Immediately cancel the waiter future (if queued) OR close/cancel the upstream `httpx` streaming task (if active) so LM Studio stops generating KV-cache tokens.
    2. Release the upstream concurrency slot in a `finally:` block within `< 500ms`.
    3. Record `gateway_audit_logs` row with `status='cancelled'`, partial/estimated tokens, and `latency_ms`.
- **Rate & Token Quotas**:
  - **RPM**: `SlidingWindowRateLimiter` (60s window) keyed by `(username, project_id, "rpm")`. Breach → HTTP `429`, `Retry-After`, audit `status='rate_limited'`.
  - **TPM**: Rolling 60s token bucket keyed by `(username, project_id, "tpm")`, reserving estimated prompt tokens (`len(serialized_input) // 4 + 64`) before dispatch and reconciling actual `total_tokens` after completion. Breach → HTTP `429`, `Retry-After`, audit `status='rate_limited'`.
  - **Daily Token Limit**: UTC day key `YYYY-MM-DD` in `gateway_usage_daily`. Pre-flight check verifies `tokens_used_today + estimated_prompt_tokens <= effective_daily_limit` (and project aggregate cap). Post-completion atomically increments `request_count`, `prompt_tokens`, `completion_tokens`, `total_tokens`.
  - **Streaming Usage Injection**: On `stream: true`, inject `"stream_options": {"include_usage": true}` if absent (stripping/tolerating if upstream ignores it); if upstream terminates without a `usage` chunk, compute conservative fallback estimate (`ceil(chars / 4)`) so quota bypass via streaming is impossible.
  - Note: For multi-worker deployments (`uvicorn --workers > 1`), Option A Pilot runs `--workers 1` (single async event loop matching Mac Mini 2-slot queue) so in-memory queue/RPM/TPM state is exact; document PG-backed queue/limiter requirement if horizontally scaled later.

### `INV-10`: Strict ODC Local-Only Air-Gap Lock (`PB_ODC_LOCAL_ONLY=true`)
When `PB_ODC_LOCAL_ONLY=true`:
1. **Cloud LLM Providers Hard-Blocked**: `gemini`, `openai`, and `minimax` are rejected with HTTP `403` on `PUT /pm/ai-settings` and `POST /pm/ai-settings/test`. At runtime, `sync_ai_settings_from_db()`, `_call_explicit_provider()`, and `_select_auto_llm_candidate()` ignore/refuse cloud providers even if `GEMINI_API_KEY`, `OPENAI_API_KEY`, or `MINIMAX_API_KEY` are present in DB or `os.environ`. Only `gateway`, `local_ai`, `ollama`, and `local_rag` are permitted.
2. **Cloud Embedding Providers Hard-Blocked**: `gemini`, `openai`, `minimax`, and `aws` are rejected; only `synthetic`, `ollama`, `local_gpu`, `sentence_transformers`, `vllm`, `lmstudio`, and `llamacpp` are permitted.
3. **Internal Upstream URL Allowlist (`validate_internal_upstream_url`)**: Modeled strictly on `code-ges-gen/services/gateway-broker/src/security/validators.ts:273-364`:
   - Scheme MUST be `http` or `https`; no embedded credentials (`user:pass@`), no URL fragment (`#`), no control chars/whitespace.
   - Reject trailing-dot hostnames, decimal (`2130706433`), hex (`0x7f000001`), and octal (`0177.0.0.1`) IPv4 obfuscations.
   - **Permitted literal IPs**: IPv4 `127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`; IPv6 `::1`, `fc00::/7`; IPv4-mapped IPv6 (`::ffff:a.b.c.d`) ONLY if unwrapped IPv4 is in the permitted list.
   - **Always Forbidden**: `169.254.0.0/16` (incl. `169.254.169.254`), `0.0.0.0/8`, `fe80::/10`, `fd00:ec2::254`, multicast, reserved, and ALL public IPs.
   - **Permitted hostnames**: `host.docker.internal`, single-label internal DNS names (`^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$`, excluding numeric/hex), and multi-label `*.local`, `*.internal`, `*.lan`.
   - **DNS Rebinding Defense**: For non-literal hostnames, resolve ALL A/AAAA records via `socket.getaddrinfo()` at **both** upstream registration/update time **and** immediately before outbound connection; reject if ANY resolved IP fails the permitted-IP check.
   - **`PB_ODC_LOCAL_ONLY=true` Override Guard**: Even if `PB_ALLOWED_UPSTREAM_HOSTS` or `PB_ALLOW_EXTERNAL_UPSTREAM=true` is set, public IPs and public domains are **hard-blocked** when `PB_ODC_LOCAL_ONLY=true`!
   - **HTTP Redirects Disabled**: `follow_redirects=False` on all upstream `httpx` clients (prevents 302 pivot to internet/IMDS).
4. **External Connectors & Webhooks Blocked**:
   - `POST /sources/{source}/ingest` for `github`, `notion`, `google_drive`, `google_sheets`, `google_slides`, `onedrive`, `web_crawler` → HTTP `403 {"detail": "External connector disabled by PB_ODC_LOCAL_ONLY policy."}` + audit event `external_connector_blocked`.
   - `POST /sources/webhook/github`, `POST /sources/webhook/notion` → HTTP `403`.
   - `POST /v3/webhooks/tracker/{provider}` & outbound tracker push (`qa_uat.py` / `plugins_v3.py`) → allowed only if tracker base URL passes `validate_internal_upstream_url()` (e.g., on-prem OpenProject/GitLab on LAN); public SaaS trackers blocked with HTTP `403`.
5. **Auth Hard-Lock**:
   - `PB_ALLOW_REGISTRATION` forced `false` (`GET /auth/config` reports `false`, `POST /auth/register` returns HTTP `403`, `PUT /auth/settings` with `allow_registration=true` returns HTTP `403`).
   - `PB_REQUIRE_REST_AUTH` forced `true` (`PUT /auth/settings` with `require_rest_auth=false` returns HTTP `403`).

### `INV-11`: DLP Secret Masking, Hard-Block & Header Anti-Spoofing
Exact port of `code-ges-gen/deploy/gateway/litellm/masked_langfuse.py` into `src/projectbrain/gateway/dlp.py`:

- **Limits**: `MAX_DEPTH = 16`, `MAX_STRING_BYTES = 128 * 1024`, `TRUNCATED_SUFFIX = "...[TRUNCATED]"`, `SHANNON_THRESHOLD = 3.8`, `MIN_HIGH_ENTROPY_LEN = 20`.
- **Placeholder Exclusions** (exact match to `is_placeholder()`): empty, contains `changeme` / `example` / `placeholder` / `dummy` / `xxxx` / `process.env`, starts with `test_` / `your_`, wrapped `<...>`, contains `${`, or `len(set(lower)) <= 3`; DB URI passwords matching `^(\$\{[A-Za-z0-9_.:-]+\}|<[A-Za-z0-9_.-]+>)$`; high-entropy values starting with `http://`, `https://`, `file://`, `/`, or already containing `[REDACTED:`.
- **Detection Rules Table**:

| Rule ID | Pattern Summary | Replacement Token | Hard-Block (`PB_GATEWAY_BLOCK_SECRETS=true`)? |
| :--- | :--- | :--- | :--- |
| `pem-private-key` | `PEM_BLOCK_RE` & `PEM_TRUNCATED_RE` (`RSA\|EC\|OPENSSH\|DSA\|PGP\|ENCRYPTED` or bare `PRIVATE KEY`) | `[REDACTED:pem-private-key]` | **YES (`400`)** |
| `aws-access-key` | `\b(?:AKIA\|ASIA)[0-9A-Z]{16}\b` | `[REDACTED:aws-access-key]` | **YES (`400`)** |
| `github-token` | `\b(?:gh[pous]_[A-Za-z0-9]{30,}\|github_pat_[A-Za-z0-9_]{22,})\b` | `[REDACTED:github-token]` | **YES (`400`)** |
| `gitlab-token` | `\bglpat-[A-Za-z0-9_-]{20,}\b` | `[REDACTED:gitlab-token]` | **YES (`400`)** |
| `slack-token` | `\bxox[baprs]-[A-Za-z0-9-]{10,}\b` | `[REDACTED:slack-token]` | **YES (`400`)** |
| `stripe-live-key` | `\bsk_live_[A-Za-z0-9]{16,}\b` | `[REDACTED:stripe-live-key]` | **YES (`400`)** |
| `provider-sk-key` | `\bsk-(?:proj-\|svcacct-\|ant-api\d+-)?[A-Za-z0-9_-]{20,}\b` | `[REDACTED:provider-sk-key]` | **YES (`400`)** |
| `codevista-token` | `\b(?:cvrt\|cvac\|cvdc)_[A-Za-z0-9_-]{12,}\b` | `[REDACTED:codevista-token]` | **YES (`400`)** |
| `projectbrain-token` | `\b(?:pb_tok\|pb_pat\|pb_sess\|pb_gw\|pbrt\|pbac\|pbdc)_[A-Za-z0-9_-]{12,}\b` | `[REDACTED:projectbrain-token]` | **YES (`400`)** |
| `google-api-key` | `\bAIza[0-9A-Za-z_-]{35,}\b` | `[REDACTED:google-api-key]` | **YES (`400`)** |
| `db-password` | `DB_PASSWORD_RE` (`postgres\|postgresql\|mysql\|mongodb(+srv)?\|redis\|rediss` URI password) | `$scheme://$user:[REDACTED:db-password]@` | Configurable (mask always; block if project policy enables) |
| `jwt-token` | `\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b` | `[REDACTED:jwt-token]` | Mask always (opt-in block per project) |
| `bearer-token` | `\b(Bearer[ \t]+)([A-Za-z0-9._~+/=-]{20,})\b` | `Bearer [REDACTED:bearer-token]` | Mask always |
| `high-entropy-secret` | Quoted/unquoted assignments (`HIGH_ENTROPY_QUOTED_RE`, `HIGH_ENTROPY_UNQUOTED_RE`) & dict keys (`SECRET_DICT_KEY_RE`) with len ≥ 20 & Shannon entropy ≥ 3.8 | `[REDACTED:high-entropy-secret]` | Mask always (avoids false positives on code hashes) |
| `custom:<name>` | Per-project `project_policies.custom_dlp_patterns_json` (max 20 patterns, max 256 chars each; validated for nested-quantifier ReDoS rejection via `re.compile` safety check + matched on truncated 128KB chunks) | `[REDACTED:custom:<name>]` | Per-pattern `block: bool` flag |

- **Pre-Call Hook**: Scans `messages` (including `content` arrays, `tool_calls`, `function_call`, `reasoning_content`), `input`, and `prompt` (deep-cloned; never mutates live request objects). If `PB_GATEWAY_BLOCK_SECRETS=true` (default **`true`** in Option A ODC) and any blocking rule matches:
  - Abort BEFORE dispatching to Mac Mini upstream.
  - Record `gateway_audit_logs` row with `status='blocked'`, `dlp_findings_count`, `dlp_rules_json`, masked error message, and zero raw secret text.
  - Return HTTP `400` OpenAI-compatible JSON:
    `{"error": {"message": "Request blocked by ODC gateway DLP secret policy (detected: pem-private-key).", "type": "invalid_request_error", "code": "secret_blocked", "rules": ["pem-private-key"]}}`.
- **Mandatory Log Masking**: Even if `PB_GATEWAY_BLOCK_SECRETS=false`, ALL strings stored in `masked_preview` mode or `error_message` MUST pass `mask_object()` / `mask_text()` before persistence. Zero raw secrets ever reach disk or logs.
- **DLP Streaming Output Scan**: On `masked_preview` capture of streamed responses, accumulate bounded preview buffer (up to `PB_GATEWAY_AUDIT_PREVIEW_CHARS`) and run `mask_text()` before writing `output_json`.
- **Header & Body Anti-Spoofing**:
  - Gateway identity (`actor_username`, `role_preset`, `project_id`, `key_id`) is derived **solely** from the verified Bearer token row in DB.
  - Explicitly ignore and strip before forwarding upstream: `X-User-Id`, `X-User-Email`, `X-Team-Id`, `X-Auth-User`, `X-LiteLLM-User-Id`, `X-LiteLLM-Team-Id`, `X-Forwarded-User`, `X-PB-User`, `X-PB-Role`, and client-supplied `Authorization` (replaced with upstream's encrypted key or omitted).
  - If client supplies `X-PB-Project-Id` on a key already bound to `key.project_id`, mismatch returns HTTP `403` (`project_mismatch`) rather than silently switching projects! If key is unbound (`project_id IS NULL`), validate `X-PB-Project-Id` against `account.allowed_projects` (else `403`).
  - Correlation headers `X-CodeVista-Session` and `X-CodeVista-Client` are accepted strictly after matching `^[A-Za-z0-9._-]{1,128}$` (invalid values dropped to `NULL`).
  - OpenAI request body `"user"` field is ignored for identity/attribution/quota (may be stripped or overwritten with server-verified `key_alias` before upstream dispatch).

### `INV-12`: Privacy-First `gateway_audit_logs`, Retention, Isolation & Onboarding Kit Hygiene
- **Default Privacy Mode**: `PB_GATEWAY_AUDIT_MODE=metadata_only` (default). `input_json` and `output_json` columns MUST be `NULL`.
- **Opt-In Preview Mode**: Only `admin` may set `PB_GATEWAY_AUDIT_MODE=masked_preview`. Truncates serialized masked payload to `PB_GATEWAY_AUDIT_PREVIEW_CHARS` (default `2000`, hard max `16384`) AFTER `mask_object()`.
- **Retention**: `PB_AUDIT_RETENTION_DAYS` (default `30`, min `1`, max `3650`). Background lifespan task runs every 6h (and Admin `POST /admin/gateway/audit-logs/purge` endpoint on demand) deleting rows with `created_at < now - retention_days * 86400`.
- **Scoped Visibility**:
  - `admin` / `auditor` (with `audit:read_global`): all projects.
  - `pm`: strictly rows where `project_id IN pm.allowed_projects`.
  - `auditor` with explicit `allowed_projects != '*'`: strictly rows in assigned projects.
  - All other roles: HTTP `403`.
- **Cross-Project Isolation**: Zero shared prompt/KV/embedding cache across projects inside Project-Brain; 3-tier DB (`pb_ges_proj_*`) + M9 Document ACL remain strictly enforced on all KB/RAG/MCP calls.
- **Onboarding Kit Hygiene (`codevista.json` + MCP)**:
  - `GET /pm/projects/{project_id}/onboarding-kit` requires authentication + `is_project_allowed(project_id, actor.allowed_projects)`.
  - Default mode (`include_token=false`) embeds `"Authorization": "Bearer ${PB_MCP_TOKEN}"` (no secrets). Tokenized mode (`include_token=true`, `Cache-Control: no-store`, logged to `auth_audit_logs`) is permitted only for self-service non-`auditor`/non-`client` users (or PM provisioning a newly created user once) and issues a scoped, expiring `pb_pat_*` token capped by `project_policies.max_key_ttl_days`.
  - **Explicit `lockProviders` vs MCP Compatibility Note**: Because `code-ges-gen/packages/core/src/gateway.ts:314-324` (`lockdownStatements()`) denies `integration.connect` and `integration.use` for all integrations other than `codevista-gateway#*` when `lockProviders: true`, the Onboarding Kit MUST emit both:
    1. `codevista.json` managed gateway block (`gateway.url`, `gateway.requireAuth: true`, `gateway.lockProviders: true`, `gateway.allowDeviceFlow`, `gateway.modelRefreshSeconds: 60`) with `network.allowedHosts` including the Project-Brain host:port.
    2. Separate `.mcp.json` (and annotated `mcp.servers["project-brain"]` snippet matching `packages/schema/src/config/mcp.ts`) documenting that in-process CodeVista remote MCP under `lockProviders: true` requires either local `projectbrain-mcp-proxy` or an explicit enterprise policy allow rule for `project-brain` inside `code-ges-gen` — OR connecting MCP via the developer's IDE MCP config.

---

## 3. Exact API Contracts & Environment Configuration

### 3.1 Group A: CodeVista Native OAuth 2.0 & RFC 8628 Device Broker

All routes bypass `rest_auth_middleware` and enforce their own PKCE / CSRF / Bearer / rate-limit rules.

| Method & Path | Request Parameters / Body (JSON or `application/x-www-form-urlencoded`) | Success Response | Error Codes |
| :--- | :--- | :--- | :--- |
| `GET /oauth/authorize` | Query: `client_id=codevista`, `response_type=code`, `redirect_uri`, `code_challenge`, `code_challenge_method=S256`, `state`, optional `device_id`, `client_type` | `200 text/html` (nonce CSP login form, sets `pb_oauth_nonce` cookie, `Cache-Control: no-store`) | `400 text/html` (invalid params) |
| `POST /oauth/login` | Form/JSON: authorize params + `csrf_token` + (`identifier` \| `email` \| `username`) + `password` | `302 Found` `Location: <redirect_uri>?code=pbac_...&state=...` (`no-referrer`, `no-store`) | `400` bad params, `401` bad creds/disabled (re-renders form w/ new CSRF), `403` bad CSRF, `429` rate limit / lockout |
| `POST /oauth/device/code` | `{ "client_id": "codevista", "device_id"?: string, "client_type"?: string }` | `200 application/json`: `{ "device_code": "pbdc_...", "user_code": "ABCD-EFGH", "verification_uri": "<PUBLIC_BASE>/device", "verification_uri_complete": "<PUBLIC_BASE>/device?user_code=ABCD-EFGH", "expires_in": 600, "interval": 5 }` | `400 invalid_client`, `403` if device flow disabled, `429` rate limit |
| `GET /device` | Optional query: `user_code` | `200 text/html` (nonce CSP approval form, sets `pb_device_nonce` cookie) | `403` if device flow disabled |
| `POST /device/approve` | Form/JSON: `csrf_token`, `user_code`, (`identifier` \| `email` \| `username`), `password`, `action` (`"approve"` \| `"deny"`) | `200 text/html` result page | `400` invalid/expired code, `401` bad creds/disabled, `403` bad CSRF, `429` rate limit / lockout |
| `POST /oauth/token` | **Grant 1**: `grant_type=authorization_code`, `client_id=codevista`, `code`, `redirect_uri`, `code_verifier`<br>**Grant 2**: `grant_type=urn:ietf:params:oauth:grant-type:device_code`, `client_id=codevista`, `device_code`<br>**Grant 3**: `grant_type=refresh_token`, `client_id=codevista`, `refresh_token` | `200 application/json` (**exact `TokenBundleSchema`**):<br>`{ "access_token": "pb_gw_...", "token_type": "Bearer", "expires_in": 28800, "refresh_token": "pbrt_...", "gateway_url": "http://192.168.80.70:8090/v1", "user": { "id": "<username>", "email": "<email or username@odc.local>", "name": "<display_name or username>", "team": "<primary_project or null>", "project": { "id": "...", "code": "...", "name": "..." } \| null, "role": "<role_preset>" }, "models": ["ges-coder-fast", "ges-coder-pro"] }` | `400`: `invalid_client`, `invalid_request`, `invalid_grant`, `authorization_pending`, `slow_down`, `access_denied`, `expired_token`, `unsupported_grant_type`; `403` if `llm_enabled=0` |
| `GET /oauth/userinfo` | Header: `Authorization: Bearer <pb_gw_...>` *(header ONLY)* | `200 application/json` (**exact `UserInfoSchema`**):<br>`{ "user": { "id": "...", "email": "...", "name": "...", "team": "...", "project": { "id": "...", "code": "...", "name": "..." } \| null, "role": "<role_preset>" }, "gateway_url": "http://192.168.80.70:8090/v1", "models": [...], "expires_at": "2026-12-20T16:40:40Z", "max_budget_usd": null, "spend_usd": 0.0, "rpm_limit": 30, "tpm_limit": 120000, "daily_token_limit": 2000000, "tokens_used_today": 14500, "quota_reset_at": "2026-12-21T00:00:00Z" }` | `401 {"error": "invalid_token"}` |
| `POST /oauth/revoke` | `{ "token": "...", "token_type_hint"?: "refresh_token" \| "access_token" }` (or Bearer header) | `200 {"revoked": true}` (idempotent for unknown/already-revoked tokens) | `400 {"error": "invalid_request"}` if missing token |

> [!NOTE]
> `gateway_url` in `/oauth/token` and `/oauth/userinfo` points to `PB_PUBLIC_GATEWAY_URL` (e.g. `http://192.168.80.70:8090/v1`). Verify `packages/core/src/gateway.ts:496` accepts this URL directly and stores it in `credential.metadata.gatewayUrl`.

### 3.2 Group B: Local LLM API Gateway (`/v1/*` — Pure-ASGI Middleware)

| Method & Path | Auth | Request / Behavior | Response |
| :--- | :--- | :--- | :--- |
| `GET /v1/models` | `Authorization: Bearer` header ONLY (`pb_gw_*` or LLM-enabled `pb_pat_*`) | Filters enabled `gateway_models` by `project_policies.allowed_models ∩ user_llm_policies.allowed_models`. | `200 {"object": "list", "data": [{"id": "<alias>", "object": "model", "created": <epoch>, "owned_by": "projectbrain-odc", "name": "<display_name>", "family": "<family>", "context_length": <int>, "max_input_tokens": <int>, "tools": <bool>, "vision": <bool>}]}` — exact match for `OpenAIModelsSchema` (`gateway.ts:400-412`). |
| `POST /v1/chat/completions` | Same | Validates model alias, runs DLP pre-call scan/hard-block (`INV-11`), checks RPM/TPM/daily quota & acquires fair concurrency queue slot (`INV-09`), strips spoofed headers, forwards to Mac Mini LM Studio (`follow_redirects=False`). Supports `stream: false` and `stream: true` (SSE pass-through, `tools`, `tool_choice`, `reasoning_content`, `X-Accel-Buffering: no`, `Cache-Control: no-cache`, disconnect cancellation). Rewrites `model` back to `alias_id`. | `200 application/json` or `200 text/event-stream` terminating with `data: [DONE]\n\n`. Errors use OpenAI envelope: `400` (`secret_blocked`/invalid), `401` (`invalid_token`), `403` (`llm_forbidden`/`project_mismatch`), `404` (`model_not_found`), `429` (`rate_limited`/`quota_exceeded`/`queue_full`), `502` (`upstream_error`), `504` (`queue_timeout`/`upstream_timeout`). |
| `POST /v1/embeddings` | Same | Validates embedding alias (`capability='embedding'`), runs DLP scan, checks quota + queue, forwards to upstream `/v1/embeddings`. Audit logs record vector count only (never raw float vectors). | `200` OpenAI embeddings JSON with `model` rewritten to `alias_id`. |
| `POST /v1/responses` *(Phase 2)* | Same | Optional OpenAI Responses API proxy. | `501` in Phase 1 if not enabled. |

### 3.3 Group C: Hierarchical IAM & PM Delegation (`/pm/team/*`)

All endpoints require authentication (`require_authenticated_user`) AND `capability="iam:manage_team"` (held by `pm` and `admin`). Non-admin `pm` calls enforce `INV-01`, `INV-02`, and `INV-04`.

| Method & Path | Purpose & Key Guards |
| :--- | :--- |
| `GET /pm/team/presets` | Returns assignable presets (5 Tier-3 presets for `pm`; all 8 presets for `admin`), including effective project ceiling for the requested `project_id`. |
| `GET /pm/team/users?project_id=...` | Lists managed users within caller's `allowed_projects` (masks tokens; never exposes `password_hash`). |
| `POST /pm/team/users` | Creates user from `role_preset`, sets `managed_by = actor.username`, validates `allowed_projects ⊆ actor.allowed_projects`, sets `account_persona_profiles`, `user_llm_policies` (≤ project ceiling), optionally mints an expiring scoped `pb_pat_*` (returned once). |
| `PATCH /pm/team/users/{username}` | Updates `display_name`, `email`, `role_preset` (ceiling enforced), `allowed_projects` (subset enforced), `user_llm_policies` (ceiling enforced). Self-mutation forbidden for `pm`. |
| `PATCH /pm/team/users/{username}/status` | Toggle `'active'` ↔ `'suspended'` (cannot reactivate `'disabled'` unless `admin`). Revokes sessions on suspend. |
| `POST /pm/team/users/{username}/offboard` | **1-Click Offboarding Kill Switch** (`INV-05`). Optional body `{ "reason": "..." }`. Returns revocation summary counts. |
| `POST /pm/team/users/{username}/reset-password` | Resets password (`>= 8` chars) and revokes active `auth_sessions` + `oauth_refresh_tokens`. |
| `GET /pm/team/users/{username}/keys` | Lists active/revoked `gateway_keys` and `auth_api_keys` (prefixes + metadata only, never hashes/plaintext). |
| `POST /pm/team/users/{username}/keys` | Provisions scoped expiring `pb_pat_*` or `pb_gw_*` (capped at `project_policies.max_key_ttl_days`). Returns plaintext **once**. |
| `DELETE /pm/team/users/{username}/keys/{key_id}` | Revokes single `gateway_keys` or `auth_api_keys` row immediately. |
| `GET /pm/team/usage?project_id=...&days=7` | Daily token usage, request counts, blocked DLP counts, top models for managed project(s). |
| `GET /pm/team/audit-logs?project_id=...&limit=100` | Scoped `gateway_audit_logs` + team-scoped `auth_audit_logs` strictly for `project_id ∈ actor.allowed_projects`. |

### 3.4 Group D: Admin Gateway, Upstream Registry & Project Policies (`/admin/gateway/*`)

Strictly `admin`-only (`role == "admin"` + `capability="gateway:admin"`).

| Method & Path | Purpose & Key Guards |
| :--- | :--- |
| `GET /admin/gateway/upstreams` | List upstreams (API keys masked, never raw `api_key_enc`). |
| `POST /admin/gateway/upstreams` | Register upstream (e.g., Mac Mini M5 Pro LM Studio). Validates `base_url` via `validate_internal_upstream_url()` (`INV-10`); encrypts `api_key` via `encrypt_secret()`. |
| `PATCH /admin/gateway/upstreams/{upstream_id}` | Update `base_url` (re-validated), `max_concurrent_requests`, `max_queue_size`, timeouts, `is_enabled`, rotate key. |
| `DELETE /admin/gateway/upstreams/{upstream_id}` | Delete upstream (fails `409` if referenced by active models unless `?force=true`). |
| `POST /admin/gateway/upstreams/{upstream_id}/test` | Health probe (`GET {base_url}/models`, `follow_redirects=False`, 5s timeout, DNS rebinding re-check); updates `health_status`, `last_probe_at`. |
| `POST /admin/gateway/upstreams/{upstream_id}/sync-models` | Fetches LM Studio `/v1/models` and returns discovered raw model IDs + suggested aliases (does NOT auto-expose raw IDs without explicit alias creation!). |
| `GET / POST / PATCH / DELETE /admin/gateway/models` | Manage `gateway_models` alias mappings (`alias_id` → `upstream_id` + `upstream_model_name`, `model_type` chat/embedding, `context_length`, `supports_tools`, `supports_vision`, `is_enabled`). |
| `GET / PUT /admin/gateway/project-policies/{project_id}` | Configure `project_policies` ceilings (`max_rpm_limit`, `max_tpm_limit`, `max_daily_token_limit`, `project_daily_token_limit`, `max_concurrent_requests`, `allowed_models_json`, `max_key_ttl_days`, `block_secrets`, `custom_dlp_patterns_json`). |
| `GET /admin/gateway/queue-status` | Live snapshot per upstream: `active_slots`, `max_concurrent_requests`, `queued_waiters`, `max_queue_size`, `users_waiting`. |
| `GET /admin/gateway/audit-logs` | Filterable global `gateway_audit_logs` (`project_id`, `username`, `model_alias`, `status`, `has_dlp`, `from_ts`, `to_ts`, `limit <= 500`). |
| `POST /admin/gateway/audit-logs/purge` | Manual retention purge older than `retention_days` (default `PB_AUDIT_RETENTION_DAYS`). |
| `GET / PUT /admin/gateway/settings` | Runtime Gateway/ODC settings (`audit_mode`, `audit_preview_chars`, `audit_retention_days`, `block_secrets`, `allow_device_flow`). Cannot disable `PB_ODC_LOCAL_ONLY` if locked via env (`403`). |
| `POST /auth/accounts/{username}/offboard` | Admin-level alias to 1-Click Offboarding Kill Switch (`INV-05`) capable of offboarding any role (except last active `admin`). |

### 3.5 Group E: Auditor Read-Only & Client Onboarding / Handover Hub

| Method & Path | Required Auth / Capability | Response / Behavior |
| :--- | :--- | :--- |
| `GET /audit/gateway-logs` | `audit:read` / `audit:read_global` / `audit:read_project` | Read-only `gateway_audit_logs` (scoped by `allowed_projects`). |
| `GET /audit/dlp-alerts` | Same | Filtered `gateway_audit_logs` where `dlp_findings_count > 0` OR `status = 'blocked'`. |
| `GET /audit/access-matrix` | Same | Effective matrix of users × `role_preset` × `allowed_projects` × `llm_enabled` × `allowed_models` × `status` (no password hashes or tokens). |
| `GET /audit/usage` | Same | Aggregated `gateway_usage_daily` breakdown by project, user, role, model. |
| `GET /pm/projects/{project_id}/onboarding-kit` | Authenticated + `is_project_allowed(project_id)` + NOT `client`/`auditor` (query: `client_type=cli\|vscode\|desktop`, `include_token=false\|true`, `ttl_days<=max_key_ttl_days`) | Returns JSON bundle: `{ "codevista_json": {...}, "mcp_json": {...}, "env_instructions": [...], "cli_commands": ["codevista login", "codevista login --device", "codevista auth status --verify"], "lockdown_mcp_note": "..." }`. `include_token=true` forbidden for `trainee` (`403` — trainees receive template placeholder or PM-provisioned key). Always `Cache-Control: no-store`. |
| `GET /pm/projects/{project_id}/handover-pack` *(Phase 3)* | `onboarding:read` + `is_project_allowed(project_id)` (query: `role=developer\|ba\|pm\|qc\|trainee`) | Generates Markdown/JSON onboarding & handover pack synthesized from CodeGraph summary, **approved** docs (M9 ACL filtered), approved Learned Rules, and `kb/blind-spots` checklist. |

### 3.6 Environment Variables Specification

| Env Variable | Default | Option A Prod (`:8090`) | Reloadable via DB (`auth_settings`)? | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `OM_METADATA_BACKEND` | `sqlite` | `postgres` | No | Master DB backend (`postgres` or `sqlite`) |
| `OM_PG_HOST` / `OM_PG_PORT` / `OM_PG_DB` | `localhost` / `5432` / `projectbrain` | `127.0.0.1` / `5432` / `projectbrain_ges` | No | Master DB PostgreSQL connection |
| `PB_PROJECT_DB_PREFIX` | `pb_proj_` | `pb_ges_proj_` | No | Prevents tenant DB collision on shared PG cluster |
| `PB_PUBLIC_BASE_URL` | `http://localhost:8080` | `http://192.168.80.70:8090` | No | Base URL for OAuth `verification_uri` and cookies |
| `PB_PUBLIC_GATEWAY_URL` | `{PB_PUBLIC_BASE_URL}/v1` | `http://192.168.80.70:8090/v1` | No | Returned as `gateway_url` in `/oauth/token` & `/oauth/userinfo` |
| `PB_ODC_LOCAL_ONLY` | `false` | **`true`** | Env-locked when `true` | Master Air-Gap Lock (`INV-10`) |
| `PB_ALLOWED_UPSTREAM_HOSTS` | `""` | `""` | No | Extra internal hosts (public domains rejected when `PB_ODC_LOCAL_ONLY=true`) |
| `PB_ALLOW_REGISTRATION` | `true` | **`false`** (locked) | Locked `false` in ODC mode | Disables self-signup |
| `PB_REQUIRE_REST_AUTH` | `false` | **`true`** (locked) | Locked `true` in ODC mode | Mandatory auth on all protected REST & MCP |
| `PB_GATEWAY_BLOCK_SECRETS` | `true` | **`true`** | Yes (`gw.block_secrets`) | Pre-call DLP hard-block (`HTTP 400`) |
| `PB_GATEWAY_AUDIT_MODE` | `metadata_only` | `metadata_only` | Yes (`gw.audit_mode`) | `metadata_only` or `masked_preview` |
| `PB_GATEWAY_AUDIT_PREVIEW_CHARS` | `2000` | `2000` | Yes (`gw.audit_preview_chars`) | Truncation cap for `masked_preview` |
| `PB_AUDIT_RETENTION_DAYS` | `30` | `30` | Yes (`gw.audit_retention_days`) | Retention purge window for `gateway_audit_logs` |
| `PB_OAUTH_ACCESS_TOKEN_TTL_SECONDS` | `28800` | `28800` (8h) | Yes (`gw.access_token_ttl_seconds`) | TTL of `pb_gw_*` access keys |
| `PB_OAUTH_REFRESH_TOKEN_TTL_SECONDS` | `2592000` | `2592000` (30d) | Yes (`gw.refresh_token_ttl_seconds`) | TTL of `pbrt_*` refresh tokens |
| `PB_OAUTH_AUTH_CODE_TTL_SECONDS` | `60` | `60` | No | Single-use auth code TTL |
| `PB_OAUTH_DEVICE_CODE_TTL_SECONDS` | `600` | `600` | No | RFC 8628 device code TTL |
| `PB_OAUTH_DEVICE_POLL_INTERVAL_SECONDS` | `5` | `5` | No | Minimum device poll interval |
| `PB_OAUTH_ALLOW_DEVICE_FLOW` | `true` | `true` | Yes (`gw.allow_device_flow`) | Enable/disable RFC 8628 flow |
| `PB_OAUTH_FALLBACK_EMAIL_DOMAIN` | `odc.local` | `odc.local` | No | Synthesizes required `user.email` when NULL |
| `PB_OAUTH_RATE_LIMIT_IP_MAX` | `20` | `20` | No | OAuth login/device attempts per IP per 15m |
| `PB_OAUTH_RATE_LIMIT_USER_MAX` | `10` | `10` | No | OAuth login/device attempts per identifier per 15m |
| `PB_SECRET_KEY` | ephemeral (warn) | **32B random CSPRNG** | No | Encrypts `gateway_upstreams.api_key_enc` (`pbenc:v1:`) |
| `PB_TRUSTED_PROXIES` | `""` | `127.0.0.1` (if behind Nginx) | No | Right-to-left XFF parsing (`auth.py:394`) |

---

## 4. Exact Database Schema Additions (SQLite 3 + PostgreSQL 16 Dual-Compatible DDL)

### 4.1 Multi-DB Registration Requirement

Append ALL **11** new Master DB tables to `_MASTER_ONLY_TABLES` in `src/projectbrain/core/db.py`:

```python
"project_policies",
"user_llm_policies",
"oauth_csrf_tokens",
"oauth_codes",
"oauth_device_codes",
"oauth_refresh_tokens",
"gateway_keys",
"gateway_upstreams",
"gateway_models",
"gateway_usage_daily",
"gateway_audit_logs",
```

(Global config flags use existing `auth_settings` table with `gw.*` / `odc.*` prefixes.)

### 4.2 DDL — Migration `016_ges_odc_gateway_ecosystem.sql`

> **Dual-Compat Rules Enforced**: `TEXT`, `INTEGER`, `BIGINT`, `DOUBLE PRECISION`, `NOT NULL`, `DEFAULT`, `UNIQUE`, `PRIMARY KEY`, `CREATE INDEX IF NOT EXISTS`. Zero `AUTOINCREMENT`, zero `JSONB`, zero `TEXT[]`, zero `BOOLEAN`, zero `TIMESTAMPTZ`, zero `FOREIGN KEY` (referential integrity enforced in Python transactions due to SQLite `PRAGMA foreign_keys=OFF`). In `ensure_gateway_schema()`, `mcp_accounts` column additions branch on `db.is_postgres` (`ADD COLUMN IF NOT EXISTS` vs `PRAGMA table_info(mcp_accounts)`), matching `auth.py:530-538`.

```sql
-- ============================================================================
-- Migration 016: GES ODC Local AI Gateway & Hierarchical IAM Ecosystem
-- Master DB ONLY (SQLite 3 & PostgreSQL 16 dual-compatible)
-- ============================================================================

-- 1. Extensions to existing `mcp_accounts` (applied idempotently in Python):
--   managed_by          TEXT
--   role_preset         TEXT
--   primary_project_id  TEXT
--   disabled_at         BIGINT
--   disabled_by         TEXT
--   disabled_reason     TEXT

-- 2. Project-Level AI, Quota, Key TTL & DLP Ceilings (Admin-managed)
CREATE TABLE IF NOT EXISTS project_policies (
    project_id TEXT PRIMARY KEY,
    display_name TEXT,
    allow_all_models INTEGER NOT NULL DEFAULT 0,
    allowed_models_json TEXT NOT NULL DEFAULT '[]',
    max_rpm_limit INTEGER,
    max_tpm_limit INTEGER,
    max_daily_token_limit BIGINT,
    project_daily_token_limit BIGINT,
    max_concurrent_requests INTEGER NOT NULL DEFAULT 2,
    max_key_ttl_days INTEGER NOT NULL DEFAULT 30,
    block_secrets INTEGER NOT NULL DEFAULT 1,
    block_db_passwords INTEGER NOT NULL DEFAULT 0,
    block_jwt_tokens INTEGER NOT NULL DEFAULT 0,
    custom_dlp_patterns_json TEXT NOT NULL DEFAULT '[]',
    updated_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

-- 3. Per-User LLM Policies (strictly <= project_policies ceiling for PM-managed users)
CREATE TABLE IF NOT EXISTS user_llm_policies (
    username TEXT PRIMARY KEY,
    llm_enabled INTEGER NOT NULL DEFAULT 1,
    allowed_models_json TEXT,
    rpm_limit INTEGER,
    tpm_limit INTEGER,
    daily_token_limit BIGINT,
    max_concurrent_requests INTEGER,
    notes TEXT,
    updated_by TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

-- 4. OAuth CSRF Double-Submit Nonce Challenges (hashed only)
CREATE TABLE IF NOT EXISTS oauth_csrf_tokens (
    token_hash TEXT PRIMARY KEY,
    nonce_hash TEXT NOT NULL,
    flow TEXT NOT NULL,
    context_hash TEXT,
    expires_at BIGINT NOT NULL,
    used_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_csrf_expires ON oauth_csrf_tokens(expires_at);

-- 5. OAuth 2.0 Authorization Codes (PKCE S256, single-use, hashed only)
CREATE TABLE IF NOT EXISTS oauth_codes (
    code_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT NOT NULL,
    device_id TEXT,
    client_type TEXT,
    project_id TEXT,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_codes_username ON oauth_codes(username);
CREATE INDEX IF NOT EXISTS idx_oauth_codes_expires ON oauth_codes(expires_at);

-- 6. RFC 8628 Device Authorization Codes
CREATE TABLE IF NOT EXISTS oauth_device_codes (
    id TEXT PRIMARY KEY,
    device_code_hash TEXT UNIQUE NOT NULL,
    user_code TEXT UNIQUE NOT NULL,
    client_id TEXT NOT NULL,
    username TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    device_id TEXT,
    client_type TEXT,
    interval_seconds INTEGER NOT NULL DEFAULT 5,
    slow_down_count INTEGER NOT NULL DEFAULT 0,
    last_polled_at BIGINT,
    decided_at BIGINT,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_device_user_code ON oauth_device_codes(user_code);
CREATE INDEX IF NOT EXISTS idx_oauth_device_username ON oauth_device_codes(username);
CREATE INDEX IF NOT EXISTS idx_oauth_device_expires ON oauth_device_codes(expires_at);

-- 7. OAuth Refresh Token Families (Rotation + Reuse Detection)
CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
    token_id TEXT PRIMARY KEY,
    token_hash TEXT UNIQUE NOT NULL,
    family_id TEXT NOT NULL,
    parent_id TEXT,
    username TEXT NOT NULL,
    project_id TEXT,
    device_id TEXT,
    client_type TEXT,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT,
    revoked_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_rt_family ON oauth_refresh_tokens(family_id);
CREATE INDEX IF NOT EXISTS idx_oauth_rt_username ON oauth_refresh_tokens(username);
CREATE INDEX IF NOT EXISTS idx_oauth_rt_expires ON oauth_refresh_tokens(expires_at);

-- 8. Issued Gateway Access Keys (`pb_gw_*`, hashed only)
CREATE TABLE IF NOT EXISTS gateway_keys (
    key_id TEXT PRIMARY KEY,
    key_alias TEXT UNIQUE NOT NULL,
    key_prefix TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    username TEXT NOT NULL,
    project_id TEXT,
    family_id TEXT,
    refresh_token_id TEXT,
    device_id TEXT,
    client_type TEXT,
    issued_by TEXT,
    expires_at BIGINT NOT NULL,
    last_used_at BIGINT,
    revoked_at BIGINT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gateway_keys_username ON gateway_keys(username);
CREATE INDEX IF NOT EXISTS idx_gateway_keys_family ON gateway_keys(family_id);
CREATE INDEX IF NOT EXISTS idx_gateway_keys_project ON gateway_keys(project_id);
CREATE INDEX IF NOT EXISTS idx_gateway_keys_expires ON gateway_keys(expires_at);

-- 9. Local LLM Upstream Registry (e.g., Mac Mini M5 Pro LM Studio Server)
CREATE TABLE IF NOT EXISTS gateway_upstreams (
    upstream_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    provider_type TEXT NOT NULL DEFAULT 'lmstudio',
    base_url TEXT NOT NULL,
    api_key_enc TEXT,
    max_concurrent_requests INTEGER NOT NULL DEFAULT 2,
    max_queue_size INTEGER NOT NULL DEFAULT 20,
    queue_timeout_seconds INTEGER NOT NULL DEFAULT 60,
    request_timeout_seconds INTEGER NOT NULL DEFAULT 180,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 100,
    health_status TEXT NOT NULL DEFAULT 'unknown',
    last_probe_at BIGINT,
    last_probe_error TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

-- 10. Public Model Aliases -> Upstream Models (Zero Raw Upstream Leakage)
CREATE TABLE IF NOT EXISTS gateway_models (
    alias_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    family TEXT,
    upstream_id TEXT NOT NULL,
    upstream_model_name TEXT NOT NULL,
    model_type TEXT NOT NULL DEFAULT 'chat',
    context_length INTEGER,
    max_input_tokens INTEGER,
    supports_tools INTEGER NOT NULL DEFAULT 1,
    supports_vision INTEGER NOT NULL DEFAULT 0,
    min_role_tier TEXT NOT NULL DEFAULT 'trainee',
    is_enabled INTEGER NOT NULL DEFAULT 1,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gateway_models_upstream ON gateway_models(upstream_id);
CREATE INDEX IF NOT EXISTS idx_gateway_models_enabled ON gateway_models(is_enabled);

-- 11. Atomic Daily Token Usage Counters (UTC Day Bucket)
CREATE TABLE IF NOT EXISTS gateway_usage_daily (
    usage_date TEXT NOT NULL,
    username TEXT NOT NULL,
    project_id TEXT NOT NULL,
    model_alias TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    blocked_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    prompt_tokens BIGINT NOT NULL DEFAULT 0,
    completion_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT NOT NULL DEFAULT 0,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY (usage_date, username, project_id, model_alias)
);
CREATE INDEX IF NOT EXISTS idx_gw_usage_proj_date ON gateway_usage_daily(project_id, usage_date);
CREATE INDEX IF NOT EXISTS idx_gw_usage_user_date ON gateway_usage_daily(username, usage_date);

-- 12. Gateway Inference & DLP Audit Logs (`metadata_only` default)
CREATE TABLE IF NOT EXISTS gateway_audit_logs (
    id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    actor_username TEXT,
    role_preset TEXT,
    project_id TEXT,
    key_alias TEXT,
    session_id TEXT,
    client_type TEXT,
    client_ip TEXT,
    endpoint TEXT NOT NULL,
    model_alias TEXT,
    upstream_id TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    queue_wait_ms INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    http_status INTEGER,
    dlp_findings_count INTEGER NOT NULL DEFAULT 0,
    dlp_rules_json TEXT NOT NULL DEFAULT '[]',
    input_json TEXT,
    output_json TEXT,
    error_message TEXT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gw_audit_created ON gateway_audit_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_gw_audit_proj_created ON gateway_audit_logs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_gw_audit_user_created ON gateway_audit_logs(actor_username, created_at);
CREATE INDEX IF NOT EXISTS idx_gw_audit_status_created ON gateway_audit_logs(status, created_at);
```

### 4.3 Atomic SQL Compatibility Notes
- **Upserts**: Use `INSERT INTO ... VALUES (...) ON CONFLICT (...) DO UPDATE SET ... = EXCLUDED....` (works identically on SQLite ≥ 3.24 and PostgreSQL ≥ 9.5).
- **Rowcount**: Always use `_execute_rowcount()` (`auth.py:419-423`) which reads `db._last_rowcount` on PostgreSQL and `res.rowcount` on SQLite.
- **SQLite Concurrency Serialization**: Wrap `oauth_codes` consume, `oauth_device_codes` poll/consume, and `oauth_refresh_tokens` rotation inside a Python `threading.Lock` on SQLite (and `SELECT ... FOR UPDATE` inside a non-autocommit transaction on PostgreSQL) to guarantee zero double-spend under concurrent tests.
- **Indexes for `mcp_accounts`**: Add `CREATE INDEX IF NOT EXISTS idx_mcp_accounts_managed_by ON mcp_accounts(managed_by)` and `idx_mcp_accounts_role_preset ON mcp_accounts(role_preset)` after altering `mcp_accounts`.

---

## 5. Gherkin Acceptance Criteria

```gherkin
Feature: Hierarchical IAM, PM Delegation & Anti-Escalation

  Background:
    Given Project-Brain is running with PB_ODC_LOCAL_ONLY=true and PB_REQUIRE_REST_AUTH=true
    And Super Admin has created project "ges-alpha" with policy:
      | max_rpm_limit | max_tpm_limit | max_daily_token_limit | allowed_models | max_key_ttl_days |
      | 30            | 100000        | 1000000               | ges-coder-fast,ges-coder-pro | 30 |
    And Super Admin has created project "ges-beta"
    And Super Admin has created PM "pm_alpha" with role_preset "pm" and allowed_projects "ges-alpha"

  Scenario: PM successfully provisions a developer within project ceiling
    When "pm_alpha" sends POST /pm/team/users with role_preset "developer", allowed_projects "ges-alpha", rpm_limit 20, allowed_models ["ges-coder-fast"]
    Then response status is 201
    And created user has managed_by="pm_alpha", base_role="collaborator", role_preset="developer"
    And user's capabilities do not contain "doc:approve", "iam:admin", or "iam:manage_team"
    And user's capabilities contain "doc:write", "code:sync", "onboarding:read", "copilot:ask"

  Scenario: PM cannot escalate role to admin, pm, auditor, or client
    When "pm_alpha" sends POST /pm/team/users with role_preset "<forbidden_role>"
    Then response status is 403
    And an auth_audit_logs row is recorded with status="denied"
    Examples:
      | forbidden_role |
      | admin          |
      | pm             |
      | auditor        |
      | client         |

  Scenario: PM cannot assign projects outside allowed_projects or wildcard
    When "pm_alpha" sends POST /pm/team/users with allowed_projects "<bad_scope>"
    Then response status is 403
    Examples:
      | bad_scope            |
      | ges-beta             |
      | ges-alpha,ges-beta   |
      | *                    |

  Scenario: PM cannot exceed project quota or model ceiling
    When "pm_alpha" sends POST /pm/team/users with rpm_limit 31
    Then response status is 403
    When "pm_alpha" sends POST /pm/team/users with allowed_models ["ges-admin-secret"]
    Then response status is 403
    When "pm_alpha" sends POST /pm/team/users with rpm_limit null
    Then response status is 400 or 403

  Scenario: PM cannot disable a shared developer who also belongs to another project
    Given "dev_shared" has allowed_projects "ges-alpha,ges-beta"
    When "pm_alpha" sends POST /pm/team/users/dev_shared/offboard
    Then response status is 403
    And "dev_shared" remains status="active"

Feature: ODC Role Preset Restrictions (Trainee & Auditor)

  Scenario: Trainee can read approved docs and ask Copilot but cannot export or mutate
    Given "intern_01" has role_preset "trainee" and allowed_projects "ges-alpha"
    When "intern_01" calls POST /pm/search/stream for "ges-alpha"
    Then response status is 200
    When "intern_01" calls POST /kb/export for "ges-alpha"
    Then response status is 403
    When "intern_01" calls GET /kb/exports/download for "ges-alpha"
    Then response status is 403
    When "intern_01" reads a draft document in "ges-alpha"
    Then the draft document is excluded / returns 403

  Scenario: Auditor can inspect audit logs and DLP alerts but cannot call LLM inference
    Given "aud_01" has role_preset "auditor" and allowed_projects "*"
    When "aud_01" calls GET /audit/gateway-logs
    Then response status is 200
    When "aud_01" calls GET /audit/dlp-alerts
    Then response status is 200
    When "aud_01" calls POST /v1/chat/completions with a gateway key or PAT
    Then response status is 403
    When "aud_01" calls GET /kb/exports/download
    Then response status is 403

Feature: 1-Click Offboarding Kill Switch

  Scenario: Offboarding immediately invalidates every active credential with HTTP 401
    Given "dev_01" (role_preset "developer", allowed_projects "ges-alpha") holds:
      - an active Web session token "pb_sess_..."
      - an active PAT/MCP key "pb_pat_..."
      - a primary account token "pb_tok_..."
      - an active OAuth refresh token "pbrt_..." and gateway key "pb_gw_..."
      - an active streaming SSE request on POST /v1/chat/completions
    When "pm_alpha" sends POST /pm/team/users/dev_01/offboard
    Then response status is 200
    And "dev_01" has status="disabled" and mcp_accounts.token starts with "__revoked__"
    And the active SSE stream is cancelled within 500ms
    And subsequent requests using "pb_sess_...", "pb_pat_...", "pb_tok_...", or "pb_gw_..." return HTTP 401
    And POST /oauth/token with grant_type="refresh_token" using "pbrt_..." returns HTTP 400 error="invalid_grant"
    And "pm_alpha" cannot re-enable "dev_01" via PATCH /pm/team/users/dev_01/status (returns HTTP 403)

Feature: CodeVista Native OAuth 2.0 PKCE + Device Flow + Refresh Reuse Detection

  Scenario: Complete browser PKCE S256 login matches CodeVista TokenBundleSchema
    Given "dev_01" has password "StrongPassword!123" and email null in mcp_accounts
    When client calls GET /oauth/authorize with client_id="codevista", response_type="code", redirect_uri="http://127.0.0.1:43210/callback", code_challenge=<S256>, code_challenge_method="S256", state="state12345"
    Then response status is 200 with nonce-based Content-Security-Policy and Cache-Control: no-store
    When user submits POST /oauth/login with valid csrf_token, identifier="dev_01", password="StrongPassword!123"
    Then response status is 302 redirecting to "http://127.0.0.1:43210/callback?code=pbac_...&state=state12345"
    When client calls POST /oauth/token with grant_type="authorization_code" and matching code_verifier
    Then response status is 200 with access_token ("pb_gw_..."), token_type ("Bearer"), expires_in (28800), refresh_token ("pbrt_..."), gateway_url ("http://192.168.80.70:8090/v1"), models array
    And user.email equals "dev_01@odc.local" (non-null fallback)
    When client calls GET /oauth/userinfo with Authorization: Bearer <access_token>
    Then response status is 200 with matching user object, gateway_url, models, expires_at, spend_usd=0.0

  Scenario: PKCE mismatch or non-loopback redirect_uri is rejected
    When client calls GET /oauth/authorize with redirect_uri="https://evil.example/callback"
    Then response status is 400
    When client exchanges a valid code with wrong code_verifier
    Then response status is 400 error="invalid_grant"

  Scenario: RFC 8628 Device Flow handles pending, slow_down, and approval
    When client calls POST /oauth/device/code with client_id="codevista"
    Then response status is 200 with device_code ("pbdc_..."), user_code matching "^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$", verification_uri, expires_in=600, interval=5
    When client immediately polls POST /oauth/token twice within 1s
    Then first poll returns 400 error="authorization_pending"
    And second poll returns 400 error="slow_down"
    When user approves user_code via POST /device/approve with valid CSRF and password
    And client polls POST /oauth/token after interval
    Then response status is 200 returning a valid TokenBundleSchema

  Scenario: Refresh token rotation detects reuse and revokes the entire family
    Given "dev_01" holds refresh token RT1 and access key AK1 in family F1
    When client refreshes with RT1 receiving RT2 and AK2
    Then AK1 immediately returns HTTP 401 on GET /oauth/userinfo
    When an attacker replays RT1 on POST /oauth/token
    Then response status is 400 error="invalid_grant" error_description="Refresh token reuse detected; session revoked"
    And RT2 and AK2 are both revoked (AK2 returns HTTP 401 on GET /v1/models)
    And auth_audit_logs contains event_type="security.refresh_token_reuse"

Feature: Local LLM API Gateway, Fair Concurrency Queue & Quotas

  Scenario: /v1/models filters aliases and hides Mac Mini internals
    Given upstream "macmini-m5" at "http://192.168.80.50:1234/v1" serves raw model "qwen3-coder-30b-a3b-mlx"
    And alias "ges-coder-fast" maps to "macmini-m5" / "qwen3-coder-30b-a3b-mlx"
    And "dev_01" is allowed only "ges-coder-fast"
    When "dev_01" calls GET /v1/models with Authorization: Bearer <pb_gw_token>
    Then response contains "ges-coder-fast" and does not contain "192.168.80.50" or "qwen3-coder-30b-a3b-mlx"
    When "dev_01" calls POST /v1/chat/completions with model="qwen3-coder-30b-a3b-mlx"
    Then response status is 404 code="model_not_found"

  Scenario: Streaming chat completion supports tool calls and cancels on disconnect
    Given upstream "macmini-m5" has max_concurrent_requests=1
    When "dev_01" starts a slow streaming POST /v1/chat/completions with stream=true and tools=[...]
    And "dev_01" disconnects mid-stream
    Then the upstream request is aborted and the concurrency slot is freed within 500ms
    And a subsequent request from "dev_02" succeeds immediately

  Scenario: Exceeding daily token quota returns 429
    Given "dev_01" has daily_token_limit=1000 and tokens_used_today=1000
    When "dev_01" calls POST /v1/chat/completions
    Then response status is 429 with Retry-After header
    And gateway_audit_logs records status="rate_limited"

Feature: ODC Air-Gap Lock, DLP Hard-Block, Header Anti-Spoofing & Metadata Audit

  Scenario: PB_ODC_LOCAL_ONLY blocks cloud providers, external connectors, and public upstreams
    Given PB_ODC_LOCAL_ONLY=true
    When Admin sends PUT /pm/ai-settings with provider="openai"
    Then response status is 403
    When Admin sends POST /admin/gateway/upstreams with base_url="<blocked_url>"
    Then response status is 400
    Examples:
      | blocked_url                    |
      | https://api.openai.com/v1      |
      | http://169.254.169.254/latest  |
      | http://0x7f000001:1234/v1      |
      | http://8.8.8.8:1234/v1         |
      | http://[::ffff:8.8.8.8]:1234/v1|
    When any user sends POST /sources/google_drive/ingest
    Then response status is 403
    When any user sends POST /sources/web_crawler/ingest
    Then response status is 403
    When any user sends POST /auth/register
    Then response status is 403

  Scenario: DLP hard-blocks PEM private keys and Project-Brain/CodeVista tokens
    Given PB_GATEWAY_BLOCK_SECRETS=true
    When "dev_01" sends POST /v1/chat/completions containing "<secret_sample>"
    Then response status is 400 with error.code="secret_blocked"
    And the upstream Mac Mini server receives 0 requests
    And gateway_audit_logs records status="blocked" and contains zero characters of "<secret_sample>"
    Examples:
      | secret_sample                                            |
      | -----BEGIN RSA PRIVATE KEY-----\nMIIE...                 |
      | pb_gw_abcdefghijklmnopqrstuvwxyz0123456789               |
      | AKIAIOSFODNN7EXAMPLE                                     |
      | ghp_1234567890abcdefghijklmnopqrstuvwxyz                 |

  Scenario: Header spoofing is ignored and metadata_only logs omit raw prompts
    Given PB_GATEWAY_AUDIT_MODE=metadata_only
    When "dev_01" sends POST /v1/chat/completions with header "X-User-Id: admin", "X-Project-Id: ges-beta", and body user="admin"
    Then gateway_audit_logs stores actor_username="dev_01", project_id="ges-alpha"
    And input_json is NULL and output_json is NULL
```

---

## 6. Edge-Case & Security Threat Matrix

| Threat ID | Attack Vector / Edge Case | Severity | Affected Component | Mitigation & Invariant | Expected Outcome |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `T-01` | PM escalates privilege by assigning `role_preset=admin/pm/auditor`, injecting `capabilities`, or modifying self | Critical | `routes/pm_team.py`, `gateway/presets.py` | Strict allowlist of Tier-3 presets + self-mutation block + `_clamp_persona_capabilities()` (`INV-01`, `INV-02`) | HTTP `403`, audit `denied` |
| `T-02` | PM of Project A offboards shared dev belonging to Projects A & B | High | `routes/pm_team.py`, `gateway/offboarding.py` | Strict subset check `target.allowed_projects ⊆ actor.allowed_projects` (`INV-01`) | HTTP `403`, user stays active |
| `T-03` | Offboarded user reuses cached Web cookie, PAT, `pb_tok_*`, refresh token, or open SSE stream | Critical | `gateway/offboarding.py`, `routes/auth.py`, `routes/gateway_v1.py` | Atomic kill switch rotates `mcp_accounts.token`, revokes all credential tables, cancels active streams via `ActiveStreamRegistry`, zero auth cache (`INV-05`) | Immediate HTTP `401`, stream aborted `< 500ms` |
| `T-04` | Stolen refresh token replayed after legitimate client rotated it | Critical | `gateway/oauth_service.py` | Atomic rotation claim + full `family_id` revocation + `security.refresh_token_reuse` alert (`INV-07`) | HTTP `400 invalid_grant`, all family keys dead |
| `T-05` | CSRF login fixation or OAuth authorization code interception | Critical | `routes/oauth_broker.py` | Nonce cookie + `context_hash` bound CSRF token + mandatory PKCE `S256` + RFC 8252 exact loopback regex (`INV-06`) | HTTP `403` (CSRF) / `400` (PKCE/redirect) |
| `T-06` | DNS rebinding / hex IP / IPv4-mapped IPv6 / 302 redirect bypasses air-gap to hit public cloud or AWS IMDS | Critical | `gateway/validators.py`, `gateway/proxy.py` | `validate_internal_upstream_url()` at register AND connect time, blocks IMDS/public/obfuscated IPs, `follow_redirects=False` (`INV-10`) | HTTP `400` / connection refused |
| `T-07` | Developer bypasses Project-Brain Gateway and calls Mac Mini LM Studio `:1234` directly | High | Network / Mac Mini host | macOS `pf` rule allowing TCP `1234` strictly from `192.168.80.70` (Section 1.2) | Packet dropped at Mac Mini |
| `T-08` | Customer source code secrets (PEM, AWS, GitHub, DB URI, `pb_gw_`) sent to LLM or persisted in audit logs | Critical | `gateway/dlp.py`, `gateway/proxy.py` | Exact `masked_langfuse.py` port + `projectbrain-token` + hard-block HTTP `400` pre-call + mandatory mask before write (`INV-11`) | HTTP `400 secret_blocked`, zero secret persisted |
| `T-09` | ReDoS via malicious Admin/custom DLP regex on 128 KB prompt | Medium | `gateway/dlp.py` | Reject nested-quantifier patterns at save time, cap 20 patterns × 256 chars, run on bounded truncated chunks (`INV-11`) | HTTP `400` on save / bounded latency |
| `T-10` | Spoofed `X-User-Id` / `X-Project-Id` / body `user` attributes quota/audit to another user or project | High | `routes/gateway_v1.py`, `gateway/proxy.py` | Derive identity solely from verified Bearer token; strip spoofed headers; mismatch on bound `key.project_id` → `403` (`INV-11`) | Real actor attributed / HTTP `403` |
| `T-11` | Quota bypass via `stream: true` client omitting `usage` or disconnecting mid-stream | Medium | `gateway/proxy.py`, `gateway/quota.py` | Inject `stream_options.include_usage=true`; conservative `ceil(chars/4)` fallback on disconnect/missing usage (`INV-09`) | Tokens always debited |
| `T-12` | KV-cache exhaustion DoS on Mac Mini 48 GB via 10 concurrent large prompts or abandoned sockets | High | `gateway/upstream_pool.py` | Per-upstream bounded semaphore + fair per-user FIFO queue + `http.disconnect` cancellation (`INV-09`) | HTTP `429`/`504`, instant slot release |
| `T-13` | Token leakage via URL query string (`?token=`) in proxy access logs on `/v1/*` or `/oauth/userinfo` | High | `routes/gateway_v1.py`, `routes/oauth_broker.py` | Reject `?token=` / `?api_key=` / cookie on `/v1/*` and `/oauth/userinfo`; accept `Authorization: Bearer` header ONLY (`INV-08`) | HTTP `401` |
| `T-14` | Hidden cloud API key in `os.environ` or `auth_settings` silently triggers cloud egress in `auto` mode | Critical | `ai/runtime_settings.py` | `PB_ODC_LOCAL_ONLY=true` unconditionally skips `gemini`/`openai`/`minimax`/`aws` in `_select_auto_llm_candidate()` and `_call_explicit_provider()` (`INV-10`) | Routes strictly local or fails `403` |
| `T-15` | Tenant DB collision between Option A (`projectbrain_ges` `:8090`) and existing (`projectbrain` `:8080`) on shared PG cluster | Critical | `core/tenant_manager.py` | Introduce `PB_PROJECT_DB_PREFIX` (default `pb_proj_`, Option A sets `pb_ges_proj_`) in `sanitize_project_db_name()` (Section 1.3) | Physically distinct tenant DBs |
| `T-16` | Default seed token `pb_tok_admin` left active in ODC production | Critical | `routes/auth.py`, `routes/admin_gateway.py` | Existing `has_default_token` guard blocks governance/upstream/offboarding ops in `PB_ODC_LOCAL_ONLY=true` until rotated (`INV-02`) | HTTP `403`, startup warning |
| `T-17` | Unknown username timing enumeration on `/oauth/login` and `/device/approve` | Medium | `routes/oauth_broker.py` | Dummy PBKDF2-HMAC-SHA256 (`310,000` iter) verify for unknown accounts + per-IP/user sliding rate limits (`INV-06`) | Constant-time `401` / `429` |
| `T-18` | `codevista.json` `lockProviders: true` blocks CodeVista's built-in MCP client to Project-Brain `/mcp-http` | Medium | `gateway/onboarding.py` | Document & emit explicit `network.allowedHosts`, `.mcp.json`, and `projectbrain-mcp-proxy` / enterprise policy note matching `gateway.ts:314-324` (`INV-12`) | Predictable Day-1 onboarding |
| `T-19` | Trainee downloads bulk KB archive via legacy `/kb/exports/download` missing capability check | High | `routes/kb.py` | Add `capability="export:download"` to `POST /kb/export`, `GET /kb/exports/list`, `GET /kb/exports/download` (`INV-03`) | HTTP `403` |
| `T-20` | Unprofiled `reader` loses `client` / `portal:only` isolation or breaks `test_security_iam_v31.py` | High | `routes/auth.py` | Keep `client` untouched in `PERSONA_CAPABILITIES`; only apply `trainee`/`auditor` when `account_persona_profiles.primary_persona` explicitly selects them (Section 0) | Existing IAM tests remain 100% green |

---

## 7. Operational Hardening & Rollout Checklist (Ubuntu `192.168.80.70` + Mac Mini M5 Pro)

1. **PostgreSQL Setup (Option A)**:
   ```sql
   CREATE DATABASE projectbrain_ges OWNER postgres;
   ```
   Verify `pgvector` and `pg_trgm` extensions are enabled in `projectbrain_ges` (migration/bootstrap auto-creates them). Existing `projectbrain` database stays completely untouched.
2. **Mac Mini M5 Pro 48 GB Firewall (`pf`)**:
   Configure `/etc/pf.anchors/com.ges.lmstudio`:
   ```pf
   pass in quick proto tcp from 192.168.80.70 to any port 1234 keep state
   block drop in quick proto tcp from any to any port 1234
   ```
   Load anchor and verify a dev workstation receives timeout while `192.168.80.70` gets `200 OK` from `http://<MAC_MINI_IP>:1234/v1/models`.
3. **Ubuntu Reverse Proxy (Nginx, Recommended for Phase 3 Production)**:
   - Terminate internal TLS (LAN CA cert), forward `X-Forwarded-For` / `X-Forwarded-Proto`, set `PB_TRUSTED_PROXIES=127.0.0.1`.
   - Disable buffering on `/v1/chat/completions`, `/mcp`, `/mcp-http`, and `/pm/search/stream` (`proxy_buffering off; proxy_read_timeout 300s;`).
   - Restrict port `8090` to ODC LAN CIDR allowlist.
4. **Day-0 Admin Bootstrap**:
   - Start Project-Brain `:8090` with `PB_ODC_LOCAL_ONLY=true`, `PB_ALLOW_REGISTRATION=false`, `PB_REQUIRE_REST_AUTH=true`, `PB_PROJECT_DB_PREFIX=pb_ges_proj_`, unique `PB_SECRET_KEY`.
   - Immediately rotate `admin` password and `pb_tok_admin` seed token.
   - Register Mac Mini upstream via `POST /admin/gateway/upstreams`, run `/test` and `/sync-models`, create curated aliases (`ges-coder-fast`, `ges-coder-pro`, `ges-ba-writer`, `ges-embed-local`).
5. **Required Stage 4 Automated Test Suites** (SQLite parity + mock OpenAI/LM Studio server):
   - `tests/test_ges_hierarchical_iam.py` (`INV-01`, `INV-02`, `INV-03`, `INV-04`, `INV-05`, backward compat w/ `test_security_iam_v31.py`)
   - `tests/test_ges_oauth_broker.py` (`INV-06`, `INV-07` — PKCE, redirect regex, CSRF, Device Flow `pending`/`slow_down`, refresh race & reuse detection, `user.email` fallback, security headers)
   - `tests/test_ges_gateway_proxy.py` (`INV-08`, `INV-09` — `/v1/models` alias filtering, SSE streaming + tools + `reasoning_content`, embeddings, concurrency queue fairness/full/timeout, disconnect cancellation, RPM/TPM/daily quotas)
   - `tests/test_ges_airgap_dlp_audit.py` (`INV-10`, `INV-11`, `INV-12` — `PB_ODC_LOCAL_ONLY` cloud/connector/IP/DNS/redirect blocks, all DLP rules + custom regex ReDoS check, header anti-spoofing, `metadata_only` vs `masked_preview`, retention purge, Onboarding Kit hygiene)
