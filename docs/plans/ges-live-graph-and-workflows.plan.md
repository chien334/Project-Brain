# Architecture & Parallel Execution DAG Plan: Dedicated Per-Project Server, Live Graph Builder & Dynamic Windows-First Workflow Automation

- **Feature ID**: `ges-live-graph-and-workflows`
- **Source Spec**: [ges-live-graph-and-workflows.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-live-graph-and-workflows.spec.md)
- **Master To-Do Board (Jira Replacement)**: [ges-live-graph-and-workflows.todo.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-live-graph-and-workflows.todo.md)
- **Target Branch**: `develop-ges` (verified active)
- **Target Pilot Server**: `http://192.168.80.70:8090` (`hospital-suite`; `:8080` strictly untouched)
- **Execution Mode**: `HYBRID_OPENCODE` (OpenCode CLI `lan/qwen4-coding` `$0.00` local build priority + Antigravity Subagents; Gemini Desktop App omitted per Ubuntu host preference)
- **Status**: Ready for Wave `P1-W1` Execution

---

## 1. Executive Architecture & Dedicated Server Topology

### 1.1 Dedicated Per-Project Server (`PB_SERVER_MODE=dedicated_project`)
One Project-Brain Server instance maps 1:1 to a single engagement/ODC (`PB_ENGAGEMENT_NAME`), while existing `project_id` values act as isolated **Sub-Projects / Workstreams** (`core-emr`, `zalo-miniapp`, `agent-hub`) backed by `OM_MULTI_DB_ENABLED=true` and `PB_PROJECT_DB_PREFIX=pb_ges_proj_`.

```mermaid
flowchart LR
    subgraph LAN["ODC LAN (192.168.80.0/24 - Air-Gapped)"]
        UI["Web Browser<br/>/app/graph/explorer (P1)<br/>/app/workflows (P3-P4)"]
        WIN["Windows 10/11 pb_runner<br/>Outbound-Only WS/Long-Poll<br/>Dedicated Chrome Profile (P2)"]
        IDE["Dev IDE / CodeVista<br/>MCP + codevista.ide_task (P4)"]
    end

    subgraph SRV["Ubuntu Server 192.168.80.70:8090"]
        NGX["Nginx Reverse Proxy<br/>ges_no_query + Header Strip<br/>SSE & WS Upgrade"]
        API["FastAPI + Pure-ASGI WS<br/>RBAC + Sub-Project Isolation"]
        WG["workspace_guard.py<br/>Fail-Closed Root + Symlink Guard"]
        BR["build_runner.py<br/>5-Phase Async SSE + Degree Snapshot"]
        WF["workflows/* DAG Engine<br/>HMAC Lease + Non-eval Expr + DLP"]
        PG["PostgreSQL 16 (Dual SQLite CI)<br/>018_graph_build_jobs<br/>019_dynamic_workflows"]
        HUB["Document Hub + CrossSourceLinker<br/>+ M8 v2 Living Pitfalls"]
        LLM["Mac Mini Local LLM Gateway<br/>(Internal Nonce Boundary)"]
    end

    UI -->|"HTTPS/HTTP + Bearer + Fetch SSE"| NGX
    WIN -->|"Outbound WSS/WS + pblease.v1"| NGX
    IDE -->|"OAuth/PAT MCP"| NGX
    NGX --> API
    API --> WG
    API --> BR
    API --> WF
    BR --> PG
    BR --> HUB
    WF -->|"server.graphify.build_source"| BR
    WF --> PG
    WF --> LLM
    WF --> HUB
```

### 1.2 Grounded Repository Baseline (Verified on `develop-ges`)
| Existing File | Line Count | Key Integration Point | Assigned Channel Rule |
|---|---:|---|---|
| `src/projectbrain/server/static/app.js` | `9,835` | `ROUTES` (`L744–780`), `renderCodeGraph(nodes, edges)` (`L6417`) | **AGY Neon only** (exceeds 58k context) |
| `src/projectbrain/server/static/style.css` | `13,797` | Do NOT edit directly — add isolated `graph_builder.css` & `workflow_studio.css` | Avoid monolith churn |
| `src/projectbrain/server/static/index.html` | `3,026` | CDN tags (`L12–16`, `L272`), `#codeGraphTab` (`L1281–1391`), inline `<script>` (`L7–9`) | **AGY Neon only** |
| `src/projectbrain/gateway/role_catalog.py` | `2,540` | `PERMISSION_GROUPS` (`L60`), `PERMISSION_CATALOG` (`L98`), `MCP_TOOL_CATALOG` (`L442`) | **AGY Helium only** |
| `src/projectbrain/graphify_engine/extractor.py` | `4,710` | `CODE_EXTENSIONS` (`L118`), `DOC_HUB_EXTENSIONS` (`L164`), `IGNORED_DIRS` (`L175–194`), `scoped_paths` (`L3317`) | **AGY Helium only** |
| `src/projectbrain/graphify_engine/mistake_consolidator.py` | `2,573` | `VALID_SIGNAL_SOURCES` (`L85`), `ALLOWED_REPORT_KINDS` (`L96`), `ingest_mistake_report()` (`L807`) | **AGY Helium only** |
| `src/projectbrain/ai/mcp.py` | `6,200+` | MCP tool registration (`projectbrain_query_rtm` `L5613`, `projectbrain_get_project_pitfalls` `L6151`) | **AGY Helium only** |
| `src/projectbrain/server/routes/graphify.py` | `1,499` | `_validate_local_path()` (`L100`), `_upsert_project_metadata()` (`L112`), `router` prefix `/graphify` (`L48`) | **AGY Neon only** |
| `src/projectbrain/server/api.py` | `1,542` | `_READ_ONLY_POST_ROUTES` (`L118–131`), `_PROTECTED_REST_PREFIXES` (`L133`), `_PROJECT_SCOPED_PREFIXES` (`L156`), `_DEFAULT_CSP_HEADER` (`L225`), `lifespan` (`L1058`), `add_sse_headers` (`L1115`), `retention_purge_loop` import (`L21`) | **AGY Neon only** |
| `src/projectbrain/server/static/modules/persona_nav.js` | `1,091` | `ROLE_CORE_NAV`, `SECONDARY_NAV_ORDER`, `canShowNavLink` | **AGY Neon only** |
| `src/projectbrain/core/db.py` | `1,840` | `_MASTER_ONLY_TABLES` (`L31–62`), `run_migrations()` (`L431`) | **AGY Helium only** |
| `src/projectbrain/core/config.py` | `746` | `EnvConfig` (`L93–746`), `pb_getenv()` (`L38`) | OpenCode `lan/qwen4-coding` (`$0`) safe |
| `deploy/ges/.env.ges.example` | `74` | Dedicated Server env vars | OpenCode `lan/qwen4-coding` (`$0`) safe |
| `deploy/ges/nginx-ges.conf` | `215` | `ges_no_query`, explicit header-stripping per `location` | OpenCode (P1) / AGY Neon (P2) |
| Existing regression suite (`tests/test_ges_*.py` + `tests/test_m8_v2_*.py`) | **227 tests** | Baseline verified via `pytest --collect-only` | Gate 2 Regression Guard |

### 1.3 Verified Reusable Security & Engine Helpers
- RBAC & project scoping: `src/projectbrain/server/routes/auth.py` — `_require_capability(request, min_role="reader", capability=None, project_id=None, source_id=None, block_default_seed_token=False, disallow_seed_token=False, require_auth=False)` (`L1225`), `is_project_allowed(project_id, allowed_projects_str)` (`L329`), `_record_capability_denial(...)` (`L1167`).
- PM delegation subset guard: `src/projectbrain/gateway/presets.py` — `validate_pm_target_scope(actor_projects, target_projects, strict_subset=True)` (`L320`).
- DLP: `src/projectbrain/gateway/dlp.py` — `BLOCKING_SECRET_RULES` (`L116`), `mask_text(text, custom=()) -> Tuple[str, List[str]]` (`L733`), `mask_object(obj, custom=()) -> Tuple[Any, List[str]]` (`L768`).
- Security Guards: `src/projectbrain/server/security_guards.py` — `resolve_project_jailed_path(...)` (`L368`), `encrypt_secret(value: str) -> str` (`L663`), `strip_memory_echo_blocks(text: str) -> str` (`L745`), `strip_prompt_injection_delimiters(text: str, nonce: str = "") -> str` (`L844`), `strip_external_markdown_images(text: str) -> str` (`L873`).
- Document Hub ingest: `src/projectbrain/graphify_engine/hub_bootstrap.py` — `derive_doc_key`, `ingest_document_versioned` (`L27`, `L1765`).
- Cross-source link: `CrossSourceLinker().auto_link_project(...)` (`src/projectbrain/graphify_engine/cross_source_linker.py:L5145`).

### 1.4 Channel Allocation Summary (`HYBRID_OPENCODE` — 52 Total Tasks)
| Phase | Total Tasks | OpenCode `lan/qwen4-coding` (`$0.00`) | AGY `gemini-4-helium` (`inherit`) | AGY `gemini-4-neon` (`pro`) | AGY `gemini-4-carbon` (`pro`, Rule 1) |
|---|---:|---:|---:|---:|---:|
| **Phase 1** (Trụ cột A: Live Graph Builder) | 14 | 7 (`50.0%`) | 4 | 2 | 1 |
| **Phase 2** (Trụ cột B: Registry, Lease, DAG, `pb_runner`) | 16 | 9 (`56.3%`) | 2 | 2 | 3 |
| **Phase 3** (Air-Gap Workflow Studio `/app/workflows`) | 10 | 5 (`50.0%`) | 2 | 2 | 1 |
| **Phase 4** (Governance, CodeVista, MCP, M8 v2) | 12 | 4 (`33.3%`) | 4 | 2 | 2 |
| **Grand Total** | **52** | **25 (`48.1%`)** | **12 (`23.1%`)** | **8 (`15.4%`)** | **7 (`13.5%`)** |

> [!IMPORTANT]
> **Hard Context Budget Rule (`lan/qwen4-coding` 64k Mac Mini ceiling / 58k OpenCode limit)**:
> OpenCode `lan/qwen4-coding` receives **ONLY** brand-new modular files (`1–4` cohesive small files, `< 15k` tokens context), compact config files (`config.py`, `.env.ges.example`, `nginx-ges.conf`, `pyproject.toml`), SQL migrations, unit tests, and runbooks. It **NEVER** receives monolithic existing files (`app.js`, `style.css`, `index.html`, `role_catalog.py`, `extractor.py`, `graphify.py`, `api.py`, `persona_nav.js`, `mistake_consolidator.py`, `mcp.py`, `auth.py`) or Rule 1 security-critical crypto/lease/audit tasks.

---

## 2. Exact Module Boundaries, DDL Migrations & Interface Signatures

Locking these exact contracts guarantees Wave 1–2 parallel builders integrate cleanly on the first pass without import or schema mismatches.

### 2.1 Environment Configuration (`src/projectbrain/core/config.py`)
New fields on `EnvConfig` (all read via `pb_getenv`):
- `server_mode: str` (`PB_SERVER_MODE`, default `"standard"`, `"dedicated_project"` enables fail-closed workspace & >=32-byte lease key)
- `engagement_name: str` (`PB_ENGAGEMENT_NAME`, default `""`)
- `project_workspace_root: str` (`PB_PROJECT_WORKSPACE_ROOT`, default `""`)
- `extra_workspace_roots: str` (`PB_EXTRA_WORKSPACE_ROOTS`, default `""`)
- `max_concurrent_graph_builds: int` (`PB_MAX_CONCURRENT_GRAPH_BUILDS`, default `2`, clamp `1..8`)
- `graph_preview_max_nodes: int` (`PB_GRAPH_PREVIEW_MAX_NODES`, default `300`, clamp `50..350`)
- `graph_preview_max_edges: int` (`PB_GRAPH_PREVIEW_MAX_EDGES`, default `500`, clamp `50..599` `< MAX_VIS_EDGES=600`)
- `wf_lease_signing_key: str` (`PB_WF_LEASE_SIGNING_KEY`, fallback `PB_SECRET_KEY`; fail-closed if `< 32` bytes in `dedicated_project`)
- `wf_lease_max_ttl_seconds: int` (`PB_WF_LEASE_MAX_TTL_SECONDS`, default `300`, clamp `10..1800`)
- `wf_kill_switch_timeout_ms: int` (`PB_WF_KILL_SWITCH_TIMEOUT_MS`, default `2000`, clamp `500..5000`)
- `wf_allowed_client_cidrs: str` (`PB_WF_ALLOWED_CLIENT_CIDRS`, default `"192.168.80.0/24,127.0.0.1/32"`)
- `wf_max_screenshot_bytes: int` (`PB_WF_MAX_SCREENSHOT_BYTES`, default `5242880`)
- `wf_artifacts_root: str` (`PB_WF_ARTIFACTS_ROOT`, default `"./data/workflow_artifacts"`)
- `wf_require_two_person_approval: bool` (`PB_WF_REQUIRE_TWO_PERSON_APPROVAL`, default `False` pending Spec Open Question #1; configurable)
- `wf_artifact_retention_days: int` (`PB_WF_ARTIFACT_RETENTION_DAYS`, default `30` pending Spec Open Question #3; configurable)
- `wf_enable_session_vault: bool` (`PB_WF_ENABLE_SESSION_VAULT`, default `False`)

### 2.2 Database Migrations (ANSI Dual-Dialect SQLite 3 & PostgreSQL 16 — Master DB)
Registered in `src/projectbrain/core/db.py` `_MASTER_ONLY_TABLES`:

1. **`src/projectbrain/migrations/018_graph_build_jobs.sql`** (exact DDL per Spec §3.1.3):
   - Table: `graph_build_jobs`
   - Indexes: `idx_gbj_project_created`, `idx_gbj_status_created`, `idx_gbj_lock_lookup`, `idx_gbj_batch_group`
   - Dual-dialect lock: PG `pg_advisory_xact_lock(hashtext(f"{project_id}:{source_id}:{branch}"))`; SQLite `BEGIN IMMEDIATE` + in-process `asyncio.Lock` per key.

2. **`src/projectbrain/migrations/019_dynamic_workflows.sql`** (exact DDL per Spec §3.2.7):
   - Tables (all 9 registered in `_MASTER_ONLY_TABLES`):
     `workflow_clients`, `workflow_client_capabilities`, `workflow_definitions`, `workflow_versions`, `workflow_runs`, `workflow_step_runs`, `workflow_task_leases`, `workflow_approvals`, `workflow_audit_logs`
   - Plus optional lightweight table `workflow_enrollment_tokens` (or stored hashed inside `workflow_audit_logs`/in-memory+DB table — **locked decision**: add `workflow_enrollment_tokens` table `(token_id TEXT PRIMARY KEY, token_hash TEXT NOT NULL, project_id TEXT NOT NULL, created_by TEXT NOT NULL, used_by_client_id TEXT, expires_at BIGINT NOT NULL, used_at BIGINT, created_at BIGINT NOT NULL)` inside `019_dynamic_workflows.sql` and register in `_MASTER_ONLY_TABLES` so enrollment survives restarts and is single-use atomic!).
   - Plus optional `workflow_session_secrets` table (or Phase 4 module-scoped DDL in `session_vault.py` using `CREATE TABLE IF NOT EXISTS` gated by `PB_WF_ENABLE_SESSION_VAULT`, keeping `019` minimal; **locked decision**: include `workflow_enrollment_tokens` in `019` and create `workflow_session_secrets` in `019` as well so there is no surprise migration `020` needed).

### 2.3 Phase 1 Exact Module Contracts
```python
# src/projectbrain/graphify_engine/workspace_guard.py
class WorkspaceRootUnconfiguredError(RuntimeError): ...  # HTTP 503 workspace_root_unconfigured
class WorkspacePathError(ValueError):
    code: str  # "invalid_path" | "symlink_escape_blocked" | "path_outside_root" | "unknown_root" | "not_directory"

@dataclass(frozen=True)
class WorkspaceRoot:
    root_id: str          # "primary", "extra_1", ...
    label: str
    path: Path            # realpath-resolved
    is_primary: bool

def get_allowed_workspace_roots() -> list[WorkspaceRoot]: ...
def resolve_safe_dir(root_id: str, rel_path: str = "") -> tuple[WorkspaceRoot, Path]: ...
def is_sensitive_filename(name: str) -> bool: ...
def browse_directory(
    root_id: str, rel_path: str, project_id: str, branch: str = "main", max_entries: int = 500
) -> dict[str, Any]: ...
def preview_directory(
    root_id: str, rel_path: str, *, include_docs: bool = True, auto_split_docs: bool = True, max_scan_files: int = 50000
) -> dict[str, Any]: ...
def collect_safe_files(
    root_id: str, rel_path: str, *, include_docs: bool = True, max_scan_files: int = 50000
) -> dict[str, Any]:
    """Returns {'dir_path', 'git_branch', 'code_files': list[Path], 'doc_files': list[Path], 'skipped_symlinks': int, 'skipped_sensitive': int, 'skipped_oversized': int}."""
```

```python
# src/projectbrain/graphify_engine/build_runner.py
class BuildLockConflictError(RuntimeError):
    active_job_id: str  # HTTP 409

class GraphBuildRunner:
    async def submit_job(self, *, project_id: str, source_id: str, root_id: str, rel_path: str,
                         branch: str = "main", mode: str = "full", auto_split_docs: bool = True,
                         auto_link_sources: bool = True, cluster_communities: bool = False,
                         batch_group_id: str | None = None,
                         actor_username: str, actor_role: str, actor_persona: str) -> dict[str, Any]: ...
    async def submit_batch(self, *, project_id: str, items: list[dict[str, Any]],
                           actor_username: str, actor_role: str, actor_persona: str) -> dict[str, Any]: ...
    async def cancel_job(self, job_id: str, *, project_id: str, actor_username: str, reason: str = "") -> dict[str, Any]: ...
    def list_jobs(self, *, project_id: str, source_id: str | None = None, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]: ...
    def get_job(self, job_id: str) -> dict[str, Any] | None: ...
    async def subscribe(self, job_id: str, *, last_event_id: int = 0) -> AsyncIterator[str]: ...
    def recover_stale_build_jobs(self) -> int: ...

async def run_graph_build_job_internal(
    *, project_id: str, source_id: str, root_id: str, rel_path: str, branch: str = "main",
    mode: str = "full", auto_split_docs: bool = True, auto_link_sources: bool = True,
    cluster_communities: bool = False, actor_username: str, actor_role: str, actor_persona: str,
    wait_for_completion: bool = True,
) -> dict[str, Any]: ...

def build_preview_snapshot(nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
                           *, max_nodes: int = 300, max_edges: int = 500,
                           job_id: str, source_id: str) -> dict[str, Any]: ...
def get_build_runner() -> GraphBuildRunner: ...
```

```javascript
// src/projectbrain/server/static/modules/graph_builder.js
export function initGraphBuilder({
  getAuthHeaders,       // () => Record<string, string>
  apiFetch,             // (url, opts) => Promise<Response>
  getActiveProjectId,   // () => string
  getAccount,           // () => { role, role_preset, capabilities, username }
  onPreviewSnapshot,    // (snapshot) => void  (incremental vis.DataSet diff)
  onBuildComplete,      // ({ projectId, sourceId, branch, summary }) => void
  onToast,              // (message, type) => void
} = {}) {}
export function openSourcePickerModal() {}
export function attachJobStream(jobId) {}
export function refreshBuildHistory(projectId) {}
```

**SSE Frame Contract (`GET /graphify/build-jobs/{job_id}/stream`)**:
- Headers: `Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`.
- Auth: `Authorization: Bearer ...` header only (reject `?token=` with `400 query_token_forbidden`!).
- Optional reconnect header: `Last-Event-ID: <monotonic_seq>`.
- Event types: `phase`, `progress`, `log`, `graph_preview` (`<= 350` nodes, `<= 500` edges), `done` | `failed` | `cancelled`; heartbeat `: keepalive\n\n` every `15s`.

**`window.PBGraphExplorer` minimal bridge in `app.js`** (so `graph_builder.js` never touches `app.js` internals):
- `applyIncrementalPreview(snapshot)` — uses cached `vis.DataSet` (`update()`/`remove()`), disables physics when `nodes > 200` (`stabilization: { iterations: 80 }`), never calls `network.destroy()`.
- `finishLivePreviewAndReload({ projectId, sourceId, branch })` — removes partial badge, refreshes `#cgProjectSelect`, calls `/graphify/graph?project_id=...&branch=...&source_id=...&limit=500` → `renderCodeGraph(nodes, edges)`.
- `getNetwork()` / `getActiveProjectId()`.

### 2.4 Phase 2–4 Exact Module Contracts
```python
# src/projectbrain/workflows/lease.py  (Rule 1: AGY gemini-4-carbon)
def hash_token(raw_token: str) -> str: ...
def mint_enrollment_token(project_id: str, created_by: str, ttl_sec: int = 900) -> tuple[str, dict[str, Any]]: ...
def consume_enrollment_token(raw_token: str, client_id: str) -> dict[str, Any]: ...
def mint_client_token() -> tuple[str, str, str]:  # (raw_pb_cli_token, sha256_hash, prefix_10)
def verify_client_token(raw_token: str, expected_hash: str) -> bool: ...
def validate_url_prefix_allowlist(prefixes: list[str]) -> list[str]: ...  # blocks *, userinfo, IMDS, non-http(s)
def check_client_ip_allowed(client_ip: str, cidrs_csv: str) -> bool: ...
def issue_task_lease(*, run_id: str, step_run_id: str, client_id: str, project_id: str,
                     capability_id: str, risk_level: str, allowed_url_prefixes: list[str],
                     max_duration_sec: int) -> tuple[str, dict[str, Any]]: ...  # returns ("pblease.v1.<p>.<s>", row)
def verify_task_lease(token: str, *, expected_client_id: str, expected_capability_id: str | None = None,
                      expected_project_id: str | None = None) -> dict[str, Any]: ...
def consume_task_lease_atomic(jti: str, *, client_id: str) -> dict[str, Any]: ...  # rowcount==1 or 403 lease_already_consumed
def revoke_leases_for_client(client_id: str) -> int: ...
def revoke_leases_for_run(run_id: str) -> int: ...
def append_audit_log(*, event_type: str, outcome: str, project_id: str | None = None,
                     actor_username: str | None = None, actor_role: str | None = None,
                     client_id: str | None = None, workflow_id: str | None = None,
                     run_id: str | None = None, step_run_id: str | None = None,
                     lease_jti: str | None = None, payload_for_hash: Any = None,
                     details: dict[str, Any] | None = None, ip_address: str | None = None) -> str: ...
```

```python
# src/projectbrain/workflows/schema.py
def validate_capability_descriptor(desc: dict[str, Any]) -> dict[str, Any]: ...  # Draft 2020-12, no remote $ref, <=64KiB, depth<=10
def validate_dag_definition(dag: dict[str, Any]) -> list[str]: ...  # returns Kahn topo order; <=100 nodes, <=250 edges, cycle check
def validate_step_input(schema: dict[str, Any], value: dict[str, Any]) -> None: ...

# src/projectbrain/workflows/expression.py
class UnsafeExpressionError(ValueError): ...  # HTTP 400 unsafe_expression
def resolve_template(value: Any, context: dict[str, Any]) -> Any: ...
def evaluate_condition(expr: str, context: dict[str, Any]) -> bool: ...  # non-eval recursive-descent AST

# src/projectbrain/workflows/artifacts.py
def store_artifact(*, project_id: str, run_id: str, step_run_id: str, filename: str,
                   data: bytes, content_type: str) -> dict[str, Any]: ...  # magic bytes PNG/JPEG/WEBP/JSON/TXT, max 5MiB, reject SVG/HTML
def open_artifact_jailed(artifact_id: str, *, project_id: str) -> tuple[Path, str, str]: ...
def purge_expired_artifacts(retention_days: int) -> int: ...
```

### 2.5 Exact RBAC Matrix (All 10 ODC Roles + Legacy `client`)
| Capability ID | Group | `admin_only` | Seeded Roles (`default_roles_seed.json`) | Phase |
|---|---|---|---|---|
| `graph:build` | `code_mcp` | `false` | `admin`, `pm`, `tech_lead` *(+ defense-in-depth `role_preset` check)* | P1 |
| `workflow:design` | `workflow_automation` | `false` | `admin`, `pm`, `tech_lead`, `ba`, `qc` | P2 |
| `workflow:run` | `workflow_automation` | `false` | `admin`, `pm`, `tech_lead`, `ba`, `qc` | P2 |
| `workflow:manage_clients` | `workflow_automation` | `true` | `admin`, `pm` *(scoped via `validate_pm_target_scope`)* | P2 |
| `workflow:approve_high_risk` | `workflow_automation` | `true` | `admin`, `pm` *(scoped + optional Two-Person Gate)* | P2 |
| MCP `projectbrain_trigger_workflow` | `MCP_TOOL_CATALOG` (`write`) | `false` | `admin`, `pm`, `tech_lead`, `ba`, `qc` (`auditor`=`__none__`, `client`=denied) | P4 |
| MCP `projectbrain_get_workflow_run` | `MCP_TOOL_CATALOG` (`read`) | `false` | `admin`, `pm`, `tech_lead`, `ba`, `qc`, `developer`, `dev_fe`, `dev_be` | P4 |

---

## 3. Phase-by-Phase Parallel Execution DAG Tables

> [!IMPORTANT]
> **Strict Disjoint File Scope Invariant**: Every row inside the same `Parallel Group` owns **100% non-overlapping files**. Overlapping shared files (`api.py`, `app.js`, `index.html`, `role_catalog.py`, `workflows.py`, `workflow_studio.js`) are serialized cleanly across waves via `depends_on`.

### 3.1 Phase 1 — Trụ cột A: UI Server Source Picker + Live Build SSE + Progressive Graph Viewer

```mermaid
flowchart TD
    subgraph P1W1["P1-W1 (6 Parallel: 3 OpenCode $0 + 3 AGY Helium)"]
        P101["P1-01: 018 SQL (OC $0)"]
        P102["P1-02: workspace_guard.py (OC $0)"]
        P103["P1-03: config + env + nginx (OC $0)"]
        P104["P1-04: RBAC graph:build + db.py (Helium)"]
        P105["P1-05: extractor.py guards (Helium)"]
        P106["P1-06: vendor vis-network + CSS (Helium)"]
    end
    subgraph P1W2["P1-W2 (3 Parallel: 3 OpenCode $0)"]
        P107["P1-07: build_runner.py (OC $0)"]
        P108["P1-08: graph_builder.js (OC $0)"]
        P109["P1-09: test_ges_workspace_guard.py (OC $0)"]
    end
    subgraph P1W3["P1-W3 (Integration)"]
        P110["P1-10: graphify.py + api.py + index.html + app.js (Neon)"]
    end
    subgraph P1V["P1-VERIFY (Gates 1-3)"]
        P111["P1-11: test_ges_ui_graph_builder.py (OC $0)"]
        P112["P1-12: pytest + Regression 227+ + Live Chrome E2E (Helium)"]
    end
    subgraph P1A["P1-AUDIT (Gate 4 Parallel)"]
        P113["P1-13: 5-Axis Code Review (Neon)"]
        P114["P1-14: OWASP/INV-WF Security Audit (Carbon 🔒)"]
    end
    P101 & P102 & P103 & P104 & P105 --> P107
    P106 --> P108
    P101 & P102 & P105 --> P109
    P104 & P106 & P107 & P108 --> P110
    P110 --> P111
    P109 & P111 --> P112
    P112 --> P113 & P114
```

| Task ID | Wave / Group | Persona | Channel & Model | `depends_on` | Strictly Disjoint Target Files | Deliverable / Key Scope |
|---|---|---|---|---|---|---|
| `P1-01` | `P1-W1` / `p1_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/migrations/018_graph_build_jobs.sql` | Dual-dialect SQLite/PG DDL for `graph_build_jobs` + 4 indexes (Spec §3.1.3). |
| `P1-02` | `P1-W1` / `p1_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/graphify_engine/workspace_guard.py` | Fail-closed workspace roots, traversal/symlink/prefix guard, zero-shell `.git/HEAD` reader, `IGNORED_DIRS` + secret denylist, `browse_directory`, `preview_directory`, `collect_safe_files`. |
| `P1-03` | `P1-W1` / `p1_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/core/config.py`, `deploy/ges/.env.ges.example`, `deploy/ges/nginx-ges.conf` | Add `PB_SERVER_MODE`, `PB_ENGAGEMENT_NAME`, `PB_PROJECT_WORKSPACE_ROOT`, `PB_EXTRA_WORKSPACE_ROOTS`, `PB_MAX_CONCURRENT_GRAPH_BUILDS`, `PB_GRAPH_PREVIEW_MAX_NODES/EDGES`, `PB_WF_*` config fields; add `/graphify/` SSE Nginx location with full spoofable-header strip. |
| `P1-04` | `P1-W1` / `p1_w1` | `builder` | **AGY `gemini-4-helium` (`inherit`)** | — | `src/projectbrain/gateway/role_catalog.py`, `src/projectbrain/gateway/default_roles_seed.json`, `src/projectbrain/core/db.py` | Add `graph:build` capability (`code_mcp`), seed ONLY for `admin`, `pm`, `tech_lead`; register `graph_build_jobs` in `_MASTER_ONLY_TABLES`. |
| `P1-05` | `P1-W1` / `p1_w1` | `builder` | **AGY `gemini-4-helium` (`inherit`)** | — | `src/projectbrain/graphify_engine/extractor.py` | Add `bin`, `obj`, `target`, `coverage`, `.next`, `.nuxt`, `.turbo`, `.cache`, `.idea`, `.vscode`, `.ssh`, `.aws`, `.gnupg` to `IGNORED_DIRS`; add `is_relative_to()` + `is_symlink()` guard on `scoped_paths`. |
| `P1-06` | `P1-W1` / `p1_w1` | `builder` | **AGY `gemini-4-helium` (`inherit`)** | — | `src/projectbrain/server/static/vendor/vis-network.min.js`, `src/projectbrain/server/static/modules/graph_builder.css` | Vendor pinned `vis-network.min.js` (verify SHA-256, zero external refs); create isolated responsive CSS module for Source Picker modal, Dry-Run card, Split-Pane Live Build drawer, and History table (dark/light tokens). |
| `P1-07` | `P1-W2` / `p1_w2` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P1-01, P1-02, P1-03, P1-04, P1-05` | `src/projectbrain/graphify_engine/build_runner.py` | 5-phase async job runner (`scanning` → `extracting_ast` → `splitting_docs` → `persisting` → `auto_linking`), semaphore, dual-dialect unique lock (`409`), batch queue (max 20), degree-ranked `build_preview_snapshot`, ring buffer 500 events + `Last-Event-ID` + `15s` keepalive, `mask_text()` DLP, `run_graph_build_job_internal()`, `recover_stale_build_jobs()`. |
| `P1-08` | `P1-W2` / `p1_w2` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P1-06` | `src/projectbrain/server/static/modules/graph_builder.js` | Zero-CDN ESM module: Server Source Picker modal, Dry-Run Preview card, Split-Pane Live Build stepper/KPIs/200-line console, `fetch()`+`ReadableStream` SSE reader with `Last-Event-ID` (no `?token=`), Cancel button, History table, `DOMPurify`/`textContent`. |
| `P1-09` | `P1-W2` / `p1_w2` | `test-engineer` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P1-01, P1-02, P1-05` | `tests/test_ges_workspace_guard.py` | Unit tests for fail-closed root (`503`), traversal/prefix confusion/CRLF/`\x00`/Windows drive prefix, symlink dir/file escape, sensitive file denylist, `IGNORED_DIRS`, `018` migration idempotency. |
| `P1-10` | `P1-W3` / `p1_w3` | `builder` | **AGY `gemini-4-neon` (`pro`)** | `P1-04, P1-06, P1-07, P1-08` | `src/projectbrain/server/routes/graphify.py`, `src/projectbrain/server/api.py`, `src/projectbrain/server/static/index.html`, `src/projectbrain/server/static/app.js` | Add 8 Phase 1 REST/SSE endpoints + `_require_graph_builder`/`_require_graph_viewer` defense-in-depth (reject `?token=`); drop `https://unpkg.com` from `_DEFAULT_CSP_HEADER` & call `recover_stale_build_jobs()` in `lifespan`; keep `/graphify/workspace-preview` OUT of `_READ_ONLY_POST_ROUTES`; swap `vis-network` `<script>` to `/static/vendor/vis-network.min.js`, load `graph_builder.css`/`js`, add `#codeGraphTab` toolbar button & drawer; expose `window.PBGraphExplorer` with incremental `vis.DataSet` preview updates. |
| `P1-11` | `P1-VERIFY-A` | `test-engineer` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P1-10` | `tests/test_ges_ui_graph_builder.py` | Integration tests: full 10 ODC role + `client` RBAC matrix, cross-project `403`, `_READ_ONLY_POST_ROUTES` reader `403`, duplicate lock `409`, semaphore=2 w/ 4 jobs, safe cancel (no partial commit), crash recovery, SSE headers/`Last-Event-ID`/multi-subscriber/no `?token=`, preview snapshot cap `<=350` nodes & `<=500` edges, DLP log masking. |
| `P1-12` | `P1-VERIFY-B` | `test-engineer` | **AGY `gemini-4-helium` (`inherit`)** | `P1-09, P1-11` | `docs/reports/phase1_test_report.json` | Run **Gate 1** (`test_ges_workspace_guard.py`, `test_ges_ui_graph_builder.py`, dual SQLite+PG `018` check), **Gate 2** (`227+` existing regression tests), **Gate 3** Live Pilot `http://192.168.80.70:8090` (`hospital-suite`, `:8080` untouched) + Chrome Headless E2E (admin/pm/tech_lead live SSE build + dev/ba/qc hidden UI + zero `unpkg.com` + visual screenshots + ephemeral cleanup). |
| `P1-13` | `P1-AUDIT` / `p1_audit` | `code-reviewer` | **AGY `gemini-4-neon` (`pro`)** | `P1-12` | `docs/reviews/phase1_review_signoff.md` | 5-Axis Code Review of Phase 1 `git diff` against spec, plan, and `phase1_test_report.json`. |
| `P1-14` | `P1-AUDIT` / `p1_audit` | `security-auditor` | **AGY `gemini-4-carbon` (`pro`, Rule 1 🔒)** | `P1-12` | `docs/security/phase1_security_audit.md` | OWASP & `INV-WF-01..06,11,12` Security Audit (fail-closed root, symlink escape, RBAC bypass, DLP masking, SSE token leak, CSP). |

---

### 3.2 Phase 2 — Trụ cột B: Client Registry, Scoped Task Lease, DAG Engine & Windows `pb_runner` Web AE PoC

```mermaid
flowchart TD
    subgraph P2W1["P2-W1 (6 Parallel: 4 OpenCode $0 + Carbon + Helium)"]
        P201["P2-01: 019 SQL + pyproject.toml (OC $0)"]
        P202["P2-02: workflows/schema.py (OC $0)"]
        P203["P2-03: workflows/expression.py (OC $0)"]
        P204["P2-04: workflows/builtin_nodes.py (OC $0)"]
        P205["P2-05: workflows/lease.py (Carbon 🔒)"]
        P206["P2-06: RBAC workflow:* + db.py (Helium)"]
    end
    subgraph P2W2["P2-W2 (4 Parallel: 4 OpenCode $0)"]
        P207["P2-07: client_registry.py + artifacts.py (OC $0)"]
        P208["P2-08: dag_engine.py + store.py (OC $0)"]
        P209["P2-09: pb_runner core/transport (OC $0)"]
        P210["P2-10: pb_runner web_ae/url_guard/tray (OC $0)"]
    end
    subgraph P2W3["P2-W3 (2 Parallel: Neon + OpenCode $0)"]
        P211["P2-11: routes/workflows.py + api.py + nginx (Neon)"]
        P212["P2-12: test_wf_dag_engine + test_pb_runner_mock (OC $0)"]
    end
    subgraph P2V["P2-VERIFY (Gates 1-3)"]
        P213["P2-13: tests/test_wf_security.py (Carbon 🔒)"]
        P214["P2-14: pytest + Regression + Live WS/Win Runner PoC (Helium)"]
    end
    subgraph P2A["P2-AUDIT (Gate 4 Parallel)"]
        P215["P2-15: 5-Axis Code Review (Neon)"]
        P216["P2-16: OWASP/Lease/SSRF Audit (Carbon 🔒)"]
    end
    P201 & P202 & P205 --> P207
    P201 & P202 & P203 & P204 & P205 --> P208
    P202 --> P209 & P210
    P206 & P207 & P208 --> P211
    P207 & P208 & P209 & P210 --> P212
    P211 --> P213
    P211 & P212 & P213 --> P214
    P214 --> P215 & P216
```

| Task ID | Wave / Group | Persona | Channel & Model | `depends_on` | Strictly Disjoint Target Files | Deliverable / Key Scope |
|---|---|---|---|---|---|---|
| `P2-01` | `P2-W1` / `p2_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/migrations/019_dynamic_workflows.sql`, `pyproject.toml` | Dual-dialect ANSI DDL for 9 workflow tables + `workflow_enrollment_tokens` + `workflow_session_secrets` (Spec §3.2.7); add `jsonschema>=4.21` and `websockets>=12.0` to server deps (NO `playwright` on Ubuntu server). |
| `P2-02` | `P2-W1` / `p2_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/workflows/__init__.py`, `src/projectbrain/workflows/schema.py` | Capability Descriptor Draft 2020-12 validator (reject remote `$ref`, `>64 KiB`, depth `>10`, bad `capability_id`), Kahn topo sort DAG validator (`<=100` nodes, `<=250` edges, cycle `400`), step input validator, built-in node schemas. |
| `P2-03` | `P2-W1` / `p2_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/workflows/expression.py` | Hand-written recursive-descent non-`eval` `{{...}}` template & condition resolver; allowlist namespaces (`trigger.input.*`, `steps.<id>.output.*`, `steps.<id>.status`, `meta.*`), block dunder/`__proto__`/`constructor`, depth `<=8`, len `<=512`, ops `<=64`, zero regex backtracking. |
| `P2-04` | `P2-W1` / `p2_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/workflows/builtin_nodes.py` | `server.graphify.build_source` (calls `build_runner.run_graph_build_job_internal`), `server.kb.hybrid_query`, `server.ai.summarize` (nonce prompt-injection boundary + `security_guards` strips), `server.doc.ingest` (`ingest_document_versioned`), logic node specs. |
| `P2-05` | `P2-W1` / `p2_w1` | `builder` | **AGY `gemini-4-carbon` (`pro`, Rule 1 🔒)** | — | `src/projectbrain/workflows/lease.py` | Enrollment tokens, `pb_cli_*` SHA-256 + `compare_digest`, HMAC-SHA256 `pblease.v1.*` mint/verify, atomic single-use `consume_task_lease_atomic()`, CIDR allowlist matcher, URL prefix & anti-SSRF/IMDS validator (`INV-WF-08`), client/run lease revocation, append-only `append_audit_log()` (`INV-WF-11`). |
| `P2-06` | `P2-W1` / `p2_w1` | `builder` | **AGY `gemini-4-helium` (`inherit`)** | — | `src/projectbrain/gateway/role_catalog.py`, `src/projectbrain/gateway/default_roles_seed.json`, `src/projectbrain/core/db.py` | Add `workflow_automation` group + `workflow:design`, `workflow:run`, `workflow:manage_clients`, `workflow:approve_high_risk` (exact matrix §2.5); register all `019` tables in `_MASTER_ONLY_TABLES`. |
| `P2-07` | `P2-W2` / `p2_w2` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P2-01, P2-02, P2-05` | `src/projectbrain/workflows/client_registry.py`, `src/projectbrain/workflows/artifacts.py` | Client enrollment/register (`pending_approval`), approve/revoke (`validate_pm_target_scope`), WS live hub + 20s/60s heartbeat + `control.kill` `<2s` fanout, HTTP Long-Poll queue fallback, pause toggle sync; artifact upload magic-byte validator (PNG/JPEG/WEBP/JSON/TXT, max 5 MiB, reject SVG/HTML) + `resolve_project_jailed_path`. |
| `P2-08` | `P2-W2` / `p2_w2` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P2-01, P2-02, P2-03, P2-04, P2-05` | `src/projectbrain/workflows/dag_engine.py`, `src/projectbrain/workflows/store.py` | Definition/version/run persistence; DAG executor (fan-out `<=16`, `all|any` join, retry policy blocking auto-retry on `high`-risk non-idempotent steps), `waiting_approval` gate + optional Two-Person check, bidirectional DLP (`dlp.py`) + prompt-injection stripping, SSE event bus w/ ring buffer + `Last-Event-ID`, kill `<2s`, startup stale-run recovery. |
| `P2-09` | `P2-W2` / `p2_w2` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P2-02` | `pb_runner/__init__.py`, `pb_runner/config.py`, `pb_runner/transport.py`, `pb_runner/runner.py` | Isolated outbound-only Windows runner package (zero inbound ports): WS primary (`Authorization` header / 5s auth frame, never `?token=`), HTTP Long-Poll fallback, heartbeat, pause/stop toggle, `control.kill` `<500ms` local abort, capability announcement. |
| `P2-10` | `P2-W2` / `p2_w2` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P2-02` | `pb_runner/url_guard.py`, `pb_runner/web_ae_executor.py`, `pb_runner/tray.py`, `pb_runner/requirements-win.txt`, `pb_runner/README-windows.md` | Playwright Web AE executor: `dedicated_automation_profile` (`%LOCALAPPDATA%\PB-Chrome-Profile` w/ lock detection returning `chrome_profile_locked`, never killing Chrome!), loopback-only `cdp_attach_localhost`, `page.route()` URL prefix + redirect abort (`url_blocked_by_lease`), screenshot capture, pause/stop System Tray, `project_session_config` placeholder (`400 feature_not_enabled`). |
| `P2-11` | `P2-W3` / `p2_w3` | `builder` | **AGY `gemini-4-neon` (`pro`)** | `P2-06, P2-07, P2-08` | `src/projectbrain/server/routes/workflows.py`, `src/projectbrain/server/api.py`, `deploy/ges/nginx-ges.conf` | Full Phase 2 REST/SSE router (`/workflows/*`, direct `_require_capability(..., require_auth=True)` + `is_project_allowed` + `validate_pm_target_scope`, artifact `nosniff`/`attachment`); pure-ASGI WS route `/ws/clients/connect` (5s auth, CIDR check, no `?token=`); add `"/workflows"` to `_PROTECTED_REST_PREFIXES` & `_PROJECT_SCOPED_PREFIXES`, lifespan recovery; add Nginx `/workflows/` SSE & `= /ws/clients/connect` WS upgrade blocks with full header strip. |
| `P2-12` | `P2-W3` / `p2_w3` | `test-engineer` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P2-07, P2-08, P2-09, P2-10` | `tests/test_wf_dag_engine.py`, `tests/test_pb_runner_mock.py` | Unit tests for schema validation, Kahn topo/cycle detection, non-`eval` expressions, fan-out/join/retry, unified `server.graphify.build_source` node, and Linux Mock Runner CI (WS handshake, 5s auth timeout, Long-Poll fallback, heartbeat timeout, pause toggle, `chrome_profile_locked`, artifact limits). |
| `P2-13` | `P2-VERIFY-A` | `test-engineer` | **AGY `gemini-4-carbon` (`pro`, Rule 1 🔒)** | `P2-11` | `tests/test_wf_security.py` | Adversarial Security Tests: HMAC tamper/wrong client/wrong cap/expiry, 10-thread `/ack` replay race (exactly 1× `200`, 9× `403`), expression fuzzing (`__class__`, `__proto__`, depth `>8`, len `>512`, ReDoS), bidirectional DLP block, prompt-injection & image exfil stripping, Kill Switch SLA `<=2000ms`, URL prefix/redirect/IMDS SSRF block, cross-project PM `403`, `client` `portal:only` `403`, SVG/spoofed magic-byte reject. |
| `P2-14` | `P2-VERIFY-B` | `test-engineer` | **AGY `gemini-4-helium` (`inherit`)** | `P2-11, P2-12, P2-13` | `docs/reports/phase2_test_report.json` | Run **Gate 1** (Phase 2 pytest + dual SQLite/PG `019`), **Gate 2** (`227+` + Phase 1 regression), **Gate 3** Live Pilot `http://192.168.80.70:8090` (WS/Long-Poll + mock & real Windows 10/11 `pb_runner` Web AE PoC + locked-profile check + cleanup). |
| `P2-15` | `P2-AUDIT` / `p2_audit` | `code-reviewer` | **AGY `gemini-4-neon` (`pro`)** | `P2-14` | `docs/reviews/phase2_review_signoff.md` | 5-Axis Code Review of Phase 2 `git diff`. |
| `P2-16` | `P2-AUDIT` / `p2_audit` | `security-auditor` | **AGY `gemini-4-carbon` (`pro`, Rule 1 🔒)** | `P2-14` | `docs/security/phase2_security_audit.md` | Deep Security Audit verifying `INV-WF-05..11` (Lease crypto, WS auth, Kill Switch `<2s`, SSRF, DLP, immutable audit, Chrome profile safety). |

---

### 3.3 Phase 3 — Air-Gap Visual Drag-and-Drop Workflow Studio (`/app/workflows`)

```mermaid
flowchart TD
    subgraph P3W1["P3-W1 (5 Parallel: 4 OpenCode $0 + 1 AGY Helium)"]
        P301["P3-01: workflow_canvas.js (OC $0)"]
        P302["P3-02: workflow_inspector.js (OC $0)"]
        P303["P3-03: workflow_studio.js (OC $0)"]
        P304["P3-04: workflow_studio.css (OC $0)"]
        P305["P3-05: Air-gap offline icon/font CSS (Helium)"]
    end
    subgraph P3W2["P3-W2 (Integration + Zero-CDN CSP)"]
        P306["P3-06: app.js + persona_nav.js + index.html + api.py (Neon)"]
    end
    subgraph P3V["P3-VERIFY (Gates 1-3)"]
        P307["P3-07: test_wf_studio_airgap.py (OC $0)"]
        P308["P3-08: pytest + Regression + Air-Gap Chrome E2E (Helium)"]
    end
    subgraph P3A["P3-AUDIT (Gate 4 Parallel)"]
        P309["P3-09: 5-Axis Code Review (Neon)"]
        P310["P3-10: Air-Gap/CSP/XSS Security Audit (Carbon 🔒)"]
    end
    P301 & P302 & P303 & P304 & P305 --> P306
    P306 --> P307
    P307 --> P308
    P308 --> P309 & P310
```

| Task ID | Wave / Group | Persona | Channel & Model | `depends_on` | Strictly Disjoint Target Files | Deliverable / Key Scope |
|---|---|---|---|---|---|---|
| `P3-01` | `P3-W1` / `p3_w1` | `ui-builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/server/static/modules/workflow_canvas.js` | Zero-CDN SVG bezier edges + draggable DOM nodes (Pointer Events), pan/zoom transform, undo/redo stack, connect/delete ports, live status rings (`pending`, `waiting_approval`, `leased`, `running`, `done`, `failed`, `killed`, `skipped`), smooth `<=100` nodes. |
| `P3-02` | `P3-W1` / `p3_w1` | `ui-builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/server/static/modules/workflow_inspector.js` | JSON Schema-driven form generator (string, enum, bool, number min/max, URL prefix hint, nested `actions` builder for `web_ae.open_and_execute`), upstream-only `{{trigger.input.*}}` / `{{steps.<upstream>.output.*}}` autocomplete, `textContent`/`DOMPurify.sanitize()`. |
| `P3-03` | `P3-W1` / `p3_w1` | `ui-builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/server/static/modules/workflow_studio.js` | Dynamic Node Palette (`GET /workflows/capabilities` w/ Online/Paused/Offline + risk badges), per-project Templates & clone, immutable Version diff & rollback-by-republish, Live Run Monitor (`fetch()`+`ReadableStream` SSE + `Last-Event-ID`), Kill Run, authenticated Blob URL screenshot preview. |
| `P3-04` | `P3-W1` / `p3_w1` | `ui-builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/server/static/modules/workflow_studio.css` | Isolated responsive CSS module for palette/canvas/inspector/monitor, dark & light tokens, pulse states, zero horizontal overflow `<=1280px`. |
| `P3-05` | `P3-W1` / `p3_w1` | `builder` | **AGY `gemini-4-helium` (`inherit`)** | — | `src/projectbrain/server/static/vendor/airgap-icons.css`, `src/projectbrain/server/static/vendor/fonts/README.md` | Localize offline fallback icon sprites / system font stack definitions so zero external font or FontAwesome CDN requests occur in `dedicated_project` mode. |
| `P3-06` | `P3-W2` / `p3_w2` | `builder` | **AGY `gemini-4-neon` (`pro`)** | `P3-01..P3-05` | `src/projectbrain/server/static/app.js`, `src/projectbrain/server/static/modules/persona_nav.js`, `src/projectbrain/server/static/index.html`, `src/projectbrain/server/api.py` | Mount `/app/workflows` route (`modulePath: './modules/workflow_studio.js'`); add `#btnTabWorkflows` for `admin`, `pm`, `tech_lead`, `ba`, `qc` (hidden for `dev*`/`trainee`/`auditor`/`client`); add `#workflowStudioTab` + link `workflow_studio.css` & `airgap-icons.css`; remove CDN Google Fonts/FA & inline `<script>` (`L7–9` → external static module); enforce Zero-CDN CSP in `dedicated_project` (`img-src 'self' data: blob:; connect-src 'self' ws: wss:;`). |
| `P3-07` | `P3-VERIFY-A` | `test-engineer` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P3-06` | `tests/test_wf_studio_airgap.py` | Static scan asserting zero external CDN URLs in `/app/workflows` & `dedicated_project` HTML/JS/CSS, CSP header strictness tests, RBAC `dev_fe`/`client` `403`, template/version/diff API tests. |
| `P3-08` | `P3-VERIFY-B` | `test-engineer` | **AGY `gemini-4-helium` (`inherit`)** | `P3-07` | `docs/reports/phase3_test_report.json` | **Gate 1** (`test_wf_studio_airgap.py`), **Gate 2** (`227+` + P1 + P2 regression), **Gate 3** Air-Gap Chrome E2E on `http://192.168.80.70:8090/app/workflows` (block all non-LAN hosts → `0` failed external requests, `0` CSP violations, drag-drop DAG, dynamic palette, Inspector form, SSE live monitor, Blob URL screenshot, dark/light screenshots, zero overflow). |
| `P3-09` | `P3-AUDIT` / `p3_audit` | `code-reviewer` | **AGY `gemini-4-neon` (`pro`)** | `P3-08` | `docs/reviews/phase3_review_signoff.md` | 5-Axis Code Review of Phase 3 `git diff`. |
| `P3-10` | `P3-AUDIT` / `p3_audit` | `security-auditor` | **AGY `gemini-4-carbon` (`pro`, Rule 1 🔒)** | `P3-08` | `docs/security/phase3_security_audit.md` | Deep Security Audit for `INV-WF-10,11,12` (XSS/DOMPurify, CSP, Zero-CDN, Blob URL token safety, backend RBAC parity). |

---

### 3.4 Phase 4 — Enterprise ODC Governance, CodeVista Adapter, MCP Tools & M8 v2 Self-Learning Loop

```mermaid
flowchart TD
    subgraph P4W1["P4-W1 (5 Parallel: 2 OpenCode $0 + Carbon + 2 Helium)"]
        P401["P4-01: workflow_approvals.js (OC $0)"]
        P402["P4-02: CodeVista adapter + cap (OC $0)"]
        P403["P4-03: session_vault.py pbenc:v1 (Carbon 🔒)"]
        P404["P4-04: MCP tools + role_catalog (Helium)"]
        P405["P4-05: mistake_consolidator hook (Helium)"]
    end
    subgraph P4W2["P4-W2 (2 Parallel: Neon + Helium)"]
        P406["P4-06: workflows.py + dag_engine.py + api.py (Neon)"]
        P407["P4-07: workflow_studio.js mount approvals (Helium)"]
    end
    subgraph P4V["P4-VERIFY (Gates 1-3)"]
        P408["P4-08: test_wf_phase4_enterprise.py (OC $0)"]
        P409["P4-09: Full Suite + Live Pilot E2E (Helium)"]
    end
    subgraph P4A["P4-AUDIT + DOCS"]
        P410["P4-10: 5-Axis Code Review (Neon)"]
        P411["P4-11: Final E2E Security Audit (Carbon 🔒)"]
        P412["P4-12: Operator Runbook & Win Rollout (OC $0)"]
    end
    P402 & P403 & P404 & P405 --> P406
    P401 --> P407
    P406 & P407 --> P408
    P408 --> P409
    P409 --> P410 & P411
    P410 & P411 --> P412
```

| Task ID | Wave / Group | Persona | Channel & Model | `depends_on` | Strictly Disjoint Target Files | Deliverable / Key Scope |
|---|---|---|---|---|---|---|
| `P4-01` | `P4-W1` / `p4_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `src/projectbrain/server/static/modules/workflow_approvals.js` | Approval Inbox UI (`/app/workflows?view=approvals`), DLP-masked `target_url`/actions preview, Approve/Reject modal (mandatory Reject note), bell notification badge hook. |
| `P4-02` | `P4-W1` / `p4_w1` | `builder` | **OpenCode `lan/qwen4-coding` (`$0`)** | — | `pb_runner/codevista_adapter.py`, `src/projectbrain/workflows/codevista_capability.py` | Standardized `codevista.ide_task` / `codevista.open_and_query` schema & client handler requiring explicit local dev confirmation before executing IDE actions. |
| `P4-03` | `P4-W1` / `p4_w1` | `builder` | **AGY `gemini-4-carbon` (`pro`, Rule 1 🔒)** | — | `src/projectbrain/workflows/session_vault.py` | Optional `project_session_config` vault gated by `PB_WF_ENABLE_SESSION_VAULT=true`; encrypts using `encrypt_secret()` (`pbenc:v1:`), zero plaintext disk/REST list/get exposure, RAM-only decrypt helper, audit trail on read/write. |
| `P4-04` | `P4-W1` / `p4_w1` | `builder` | **AGY `gemini-4-helium` (`inherit`)** | — | `src/projectbrain/gateway/role_catalog.py`, `src/projectbrain/gateway/default_roles_seed.json`, `src/projectbrain/ai/mcp.py` | Register `projectbrain_trigger_workflow` (`write`) & `projectbrain_get_workflow_run` (`read`) in `MCP_TOOL_CATALOG` & seed defaults (`auditor="__none__"`, `client` denied, `dev*` read-only); wire thin handlers in `mcp.py` invoking `dag_engine` under same RBAC & high-risk gate. |
| `P4-05` | `P4-W1` / `p4_w1` | `builder` | **AGY `gemini-4-helium` (`inherit`)** | — | `src/projectbrain/graphify_engine/mistake_consolidator.py` | Add `"workflow_engine"` to `VALID_SIGNAL_SOURCES` & `"workflow_failure"` to `ALLOWED_REPORT_KINDS`; add `ingest_workflow_mistake_report(...)` forcing `source_surface="workflow_engine"`, `claim_type="verified_fact"`, `visibility="internal"`, DLP-masked & echo-stripped. |
| `P4-06` | `P4-W2` / `p4_w2` | `builder` | **AGY `gemini-4-neon` (`pro`)** | `P4-02, P4-03, P4-04, P4-05` | `src/projectbrain/server/routes/workflows.py`, `src/projectbrain/workflows/dag_engine.py`, `src/projectbrain/server/api.py` | Wire `GET /workflows/approvals`, `POST /workflows/approvals/{approval_id}/decide`, gated session-vault endpoints, `>= 3` failures in `24h` (excluding `cancelled`/`killed`) → `ingest_workflow_mistake_report()`, and dedicated `workflow_artifact_purge_loop()` task in `api.py` lifespan. |
| `P4-07` | `P4-W2` / `p4_w2` | `builder` | **AGY `gemini-4-helium` (`inherit`)** | `P4-01` | `src/projectbrain/server/static/modules/workflow_studio.js` | Mount `workflow_approvals.js` sub-view (`?view=approvals`) and refresh bell notification count. |
| `P4-08` | `P4-VERIFY-A` | `test-engineer` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P4-06, P4-07` | `tests/test_wf_phase4_enterprise.py` | Tests for Approval Inbox, Two-Person Gate toggle, Session Vault `pbenc:v1:` roundtrip & zero REST leak, CodeVista local confirm gate, MCP RBAC (`qc` trigger, `dev_fe` read-only, `auditor` `__none__`), artifact retention purge, and `3` failures/24h → M8 v2 Living Pitfalls update. |
| `P4-09` | `P4-VERIFY-B` | `test-engineer` | **AGY `gemini-4-helium` (`inherit`)** | `P4-08` | `docs/reports/phase4_test_report.json` | **Gate 1** (`test_wf_phase4_enterprise.py`), **Gate 2** (full repo suite: `227+` + Phases 1–4), **Gate 3** Live Pilot Chrome E2E (`/app/workflows?view=approvals`, MCP trigger → Approval Gate → resume, Living Pitfalls page update, `:8080` untouched, cleanup). |
| `P4-10` | `P4-AUDIT` / `p4_audit` | `code-reviewer` | **AGY `gemini-4-neon` (`pro`)** | `P4-09` | `docs/reviews/phase4_review_signoff.md` | 5-Axis Code Review of Phase 4 `git diff`. |
| `P4-11` | `P4-AUDIT` / `p4_audit` | `security-auditor` | **AGY `gemini-4-carbon` (`pro`, Rule 1 🔒)** | `P4-09` | `docs/security/phase4_security_audit.md` | Final End-to-End Enterprise Security Audit (`INV-WF-01..12` + Session Vault + Two-Person Gate + CodeVista confirm + MCP RBAC + M8 v2 anti-poisoning). |
| `P4-12` | `P4-DOCS` | `doc-generator` | **OpenCode `lan/qwen4-coding` (`$0`)** | `P4-10, P4-11` | `docs/runbooks/ges-live-graph-and-workflows.md` | Operator deployment runbook (`PB_SERVER_MODE=dedicated_project`, Nginx reload, TLS/CA notes, Windows `pb_runner` install, troubleshooting, Kill Switch SOP). |

---

## 4. Orchestrator Dispatch Commands & 3-Stage Circuit Breaker Policy

### 4.1 `HYBRID_OPENCODE` Dispatch Commands
- **Pre-flight** (Turn 1):
  ```bash
  python3 ~/.gemini/tools/orchestrator/client.py preflight --workspace /home/andrew/Documents/local-device/Project-Brain
  ```
- **Channel C — OpenCode `$0.00` Local Build Priority** (max 4 concurrent workers, **omit `--reasoning-effort`**, strictly disjoint files, `< 58k` context):
  ```bash
  python3 ~/.gemini/tools/orchestrator/client.py opencode-dispatch \
    --task P1-02 --agent builder --model lan/qwen4-coding \
    --workspace /home/andrew/Documents/local-device/Project-Brain \
    --sync --prompt "<SCOPED_PROMPT_WITH_SPEC_POINTER_AND_INTERFACE_CONTRACT>"
  ```
  *Automatic 1-shot failover if LAN server busy/unreachable*: `opencode-go/deepseek-v4.1-flash` (or `opencode-go/gpt-5.6-luna` during DeepSeek UTC peak Mon–Fri 01:00–04:00 & 06:00–10:00 UTC).
- **Channel B — AGY Subagents** (launched concurrently in the same turn via `invoke_subagent`):
  - Bounded edits / existing medium-large files (`<= 3` files) / live E2E runners → `Model="inherit"` (`gemini-4-helium`).
  - Multi-file integration (`app.js`, `index.html`, `api.py`, `graphify.py`, `workflows.py`) & 5-Axis Reviews → `Model="pro"` (`gemini-4-neon`).
  - Rule 1 Security-Critical tasks (`P1-14`, `P2-05`, `P2-13`, `P2-16`, `P3-10`, `P4-03`, `P4-11`) → `Model="pro"` locked to **`gemini-4-carbon` (`high`)** — NEVER OpenCode.
- **Telemetry Sync**: Update every task at `25%`, `50%`, `100%` via `~/.gemini/tools/orchestrator/client.py update` and update checkboxes in [ges-live-graph-and-workflows.todo.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-live-graph-and-workflows.todo.md) after Gate 4 passes.

### 4.2 3-Stage Circuit Breaker Policy (Rule 2 — AGY API Exclusive on Retries)
Any task failure, broken test gate, or interface mismatch exits OpenCode immediately and escalates exclusively on AGY API:

| Retry Stage | `retry_count` | Assigned Model & Effort | Trigger & Required Action |
|---|---:|---|---|
| **Stage 1** | `1` | **AGY `gemini-4-helium` (`inherit`, `xhigh`)** | Transient test/syntax/import failure or LAN failover exhaustion. Fix root cause inside original disjoint file scope; re-run targeted pytest. |
| **Stage 2** | `2` | **AGY `gemini-4-neon` (`pro`, `high`)** | Repeated failure, cross-module contract drift, or flaky concurrency/SSE race. Perform isolated root-cause analysis and patch both sides cleanly. |
| **Stage 3** | `>= 3` | **AGY `gemini-4-carbon` (`pro`, `high`)** | Persistent failure, security invariant violation (`INV-WF-*`), or architectural conflict. Full adversarial audit; halt Phase progression until resolved and signed off. |

---

## 5. Mandatory 4-Gate Testing & Sign-Off Protocol

No Phase may advance until **all 4 Gates pass 100%** and the Phase row in [ges-live-graph-and-workflows.todo.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-live-graph-and-workflows.todo.md) is flipped to `DONE`.

### Gate 1 — Automated Unit + Integration + Adversarial Security Tests (`pytest`)
```bash
cd /home/andrew/Documents/local-device/Project-Brain
# Phase 1:
.venv/bin/pytest -v tests/test_ges_workspace_guard.py tests/test_ges_ui_graph_builder.py
# Phase 2:
.venv/bin/pytest -v tests/test_wf_dag_engine.py tests/test_pb_runner_mock.py tests/test_wf_security.py
# Phase 3:
.venv/bin/pytest -v tests/test_wf_studio_airgap.py
# Phase 4:
.venv/bin/pytest -v tests/test_wf_phase4_enterprise.py
```
**Dual-Dialect Migration Check**: Migrations `018` and `019` MUST apply idempotently (run twice cleanly) on both SQLite 3 and PostgreSQL 16 (verify `projectbrain_ges` test schema — NEVER touch `:8080` DB `projectbrain`).

**Mandatory Security Assertion Checklist**:
- `INV-WF-01`: Empty/invalid `PB_PROJECT_WORKSPACE_ROOT` → `503 workspace_root_unconfigured`.
- `INV-WF-02`: `../`, `..\\`, `\x00`, CRLF, Windows drive prefix, sibling prefix confusion → `400`.
- `INV-WF-03`: Symlink dir escape → `400 symlink_escape_blocked`; symlink file skipped & counted (`skipped_symlinks`).
- `INV-WF-04`: `.env*`, `*.key`, `*.pem`, `id_rsa*`, `node_modules`, `bin`, `obj` hidden; secrets masked in SSE logs.
- `INV-WF-05`: Full 10 ODC roles + `client` `403` matrix; `/graphify/workspace-preview` NOT in `_READ_ONLY_POST_ROUTES`.
- `INV-WF-06`: Cross-`project_id` read/write/SSE/artifact/approval → `403`.
- `INV-WF-07`: HMAC tamper/wrong client/wrong cap/expiry → `403`; 10-thread `/ack` replay race → **1× `200` / 9× `403`**.
- `INV-WF-08`: Wildcard/userinfo/IMDS/non-http(s)/redirect out of allowlist → blocked (`url_blocked_by_lease`).
- `INV-WF-09`: Kill Switch API → WS `control.kill` + callback `403` in `<= 2000ms` (LAN target `< 300ms`).
- `INV-WF-10`: `__class__`, `__proto__`, `eval`, depth `>8`, len `>512`, ReDoS → `400 unsafe_expression`.
- `INV-WF-11`: Bidirectional DLP `BLOCKING_SECRET_RULES` + prompt-injection delimiter & external markdown image stripping + append-only `workflow_audit_logs`.
- `INV-WF-12`: Zero external CDN requests + zero CSP violations on `/app/workflows` (`dedicated_project`) and zero `unpkg.com` on `/app/graph/explorer`.

### Gate 2 — Regression Guard (`227+` Existing Tests)
```bash
cd /home/andrew/Documents/local-device/Project-Brain
.venv/bin/pytest -q tests/test_ges_*.py tests/test_m8_v2_*.py
# Expected: 227+ passed, 0 failed (plus all previously passed Phase tests).
```

### Gate 3 — Live Service + Chrome Headless E2E Verification
- **Target**: `http://192.168.80.70:8090` (`hospital-suite` workspace; **`:8080` strictly untouched**).
- **Safety Rules**:
  - Verify `nginx -t` before any Nginx reload; back up `.env.ges` before adding new keys.
  - Use ephemeral QA project/source/workflow IDs (e.g., `qa-eph-*`) and clean up completely (`clean: true`) after verification.
  - Inspect console errors (`0`), HTTP `>=400` unexpected calls (`0`), horizontal overflow at `1440px` & `1280px` (`0`), dark/light mode screenshots, and Windows Chrome profile lock safety (never kill user Chrome!).
- **Phase-Specific E2E Checks**:
  - **P1**: `admin`/`pm`/`tech_lead` browse → Dry-Run → Build → live SSE 5-step stepper + progressive `vis.Network` → auto Full Graph + Document Hub split; `developer`/`ba`/`qc` read-only hidden controls; zero `unpkg.com`.
  - **P2**: Outbound WS + Long-Poll fallback + real Windows 10/11 `pb_runner` Web AE PoC + `chrome_profile_locked` check + Kill Switch timing log.
  - **P3**: Network-intercepted air-gap mode (block all non-LAN hosts) → `0` failed requests, `0` CSP violations; drag-drop DAG, live palette toggle, JSON-Schema Inspector, SSE Live Run Monitor, authenticated Blob URL screenshot.
  - **P4**: Approval Inbox Approve/Reject + Two-Person behavior (per clarified policy), MCP trigger → approval gate, `3` failures/24h → M8 v2 Living Project Pitfalls page updated.

### Gate 4 — 5-Axis Code Review + Rule 1 Carbon Security Audit
- Parallel outputs per phase:
  - `docs/reviews/phase<N>_review_signoff.md` (`AGY gemini-4-neon`, 5-axis: correctness, architecture/disjointness, performance, maintainability, test coverage)
  - `docs/security/phase<N>_security_audit.md` (`AGY gemini-4-carbon`, OWASP + `INV-WF-*` compliance, zero open Critical/High findings)
- Any Critical/High finding triggers a targeted fix + re-run of Gates 1–3 before marking the Phase `DONE`.
