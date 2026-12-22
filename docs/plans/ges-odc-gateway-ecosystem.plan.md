# Implementation Plan & Disjoint-File Task DAG: GES ODC Local AI Gateway & Hierarchical IAM Ecosystem

> **Plan ID**: `PLAN-GES-GATEWAY`
> **Target Branch**: `develop-ges` (Project-Brain)
> **Status**: `READY FOR STAGE 3 BUILD (workflow-build)`
> **Condition Precedent**: [`SPEC-GES-GATEWAY` v1.0](../specs/ges-odc-gateway-ecosystem.spec.md)
> **Scout Report**: `~/.gemini/docs/reports/opencode_worker/oc-20261220-084047-e73c33.md` (router mounting, SQLite/PG compatibility, SPA registration, client-kit conventions)
> **Deployment Mode**: **Option A** — parallel instance on Ubuntu `192.168.80.70:8090`, Master DB `projectbrain_ges` on the existing PostgreSQL 16 cluster, SQLite parity for automated tests
> **Artifact Path**: `docs/plans/ges-odc-gateway-ecosystem.plan.md`

---

## 0. Grounding Findings That Shape This Plan

Verified against the live `develop-ges` working tree on 2026-12-20 (spec is untracked; no `gateway/` package exists yet; migrations run `001`–`015`).

| # | Finding (file:line) | Consequence for the plan |
| :--- | :--- | :--- |
| F-1 | `core/db.py:1560` — `transaction()` only returns `db.conn`; the PostgreSQL connection is opened with `autocommit=True` (`core/db.py:402-406`). | The spec's "single DB commit, all-or-nothing" offboarding (INV-05) and atomic refresh rotation (INV-07) cannot rely on `db.transaction()`. A new `gateway/db_tx.py` provides `atomic_txn()` (`BEGIN IMMEDIATE` + process lock on SQLite, `BEGIN`/`COMMIT`/`ROLLBACK` on PostgreSQL) and `select_for_update()`. |
| F-2 | `core/tenant_manager.py:146-162` hard-codes `pb_proj_` in `sanitize_project_db_name()`; `tests/test_multi_db_and_branch_schema.py:181,199` assert the `pb_proj_` prefix. | `PB_PROJECT_DB_PREFIX` must default to `pb_proj_` so the existing assertions stay green; only the `:8090` instance sets `pb_ges_proj_`. |
| F-3 | `server/api.py:1397` adds `_McpAsgiMiddleware` after the `BaseHTTPMiddleware` layers, so it is *outside* `rest_auth_middleware`; `CORSMiddleware` (line 1402) is outermost. | `_GatewayAsgiMiddleware` must be added immediately after line 1397 so `/v1/*` never enters `rest_auth_middleware`. It then owns its own security and SSE headers. |
| F-4 | `rest_auth_middleware` exemptions at `api.py:1114-1139`; `add_security_headers` uses `setdefault` (spec Section 0). | `/oauth/*` and `/device*` are added to the exemption block, and `add_security_headers` skips those paths so the nonce CSP is not weakened. |
| F-5 | `_V31_OPTIONAL_ROUTER_SPECS` + `_include_optional_v31_routers()` (`api.py:219-226`, `259-310`) mount routers by try-import and skip silently when the module is absent. | `api.py` is wired once in Wave 2 (GES-25) and pre-registers `onboarding_hub` as optional. Wave 3 then adds the module without touching `api.py` again. |
| F-6 | `auth.py:1082` already rejects any `status != "active"` unless `allow_suspended=True`; four callers pass `allow_suspended=True` (lines 1108, 1231, 1553, 1884) and `login` checks only `suspended` (line 1666). | A `disabled` account is already rejected on most paths. GES-12 adds explicit `disabled` branches to the four `allow_suspended` callers and to `login`. |
| F-7 | `auth.py:419-423` `_execute_rowcount()`; `auth.py:530-538` shows the dual-dialect `ADD COLUMN` pattern. | Reused as the pattern for `gateway/db_tx.py` and `ensure_gateway_schema()`. |
| F-8 | `core/config.py:7-8` calls `load_dotenv(<repo>/.env)` at import time without `override=True`. | A systemd `EnvironmentFile=.env.ges` wins over any repo `.env`. The deployment guide warns against shipping a `.env` in `/opt/projectbrain-ges`. |
| F-9 | `api.py` has no module-level `app`; the documented serve form is `uvicorn projectbrain.server.api:create_app --factory`. | The systemd unit uses `--factory --workers 1` (spec INV-09 requires a single event loop for exact queue and limiter state). |
| F-10 | `python3` on this workstation has neither `pytest` nor `httpx` installed; the repo commits no virtualenv. | A Wave 0 pre-flight gate provisions the test interpreter before any builder starts. |

---

## 1. System Topology & Module Boundaries

### 1.1 Runtime Topology (Option A)

```mermaid
flowchart TB
    subgraph Clients["ODC LAN Clients"]
        CV["CodeVista (code-ges-gen)\nCLI / VS Code VSIX / Desktop"]
        WEB["Browser Workbench\nadmin · pm · tech_lead · ba · developer · qc · trainee · auditor"]
    end

    subgraph Ubuntu["Ubuntu 192.168.80.70"]
        NG["Nginx :8090 (optional TLS, buffering off on SSE routes)"]
        subgraph PB["Project-Brain GES instance (develop-ges)"]
            ASGI["_GatewayAsgiMiddleware (pure ASGI)\n/v1/models · /v1/chat/completions · /v1/embeddings"]
            OAUTH["oauth_broker.py\n/oauth/* · /device*"]
            PMT["pm_team.py /pm/team/*"]
            ADM["admin_gateway.py /admin/gateway/* · /audit/*"]
            ONB["onboarding_hub.py /pm/projects/{id}/onboarding-kit · /handover-pack"]
            SPA["SPA: admin_gateway_console · pm_team_workbench · audit_console · onboarding_hub"]
            CORE["gateway/: config · validators · dlp · presets · schema · db_tx\noffboarding · oauth_service · upstream_pool · quota · proxy · onboarding"]
        end
        LEGACY["Existing instance :8080 (untouched)"]
        PG[("projectbrain-postgres 127.0.0.1:5432\nMaster: projectbrain_ges · Tenants: pb_ges_proj_*")]
    end

    LMS[("Mac Mini M5 Pro · LM Studio :1234/v1\npf: allow TCP 1234 from 192.168.80.70 only")]

    CV -->|"Bearer pb_gw_* · /oauth · /v1 · /mcp-http"| NG
    WEB -->|"pb_sess_* REST + SSE"| NG
    NG --> PB
    ASGI & OAUTH & PMT & ADM & ONB --> CORE
    CORE --> PG
    LEGACY --> PG
    CORE -->|"httpx follow_redirects=False, trust_env=False"| LMS
```

### 1.2 Package & Module Map

| Layer | Module | Status | Responsibility | Spec |
| :--- | :--- | :--- | :--- | :--- |
| Core | `src/projectbrain/core/db.py` | modify | Append 11 gateway tables to `_MASTER_ONLY_TABLES`. | §4.1 |
| Core | `src/projectbrain/core/tenant_manager.py` | modify | `PB_PROJECT_DB_PREFIX` in `sanitize_project_db_name()`. | T-15 |
| Core | `src/projectbrain/core/config.py` | modify | New `PB_ODC_*`, `PB_GATEWAY_*`, `PB_OAUTH_*` env fields. | §3.6 |
| Migration | `src/projectbrain/migrations/016_ges_odc_gateway_ecosystem.sql` | new | 11 Master-only tables, ANSI dual-dialect DDL. | §4.2 |
| Gateway | `src/projectbrain/gateway/__init__.py` | new | Package marker, lazy exports. | — |
| Gateway | `src/projectbrain/gateway/db_tx.py` | new | `atomic_txn()`, `select_for_update()`, `execute_rowcount()`. | F-1 |
| Gateway | `src/projectbrain/gateway/schema.py` | new | `ensure_gateway_schema()`, `mcp_accounts` column additions, indexes. | §4.2 |
| Gateway | `src/projectbrain/gateway/config.py` | new | Typed settings resolution (`env > auth_settings gw.*/odc.* > defaults`), ODC lock. | Q-D3, INV-10 |
| Gateway | `src/projectbrain/gateway/validators.py` | new | Internal upstream URL + DNS rebinding, redirect URI, PKCE S256, device user code. | INV-06, INV-10 |
| Gateway | `src/projectbrain/gateway/dlp.py` | new | Port of `masked_langfuse.py` plus `projectbrain-token` rule and custom patterns. | INV-11 |
| Gateway | `src/projectbrain/gateway/presets.py` | new | `ODC_ROLE_PRESETS` (8), delegation and ceiling validators. | INV-01…04 |
| Gateway | `src/projectbrain/gateway/upstream_pool.py` | new | `UpstreamRegistry`, `FairConcurrencyQueue`, health probe. | INV-09 |
| Gateway | `src/projectbrain/gateway/quota.py` | new | RPM/TPM/daily pre-flight and atomic usage accounting. | INV-04, INV-09 |
| Gateway | `src/projectbrain/gateway/offboarding.py` | new | `offboard_user()` kill switch, `ActiveStreamRegistry`. | INV-05 |
| Gateway | `src/projectbrain/gateway/oauth_service.py` | new | Auth codes, device codes, refresh rotation with reuse detection, key issuance and lookup. | INV-06, INV-07 |
| Gateway | `src/projectbrain/gateway/proxy.py` | new | OpenAI-compatible proxy, SSE passthrough, header anti-spoofing, audit writer, retention purge. | INV-08…12 |
| Gateway | `src/projectbrain/gateway/onboarding.py` | new | `codevista.json`, `.mcp.json`, onboarding bundle, handover pack. | INV-12 |
| Routes | `src/projectbrain/server/routes/oauth_broker.py` | new | `/oauth/*`, `/device*`, nonce-CSP bilingual HTML. | §3.1 |
| Routes | `src/projectbrain/server/routes/gateway_v1.py` | new | `_GatewayAsgiMiddleware` for `/v1/*`. | §3.2 |
| Routes | `src/projectbrain/server/routes/pm_team.py` | new | `/pm/team/*`. | §3.3 |
| Routes | `src/projectbrain/server/routes/admin_gateway.py` | new | `/admin/gateway/*` and `/audit/*`. | §3.4, §3.5 |
| Routes | `src/projectbrain/server/routes/onboarding_hub.py` | new | `/pm/projects/{project_id}/onboarding-kit`, `/handover-pack`. | §3.5 |
| Routes | `src/projectbrain/server/routes/auth.py` | modify | Persona presets, trainee/auditor clamps, `status='disabled'`, admin offboard alias, ODC auth hard-lock. | INV-02, INV-03 |
| Routes | `src/projectbrain/server/api.py` | modify | Mount routers and gateway middleware; exemptions; `_READ_ONLY_POST_ROUTES`; lifespan schema and purge task. | §0 spec findings |
| Routes | `src/projectbrain/server/routes/kb.py` | modify | `capability="export:download"` on 3 export routes. | T-19 |
| Routes | `src/projectbrain/server/routes/sources.py`, `plugins_v3.py`, `qa_uat.py` | modify | Air-gap lock on connectors, webhooks and tracker bridges. | INV-10.4 |
| AI | `src/projectbrain/ai/runtime_settings.py` | modify | Cloud provider hard-block; `gateway` internal dispatch hook. | INV-10.1-2, INV-08 |
| Engine | `src/projectbrain/graphify_engine/doc_scope_engine.py` | modify | `trainee` reads approved documents only. | INV-03 |
| SPA | `src/projectbrain/server/static/modules/{admin_gateway_console,pm_team_workbench,audit_console,onboarding_hub}.js` | new | Four lazy-loaded pages. | — |
| SPA | `src/projectbrain/server/static/{index.html,app.js,style.css}`, `modules/persona_nav.js` | modify | Nav links, tab sections, `ROUTES`, `PERSONA_META`, styles, version bump. | — |
| Tests | `tests/ges_helpers.py`, `tests/ges_mock_upstream.py`, `tests/test_ges_*.py` | new | Shared fixtures, mock LM Studio server, suites. | §7.5 |
| Deploy | `deploy/ges/*`, `.gitignore` | new / modify | Option A deployment kit. | §8 |

### 1.3 Dependency Rule (import direction only)

`routes/* → gateway/* → core/*`, `security_guards`, `auth` helpers. `gateway/*` must never import from `server/routes/*` except `offboarding.py` and `pm_team.py`, which import `auth._log_audit`, `auth._verify_password`, `auth._hash_password` and `auth._execute_rowcount` (no reverse import, so there is no cycle). `auth.py` imports `gateway.presets` and `gateway.config` only.

---

## 2. Exact Interface Contracts

### 2.1 `gateway/db_tx.py`

```python
_SQLITE_WRITE_LOCK = threading.Lock()

@contextmanager
def atomic_txn() -> Iterator[None]:
    """PG (autocommit=True): BEGIN ... COMMIT / ROLLBACK. SQLite: BEGIN IMMEDIATE ... COMMIT / ROLLBACK under _SQLITE_WRITE_LOCK."""

def execute_rowcount(sql: str, params: tuple = ()) -> int:
    """db.execute() then db._last_rowcount (PG) or res.rowcount (SQLite); mirrors auth._execute_rowcount."""

def fetchone(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
def fetchall(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
def select_for_update(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    """PG: appends FOR UPDATE (must run inside atomic_txn()). SQLite: plain fetchone (serialized by BEGIN IMMEDIATE)."""
```

### 2.2 `gateway/schema.py`

```python
GATEWAY_MASTER_TABLES: Tuple[str, ...] = (
    "project_policies", "user_llm_policies", "oauth_csrf_tokens", "oauth_codes",
    "oauth_device_codes", "oauth_refresh_tokens", "gateway_keys", "gateway_upstreams",
    "gateway_models", "gateway_usage_daily", "gateway_audit_logs",
)
MCP_ACCOUNT_GES_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("managed_by", "TEXT"), ("role_preset", "TEXT"), ("primary_project_id", "TEXT"),
    ("disabled_at", "BIGINT"), ("disabled_by", "TEXT"), ("disabled_reason", "TEXT"),
)
_ensured_conn: Any = None

def ensure_gateway_schema() -> None:
    """Idempotent. Creates the 11 tables when the SQL migration has not run, adds the six
    mcp_accounts columns (ADD COLUMN IF NOT EXISTS on PG / PRAGMA table_info on SQLite),
    creates idx_mcp_accounts_managed_by and idx_mcp_accounts_role_preset, commits."""

def gateway_tables_present() -> Dict[str, bool]:
```

`ensure_gateway_schema()` is called from the `api.py` lifespan after `auth.init_auth_system()`. It repeats the `CREATE TABLE IF NOT EXISTS` statements from migration `016` so a test that swaps the Master DB at runtime still gets the tables.

### 2.3 `gateway/config.py`

```python
@dataclass(frozen=True)
class GatewaySettings:
    local_only: bool
    public_base_url: str
    public_gateway_url: str
    allow_registration: bool
    require_rest_auth: bool
    block_secrets: bool
    audit_mode: str            # "metadata_only" | "masked_preview"
    audit_preview_chars: int   # <= 16384
    audit_retention_days: int  # 1..3650
    access_token_ttl_seconds: int
    refresh_token_ttl_seconds: int
    auth_code_ttl_seconds: int
    device_code_ttl_seconds: int
    device_poll_interval_seconds: int
    allow_device_flow: bool
    fallback_email_domain: str
    rate_limit_ip_max: int
    rate_limit_user_max: int
    allowed_upstream_hosts: Tuple[str, ...]
    secret_key_configured: bool

class GatewaySettingsError(ValueError):
    def __init__(self, status_code: int, code: str, detail: str): ...

GW_SETTING_KEYS: Dict[str, Tuple[str, type]] = {
    "gw.block_secrets": ("block_secrets", bool), "gw.audit_mode": ("audit_mode", str),
    "gw.audit_preview_chars": ("audit_preview_chars", int), "gw.audit_retention_days": ("audit_retention_days", int),
    "gw.access_token_ttl_seconds": ("access_token_ttl_seconds", int), "gw.refresh_token_ttl_seconds": ("refresh_token_ttl_seconds", int),
    "gw.allow_device_flow": ("allow_device_flow", bool), "odc.local_only": ("local_only", bool),
}

def is_odc_local_only() -> bool:
    """True when PB_ODC_LOCAL_ONLY is truthy OR odc.local_only=1 in auth_settings. Never cached."""

def get_gateway_settings() -> GatewaySettings:
    """Precedence: explicitly-set env var > auth_settings gw.* / odc.* > default."""

def update_gateway_settings(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Admin-only caller. Raises GatewaySettingsError(403, "odc_locked", ...) when a payload key
    is pinned by an env var or when it attempts to disable the ODC lock."""

def apply_odc_auth_locks(allow_registration: Any, require_rest_auth: Any) -> Tuple[bool, bool]:
    """Forces (False, True) when is_odc_local_only()."""
```

### 2.4 `gateway/validators.py`

```python
class UpstreamURLValidationError(ValueError):
    code: str   # "invalid_scheme" | "credentials_in_url" | "host_not_internal" | "ip_not_permitted" | "dns_rebind" | ...

PERMITTED_IPV4_NETWORKS: Tuple[ipaddress.IPv4Network, ...] = (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
)
PERMITTED_IPV6_NETWORKS: Tuple[ipaddress.IPv6Network, ...] = ("::1/128", "fc00::/7")

def is_permitted_internal_ip(ip: str) -> bool
def resolve_host_ips(host: str) -> List[str]:
    """socket.getaddrinfo for AF_UNSPEC; empty list on failure."""
def validate_internal_upstream_url(url: str, *, local_only: bool | None = None,
                                   allowed_hosts: Sequence[str] = (), resolve_dns: bool = True) -> str:
    """Returns the normalized base URL without a trailing slash. Raises UpstreamURLValidationError."""
def revalidate_upstream_before_connect(stored_base_url: str) -> str:
    """Re-resolves DNS and re-checks every address immediately before an outbound request."""

LOOPBACK_REDIRECT_RE = re.compile(r"^http://(127\.0\.0\.1|localhost|\[::1\]):([1-9]\d{0,4})/callback$")
CODE_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
CODE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")

def validate_redirect_uri(uri: str) -> str
def validate_authorize_params(params: Dict[str, str]) -> Dict[str, str]
    """client_id == "codevista", response_type == "code", code_challenge_method == "S256",
    state 8..256 printable chars, optional device_id (<=128) and client_type (<=64)."""
def verify_pkce_s256(code_verifier: str, code_challenge: str) -> bool   # hmac.compare_digest
def validate_user_code(raw: str) -> str   # normalizes to "ABCD-EFGH"; raises ValueError
def sanitize_client_meta(value: Optional[str], max_len: int) -> Optional[str]
def canonical_context_hash(params: Dict[str, str]) -> str   # sha256 of sorted-key compact JSON
def safe_correlation_header(value: Optional[str]) -> Optional[str]   # ^[A-Za-z0-9._-]{1,128}$ else None
```

### 2.5 `gateway/dlp.py`

```python
MAX_DEPTH = 16
MAX_STRING_BYTES = 128 * 1024
TRUNCATED_SUFFIX = "...[TRUNCATED]"
SHANNON_THRESHOLD = 3.8
MIN_HIGH_ENTROPY_LEN = 20
MAX_CUSTOM_PATTERNS = 20
MAX_CUSTOM_PATTERN_CHARS = 256

class SecretBlockedError(ValueError):
    rules: List[str]

@dataclass(frozen=True)
class CustomPattern:
    name: str; pattern: re.Pattern[str]; block: bool

def shannon_entropy(value: str) -> float
def is_placeholder(value: str) -> bool
def compile_custom_patterns(raw_json: Any) -> List[CustomPattern]:
    """Validates count and length and rejects nested-quantifier patterns before compiling."""
def mask_text(text: str, custom: Sequence[CustomPattern] = ()) -> Tuple[str, List[str]]
def mask_object(obj: Any, custom: Sequence[CustomPattern] = ()) -> Tuple[Any, List[str]]
def scan_blocking_secrets(obj: Any, *, custom: Sequence[CustomPattern] = (),
                          block_db_passwords: bool = False, block_jwt_tokens: bool = False) -> List[str]
def sanitize_header_token(value: str) -> Optional[str]
def redact_error_message(message: str) -> str
def estimate_prompt_tokens(payload: Any) -> int   # len(json.dumps(payload)) // 4 + 64
```

Rule IDs and replacement tokens are exactly those in the spec INV-11 table. Source for the port: `/home/andrew/Documents/local-device/code-ges-gen/deploy/gateway/litellm/masked_langfuse.py` (copy the regexes and `is_placeholder()` verbatim, then add the `projectbrain-token` rule).

### 2.6 `gateway/presets.py`

```python
PM_ASSIGNABLE_PRESETS: Tuple[str, ...] = ("tech_lead", "ba", "developer", "qc", "trainee")
ADMIN_ONLY_PRESETS: Tuple[str, ...] = ("admin", "pm", "auditor", "client")
TRAINEE_ALLOWED_CAPABILITIES = frozenset({"doc:read_approved", "onboarding:read", "copilot:ask"})
AUDITOR_ALLOWED_CAPABILITIES = frozenset(
    {"audit:read", "audit:read_global", "audit:read_project", "dlp:read", "dlp:read_project",
     "usage:read", "usage:read_project", "iam:read"}
)
COLLABORATOR_FORBIDDEN_CAPABILITIES = frozenset(
    {"iam:admin", "gateway:admin", "audit:read_global", "portal:only"}
)

@dataclass(frozen=True)
class ODCRolePreset:
    role_preset: str
    base_role: str                     # "reader" | "collaborator" | "admin"
    capabilities: Tuple[str, ...]
    default_route: str
    allowed_tools: str                 # "*" | "__none__" | comma list
    llm_enabled: bool
    creatable_by: Tuple[str, ...]
    min_tier_rank: int

ODC_ROLE_PRESETS: Dict[str, ODCRolePreset]   # the 8 rows of the INV-03 matrix, values copied verbatim

class PolicyViolation(Exception):
    def __init__(self, status_code: int, code: str, detail: str): ...

def get_preset(role_preset: str) -> ODCRolePreset
def validate_pm_role_assignment(actor_role: str, actor_persona: str, requested_preset: str) -> None
    """Raises PolicyViolation(403, "role_escalation_denied")."""
def validate_pm_target_scope(actor_projects: Set[str], target_projects: Set[str], *, strict_subset: bool) -> None
    """strict_subset=True for mutations (target ⊆ actor), False for reads (intersection allowed).
    Raises PolicyViolation(403, "pm_cross_project_denied")."""
def validate_quota_ceiling(user_policy: Dict[str, Any], project_policy: Dict[str, Any]) -> None
    """Raises PolicyViolation(403, "model_exceeds_project_ceiling" | "quota_exceeds_project_ceiling")
    or PolicyViolation(400, "quota_bypass_attempt")."""
def effective_model_set(project_policy: Dict[str, Any], user_policy: Dict[str, Any],
                        enabled_aliases: Sequence[str]) -> List[str]
def preset_to_persona_entry(preset: ODCRolePreset) -> Tuple[Tuple[str, ...], str]   # (capabilities, default_route)
```

### 2.7 `gateway/upstream_pool.py`

```python
class QueueFullError(Exception): ...
class QueueTimeoutError(Exception): ...

@dataclass
class UpstreamProbe:
    healthy: bool; models: List[str]; error: Optional[str]; latency_ms: int

class FairConcurrencyQueue:
    def __init__(self, max_concurrent: int, max_queue_size: int, queue_timeout_seconds: float) -> None: ...
    async def acquire(self, user_key: str, cancel_event: Optional[asyncio.Event] = None) -> "QueueTicket":
        """Round-robin across per-user buckets. Raises QueueFullError or QueueTimeoutError."""
    def release(self, ticket: "QueueTicket") -> None: ...
    def snapshot(self) -> Dict[str, int]

class UpstreamRegistry:
    def reload_from_db(self) -> int
    def get(self, upstream_id: str) -> Optional[Dict[str, Any]]
    def list(self) -> List[Dict[str, Any]]          # api_key masked
    def queue_for(self, upstream_id: str, row: Dict[str, Any]) -> FairConcurrencyQueue
    def queue_snapshots(self) -> List[Dict[str, Any]]

async def probe_upstream(base_url: str, api_key: Optional[str] = None, timeout: float = 5.0) -> UpstreamProbe
```

All HTTP uses `httpx.AsyncClient(follow_redirects=False, trust_env=False)`.

### 2.8 `gateway/quota.py`

```python
class QuotaExceeded(Exception):
    code: str          # "rpm_limit" | "tpm_limit" | "daily_token_limit" | "project_quota_exceeded"
    retry_after: int

def utc_today() -> str                                   # "YYYY-MM-DD"
def tokens_used_today(username: str, project_id: str) -> int
def project_tokens_today(project_id: str) -> int
def check_rpm(key: Tuple[str, str], limit: Optional[int]) -> None
def reserve_tpm(key: Tuple[str, str], estimated: int, limit: Optional[int]) -> None
def reconcile_tpm(key: Tuple[str, str], estimated: int, actual: int) -> None
def preflight(username: str, project_id: str, user_policy: Dict[str, Any],
              project_policy: Dict[str, Any], estimated_prompt_tokens: int) -> None
def record_usage(usage_date: str, username: str, project_id: str, model_alias: str, *,
                 prompt_tokens: int, completion_tokens: int, total_tokens: int, status: str) -> None
    """INSERT ... ON CONFLICT(usage_date, username, project_id, model_alias) DO UPDATE SET col = col + EXCLUDED.col"""
```

### 2.9 `gateway/offboarding.py`

```python
class ActiveStreamRegistry:
    def register(self, username: str, task: "asyncio.Task") -> str
    def unregister(self, stream_id: str) -> None
    def cancel_user(self, username: str) -> int
    def cancel(self, stream_id: str) -> bool

active_streams = ActiveStreamRegistry()

def offboard_user(username: str, *, actor_username: str, actor_role: str, actor_persona: str,
                  actor_projects: Set[str], reason: str = "", is_admin: bool) -> Dict[str, int]:
    """One atomic_txn(). Steps 1-10 of INV-05. Raises PolicyViolation(403/400).
    Returns {"sessions_revoked", "api_keys_revoked", "refresh_tokens_revoked",
             "gateway_keys_revoked", "oauth_codes_invalidated", "device_codes_denied",
             "active_streams_cancelled"}."""
```

### 2.10 `gateway/oauth_service.py`

```python
KEY_PREFIX_ACCESS = "pb_gw_"; KEY_PREFIX_REFRESH = "pbrt_"; KEY_PREFIX_CODE = "pbac_"; KEY_PREFIX_DEVICE = "pbdc_"
USER_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

class OAuthError(ValueError):
    def __init__(self, error: str, description: str = "", status_code: int = 400): ...

def _new_token(prefix: str) -> str                   # prefix + secrets.token_urlsafe(32)
def _hash(raw: str) -> str                            # sha256 hex
def issue_csrf(flow: str, context_hash: Optional[str] = None, ttl: int = 900) -> Tuple[str, str]:  # (csrf_token, nonce)
def consume_csrf(csrf_token: str, nonce: str, flow: str) -> bool  # atomic UPDATE ... WHERE used_at IS NULL AND expires_at > ?
def create_authorization_code(username: str, params: Dict[str, str], project_id: Optional[str]) -> str
def exchange_authorization_code(code: str, code_verifier: str, redirect_uri: str, client_id: str) -> Dict[str, Any]
def create_device_code(client_id: str, device_id: Optional[str], client_type: Optional[str],
                       settings: GatewaySettings) -> Dict[str, Any]
def poll_device_code(device_code: str, client_id: str, settings: GatewaySettings) -> Dict[str, Any]
def approve_device_code(user_code: str, username: str, action: str) -> None
def rotate_refresh_token(refresh_token: str, client_id: str, settings: GatewaySettings) -> Dict[str, Any]
def issue_gateway_key(username: str, *, project_id: Optional[str], ttl_seconds: int, issued_by: str,
                      family_id: Optional[str] = None, refresh_token_id: Optional[str] = None,
                      device_id: Optional[str] = None, client_type: Optional[str],
                      key_alias: Optional[str] = None) -> Tuple[str, Dict[str, Any]]
def resolve_gateway_token(raw_token: str) -> Optional[Dict[str, Any]]
    """Looks up gateway_keys by token_hash, then auth_api_keys for pb_pat_* with llm use.
    Returns None unless revoked_at IS NULL, expires_at > now and the account is active."""
def revoke_token(raw_token: str, token_type_hint: Optional[str] = None) -> bool
def build_token_bundle(key_row: Dict[str, Any], account_row: Dict[str, Any],
                       models: List[str], settings: GatewaySettings) -> Dict[str, Any]   # TokenBundleSchema
def build_user_info(key_row: Dict[str, Any], account_row: Dict[str, Any], models: List[str],
                    settings: GatewaySettings) -> Dict[str, Any]                         # UserInfoSchema
def fallback_email(username: str, email: Optional[str], domain: str) -> str
```

### 2.11 `gateway/proxy.py`

```python
class GatewayAuthError(Exception):
    status_code: int; code: str

@dataclass
class GatewayIdentity:
    username: str; role: str; persona: str; project_id: Optional[str]; key_id: str
    key_alias: str; key_type: str; user_policy: Dict[str, Any]; project_policy: Dict[str, Any]

STRIPPED_REQUEST_HEADERS: FrozenSet[str] = frozenset({
    "x-user-id", "x-user-email", "x-team-id", "x-auth-user", "x-litellm-user-id", "x-litellm-team-id",
    "x-forwarded-user", "x-pb-user", "x-pb-role", "authorization", "host", "content-length", "connection",
    "x-pb-project-id", "x-codevista-session", "x-codevista-client",
})
STRIPPED_RESPONSE_HEADERS: FrozenSet[str] = frozenset({"server", "x-lmstudio-*", "via", "x-powered-by"})

def authenticate_gateway_request(headers: Mapping[str, str], query: Mapping[str, str]) -> GatewayIdentity
    """Authorization: Bearer header ONLY. Any ?token=, ?api_key= or pb_session cookie → GatewayAuthError(401, "invalid_token")."""

def list_models(identity: GatewayIdentity) -> Dict[str, Any]
async def handle_embeddings(identity: GatewayIdentity, payload: Dict[str, Any]) -> Dict[str, Any]
async def stream_chat_completions(identity: GatewayIdentity, payload: Dict[str, Any],
                                  receive: Callable[[], Awaitable[Dict[str, Any]]]) -> AsyncIterator[bytes]:
    """Yields raw SSE bytes from upstream with model rewritten to alias_id. Releases the queue slot
    and the upstream stream in finally, on http.disconnect and on ActiveStreamRegistry.cancel_user()."""
async def invoke_internal_chat(messages: List[Dict[str, Any]], model_alias: str, *, username: str,
                               project_id: Optional[str] = None, stream: bool = False,
                               timeout: Optional[float] = None) -> Dict[str, Any]
def write_audit(row: Dict[str, Any], *, settings: GatewaySettings) -> None     # masks any preview before persisting
def purge_audit_logs(retention_days: int, now: Optional[int] = None) -> int
async def retention_purge_loop(interval_seconds: int = 21600) -> None
```

### 2.12 Route modules

**`server/routes/oauth_broker.py`** — `router = APIRouter(tags=["oauth"])`

```python
def _html(body_html: str, *, title: str, lang: str = "en", form_action: str,
          extra_csp: str = "") -> HTMLResponse          # per-response nonce CSP; Cache-Control: no-store
def _json_no_store(payload: Dict[str, Any], status_code: int = 200) -> JSONResponse
def _oauth_error(status_code: int, error: str, description: str = "") -> JSONResponse

@router.get("/oauth/authorize")  async def oauth_authorize(request: Request) -> HTMLResponse
@router.post("/oauth/login")     async def oauth_login(request: Request) -> Response
@router.post("/oauth/device/code") async def oauth_device_code(request: Request) -> JSONResponse
@router.get("/device")           async def device_page(request: Request) -> HTMLResponse
@router.post("/device/approve")  async def device_approve(request: Request) -> HTMLResponse
@router.post("/oauth/token")     async def oauth_token(request: Request) -> JSONResponse
@router.get("/oauth/userinfo")   async def oauth_userinfo(request: Request) -> JSONResponse
@router.post("/oauth/revoke")    async def oauth_revoke(request: Request) -> JSONResponse
```

Wire formats are those of spec §3.1. `/oauth/userinfo` reads the Bearer header directly (never `auth.extract_bearer_token`, which also accepts `?token=` and cookies). `login` and `approve` perform a dummy PBKDF2 verification for unknown accounts and use two `SlidingWindowRateLimiter` instances (per IP and per identifier). The EN/VI HTML is held as module-level string templates so this task owns one file.

**`server/routes/gateway_v1.py`**

```python
class _GatewayAsgiMiddleware:
    def __init__(self, app: ASGIApp) -> None: ...
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handles GET /v1/models, POST /v1/chat/completions, POST /v1/embeddings and
        POST /v1/responses (501). Every other path is passed through untouched."""

def _send_json(send: Send, status: int, payload: Dict[str, Any]) -> None
def _openai_error(status: int, code: str, message: str) -> Dict[str, Any]
```

**`server/routes/pm_team.py`** — `router = APIRouter(prefix="/pm/team", tags=["pm-team"])`

```python
class TeamUserCreateRequest(BaseModel):
    username: str; password: str; display_name: str = ""; email: Optional[str] = None
    role_preset: str; allowed_projects: List[str]; allowed_tools: Optional[str] = None
    rpm_limit: Optional[int] = None; tpm_limit: Optional[int] = None
    daily_token_limit: Optional[int] = None; allowed_models: Optional[List[str]] = None
    issue_pat: bool = False; pat_ttl_days: Optional[int] = None
class TeamUserPatchRequest(BaseModel): ...        # all fields optional; extras forbidden
class TeamStatusRequest(BaseModel): status: str   # "active" | "suspended"
class TeamResetPasswordRequest(BaseModel): new_password: str; revoke_sessions: bool = True
class TeamKeyProvisionRequest(BaseModel): key_type: str = "pat"; project_id: Optional[str] = None
    ttl_days: Optional[int] = None; name: str = "pm-issued"
class TeamOffboardRequest(BaseModel): reason: str = ""

def _require_team_actor(request: Request) -> Dict[str, Any]:
    """require_authenticated_user + capability iam:manage_team; returns actor with project set."""

@router.get("/presets")                      async def list_assignable_presets(request: Request, project_id: str | None = None)
@router.get("/users")                        async def list_team_users(request: Request, project_id: str | None = None)
@router.post("/users", status_code=201)      async def create_team_user(req: TeamUserCreateRequest, request: Request)
@router.patch("/users/{username}")           async def patch_team_user(username: str, req: TeamUserPatchRequest, request: Request)
@router.patch("/users/{username}/status")    async def set_team_user_status(username: str, req: TeamStatusRequest, request: Request)
@router.post("/users/{username}/offboard")   async def offboard_team_user(username: str, req: TeamOffboardRequest, request: Request)
@router.post("/users/{username}/reset-password") async def reset_team_password(username: str, req: TeamResetPasswordRequest, request: Request)
@router.get("/users/{username}/keys")        async def list_team_user_keys(username: str, request: Request)
@router.post("/users/{username}/keys", status_code=201) async def provision_team_key(username: str, req: TeamKeyProvisionRequest, request: Request)
@router.delete("/users/{username}/keys/{key_id}") async def revoke_team_key(username: str, key_id: str, request: Request)
@router.get("/usage")                        async def team_usage(request: Request, project_id: str, days: int = 7)
@router.get("/audit-logs")                   async def team_audit_logs(request: Request, project_id: str, limit: int = 100)
```

**`server/routes/admin_gateway.py`** — `router = APIRouter(prefix="/admin/gateway", tags=["admin-gateway"])`, `audit_router = APIRouter(prefix="/audit", tags=["audit"])`

```python
class UpstreamCreateRequest(BaseModel): upstream_id: str; display_name: str; base_url: str
    api_key: Optional[str] = None; provider_type: str = "lmstudio"; max_concurrent_requests: int = 2
    max_queue_size: int = 20; queue_timeout_seconds: int = 60; request_timeout_seconds: int = 180
    priority: int = 100
class UpstreamPatchRequest(BaseModel): ...    # all optional; rotate_api_key: Optional[str] = None
class ModelUpsertRequest(BaseModel): alias_id: str; display_name: str; upstream_id: str
    upstream_model_name: str; model_type: str = "chat"; context_length: Optional[int] = None
    max_input_tokens: Optional[int] = None; supports_tools: bool = True; supports_vision: bool = False
    min_role_tier: str = "trainee"; is_enabled: bool = True
class ProjectPolicyRequest(BaseModel): ...    # mirrors project_policies columns

def _require_gateway_admin(request: Request) -> Dict[str, Any]:
    """role == "admin" AND capability gateway:admin; in ODC mode rejects has_default_token."""

@router.get("/upstreams")                                   async def list_upstreams(request: Request)
@router.post("/upstreams", status_code=201)                 async def create_upstream(req: UpstreamCreateRequest, request: Request)
@router.patch("/upstreams/{upstream_id}")                   async def patch_upstream(upstream_id: str, req: UpstreamPatchRequest, request: Request)
@router.delete("/upstreams/{upstream_id}")                  async def delete_upstream(upstream_id: str, request: Request, force: bool = False)
@router.post("/upstreams/{upstream_id}/test")               async def test_upstream(upstream_id: str, request: Request)
@router.post("/upstreams/{upstream_id}/sync-models")        async def sync_upstream_models(upstream_id: str, request: Request)
@router.get("/models")                                      async def list_models(request: Request)
@router.post("/models", status_code=201)                    async def create_model(req: ModelUpsertRequest, request: Request)
@router.patch("/models/{alias_id}")                         async def patch_model(alias_id: str, req: ModelUpsertRequest, request: Request)
@router.delete("/models/{alias_id}")                        async def delete_model(alias_id: str, request: Request)
@router.get("/project-policies/{project_id}")               async def get_project_policy(project_id: str, request: Request)
@router.put("/project-policies/{project_id}")               async def put_project_policy(project_id: str, req: ProjectPolicyRequest, request: Request)
@router.get("/queue-status")                                async def queue_status(request: Request)
@router.get("/audit-logs")                                  async def admin_audit_logs(request: Request, limit: int = 100, **filters)
@router.post("/audit-logs/purge")                           async def purge_audit(request: Request)
@router.get("/settings")                                    async def get_settings(request: Request)
@router.put("/settings")                                    async def put_settings(payload: Dict[str, Any], request: Request)

def _require_audit_reader(request: Request) -> Dict[str, Any]:
    """Any of audit:read, audit:read_global, audit:read_project; returns scoped project set."""

@audit_router.get("/gateway-logs")    async def audit_gateway_logs(request: Request, limit: int = 100)
@audit_router.get("/dlp-alerts")      async def audit_dlp_alerts(request: Request, limit: int = 100)
@audit_router.get("/access-matrix")   async def audit_access_matrix(request: Request)
@audit_router.get("/usage")           async def audit_usage(request: Request, days: int = 7)
```

**`server/routes/onboarding_hub.py`** — `router = APIRouter(prefix="/pm/projects", tags=["onboarding"])`

```python
@router.get("/{project_id}/onboarding-kit")  async def get_onboarding_kit(project_id: str, request: Request,
    client_type: str = "cli", include_token: bool = False, ttl_days: Optional[int] = None)
@router.get("/{project_id}/handover-pack")   async def get_handover_pack(project_id: str, request: Request,
    role: str = "developer")
```

**`gateway/onboarding.py`**

```python
LOCKDOWN_MCP_NOTE: str
def build_codevista_json(server_url: str, gateway_url: str, *, allow_device_flow: bool = True) -> Dict[str, Any]
def build_mcp_json(server_url: str, project_id: str, *, token: str = "${PB_MCP_TOKEN}",
                   source_id: Optional[str] = None) -> Dict[str, Any]
def build_onboarding_bundle(*, server_url: str, gateway_url: str, project_id: str, client_type: str,
                            token: Optional[str], source_id: Optional[str] = None) -> Dict[str, Any]
def build_handover_pack(project_id: str, role: str, *, branch: str = "main") -> Dict[str, Any]
```

### 2.13 Edits to existing files

**`server/routes/auth.py` (GES-12)**

1. Import `ODC_ROLE_PRESETS`, `PM_ASSIGNABLE_PRESETS`, `TRAINEE_ALLOWED_CAPABILITIES`, `AUDITOR_ALLOWED_CAPABILITIES` from `gateway.presets` and `is_odc_local_only`, `apply_odc_auth_locks` from `gateway.config`.
2. `PERSONA_CAPABILITIES`: add `trainee` and `auditor`; extend `admin` and `pm` with the INV-03 capabilities. Existing tuples for `developer`, `ba`, `qc`, `tech_lead`, `client` are not changed.
3. `PERSONA_DEFAULT_ROUTES`: add `trainee → "/app/onboarding"`, `auditor → "/app/admin/audit"`.
4. `_clamp_persona_capabilities()` keeps its signature. Reader branch becomes per-persona: `client` → `_CLIENT_ALLOWED_CAPABILITIES`, `trainee` → `_TRAINEE_ALLOWED_CAPABILITIES`, `auditor` → `_AUDITOR_ALLOWED_CAPABILITIES`, otherwise `_READER_INTERNAL_CAPABILITIES`. Collaborator branch strips `COLLABORATOR_FORBIDDEN_CAPABILITIES`.
5. `update_persona_profile()`: HTTP 400 when `portal:only` is written for a non-`client` persona; `auditor` persona writable by `admin` only; `trainee` persona writable by `admin` or a `pm` holding `iam:manage_team`.
6. `_resolve_token()` and the `allow_suspended=True` callers (lines 1108, 1231, 1553, 1884): `status == "disabled"` → HTTP 401 `"Invalid or expired token."`.
7. `login()` (line 1666): after `_verify_password()` succeeds, `status == "disabled"` → HTTP 403 `"Account is disabled."`. Password failure or unknown user stays HTTP 401.
8. `create_or_update_account()` (2702) and `update_account_status()` (2860, 2863): accept `'disabled'`; only `admin` may move `'disabled'` → `'active'`.
9. New `@router.post("/accounts/{username}/offboard")` → admin only, default-seed-token guard when `is_odc_local_only()`, then `offboarding.offboard_user(...)`.
10. `update_auth_settings_endpoint()` and `register()`: apply `apply_odc_auth_locks()` (HTTP 403 on attempts to enable registration or disable REST auth in ODC mode); `get_public_auth_config()` reports the locked values.
11. `_build_account_dict()`: expose `role_preset`, `managed_by`, `primary_project_id`.

**`server/api.py` (GES-25)**

1. Line 20 import list: add `oauth_broker, gateway_v1, pm_team, admin_gateway`.
2. `_READ_ONLY_POST_ROUTES`: add `"/pm/search/stream"`.
3. `_PROTECTED_REST_PREFIXES`: add `"/pm/team"`, `"/pm/projects"`, `"/admin/gateway"`, `"/audit"`.
4. `_V31_OPTIONAL_ROUTER_SPECS`: add `("onboarding_hub", "", "onboarding")`.
5. `rest_auth_middleware` exemption block (1114-1139): add `path.startswith("/oauth/")` and `path.startswith("/device")`.
6. `is_admin_route`: add `path.startswith("/admin/gateway")`.
7. `add_security_headers`: return the response untouched for `/oauth/*` and `/device*`.
8. Lifespan: call `ensure_gateway_schema()` after `init_auth_system()`; start `retention_purge_loop()` as a task and cancel it on shutdown.
9. After `pm.router` (≈line 1421): mount `oauth_broker.router`, `pm_team.router`, `admin_gateway.router`, `admin_gateway.audit_router`.
10. After line 1397: `app.add_middleware(_GatewayAsgiMiddleware)`.
11. CORS `expose_headers`: add `"Retry-After"`.

**Other edits**

| File | Task | Edit |
| :--- | :--- | :--- |
| `core/db.py` | GES-01 | Append the 11 names from `GATEWAY_MASTER_TABLES` (literal strings; `core` must not import `gateway`). |
| `core/tenant_manager.py` | GES-01 | `sanitize_project_db_name()` reads `PB_PROJECT_DB_PREFIX`; the prefix must match `^[a-z][a-z0-9_]{0,19}_$`, otherwise it falls back to `pb_proj_`. Result must stay ≤ 60 bytes. |
| `core/config.py` | GES-01 | Add `EnvConfig` fields: `odc_local_only`, `project_db_prefix`, `public_base_url`, `public_gateway_url`, `allow_registration`, `require_rest_auth`, `oauth_*`, `gateway_*`. |
| `ai/runtime_settings.py` | GES-13, GES-26 | GES-13: in `update_ai_settings()`, `test_ai_provider()`, `_call_explicit_provider()`, `_select_auto_llm_candidate()` and `sync_ai_settings_from_db()`, refuse `gemini`, `openai`, `minimax` (and `aws` for embeddings) when `is_odc_local_only()` (HTTP 403 on the two routes). Add `"gateway"` to `VALID_AI_PROVIDERS`. GES-26: `_call_explicit_provider()` dispatches `provider == "gateway"` to `proxy.invoke_internal_chat()`. |
| `server/routes/kb.py` | GES-14 | Add `capability="export:download"` to `POST /kb/export`, `GET /kb/exports/list`, `GET /kb/exports/download`. |
| `graphify_engine/doc_scope_engine.py` | GES-14 | Treat `norm_persona == "trainee"` like `client` for `eff_approved_only`. |
| `server/routes/sources.py` | GES-15 | Seven connector ingest routes and two webhook routes → HTTP 403 in ODC mode, with audit event `external_connector_blocked`. Block `auditor` from `/sources/documents/*/download` unless it holds `export:download`. |
| `server/routes/plugins_v3.py`, `server/routes/qa_uat.py` | GES-15 | Tracker webhook and outbound tracker push pass `validate_internal_upstream_url()` in ODC mode. |
| SPA shell | GES-34 | See Wave 3. |

---

## 3. Database Migration Plan (SQLite 3 + PostgreSQL 16)

### 3.1 Change Inventory

| Change | Object | Mechanism | Owner |
| :--- | :--- | :--- | :--- |
| Create 11 tables and 17 indexes | `project_policies`, `user_llm_policies`, `oauth_csrf_tokens`, `oauth_codes`, `oauth_device_codes`, `oauth_refresh_tokens`, `gateway_keys`, `gateway_upstreams`, `gateway_models`, `gateway_usage_daily`, `gateway_audit_logs` | `016_ges_odc_gateway_ecosystem.sql` through `DB.run_migrations()`; DDL copied from spec §4.2 without changes. | GES-02 |
| Add 6 columns and 2 indexes to `mcp_accounts` | `managed_by`, `role_preset`, `primary_project_id`, `disabled_at`, `disabled_by`, `disabled_reason`; `idx_mcp_accounts_managed_by`, `idx_mcp_accounts_role_preset` | `ensure_gateway_schema()` (dialect branch as at `auth.py:530-538`). Not in the SQL file, because `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` is not valid on SQLite 3. | GES-02 |
| Register tables as Master-only | routing | `_MASTER_ONLY_TABLES` in `core/db.py`. | GES-01 |
| Tenant DB prefix | `sanitize_project_db_name()` | `PB_PROJECT_DB_PREFIX`. | GES-01 |
| Global settings | existing `auth_settings` | Keys `gw.*` and `odc.*` written by `update_gateway_settings()`. No new table (Q-D3). | GES-03 |

### 3.2 Dual-Dialect Rules for This Migration

1. Column types are limited to `TEXT`, `INTEGER`, `BIGINT`. `_adapt_ddl_for_postgres()` (`tenant_manager.py:399-416`) leaves them unchanged.
2. No `AUTOINCREMENT`, `FOREIGN KEY`, `JSONB`, `TEXT[]`, `BOOLEAN`, `TIMESTAMPTZ` or `UUID`. Referential integrity is enforced in Python transactions (Q-D4).
3. All primary keys are application-generated `TEXT` IDs or natural composite keys; `gateway_usage_daily` uses `PRIMARY KEY (usage_date, username, project_id, model_alias)`.
4. Application upserts use `INSERT ... ON CONFLICT (...) DO UPDATE SET col = EXCLUDED.col`, which both dialects accept.
5. Placeholders are written as `?` and go through `db.execute()` / `translate_query()`.
6. Row counts are read through `db_tx.execute_rowcount()`.
7. On PostgreSQL the migration runs inside `run_migrations()` with `cur.execute(sql)` over the whole script and is recorded in `_migrations`. On SQLite it runs through `executescript()`.
8. The new tables are Master-only, so multi-DB routing never forwards a statement that mentions them to a tenant DB.

### 3.3 Rollout and Rollback

- **Rollout**: start the `:8090` instance; `run_migrations()` applies `016` to `projectbrain_ges` on first connect; `ensure_gateway_schema()` adds the `mcp_accounts` columns. Nothing runs against the `projectbrain` database.
- **Rollback**: the new tables and columns are additive and are ignored by older code. Roll back by checking out the previous revision; leave the tables in place, or drop them manually in `projectbrain_ges` only.
- **Verification** (Stage 4 and deployment): `SELECT name FROM sqlite_master WHERE name LIKE 'gateway_%' OR name LIKE 'oauth_%'` on SQLite; `SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND (table_name LIKE 'gateway_%' OR table_name LIKE 'oauth_%')` on PostgreSQL; both return 11 rows. `PRAGMA table_info(mcp_accounts)` / `\d mcp_accounts` show the six new columns.

---

## 4. Disjoint-File Task DAG

### 4.1 Rules

- **STRICT INVARIANT**: inside one `parallel_group`, no file appears in two tasks. Files shared by several features (`auth.py`, `api.py`, `runtime_settings.py`, `index.html`, `app.js`, `style.css`, `persona_nav.js`) have exactly one owner per wave and are sequenced with `depends_on`.
- `security_impact=true` tasks go to Channel B `invoke_subagent(Model='pro', 'gemini-4-carbon')`.
- Non-security slices go to Channel C OpenCode (`lan/qwen4-coding` with the bash.00 local build preferred, otherwise `opencode-go/deepseek-v4.1-flash`, at most 4 workers) or to Channel B AGY (Helium, `Model='inherit'`, ≤ 3 files; Neon, `Model='pro'`, ≥ 4 files).
- Channel B runs at most 2 Carbon tasks and 1 Helium or Neon task at the same time.
- Each builder task ends with `python3 -m py_compile` on every file it owns and returns the file list to the orchestrator.
- Test tasks run under the Wave 0 interpreter `$PY` (Section 7.1).

### 4.2 DAG

```mermaid
flowchart TD
    G0{{"GATE-0 pre-flight: branch, test interpreter, baseline"}} --> G01

    subgraph W1 ["Wave 1: Foundation"]
        G01["GES-01 core registration (SEQ, SEC)"]
        subgraph PG1A ["PG-W1-CORE"]
            G02["GES-02 schema + migration + db_tx (SEC)"]
            G03["GES-03 gateway config (SEC)"]
            G04["GES-04 validators (SEC)"]
            G05["GES-05 dlp (SEC)"]
            G06["GES-06 presets (SEC)"]
            G07["GES-07 upstream_pool"]
            G08["GES-08 quota"]
        end
        subgraph PG1B ["PG-W1-SERVICES"]
            G09["GES-09 offboarding (SEC)"]
            G10["GES-10 oauth_service (SEC)"]
            G11["GES-11 proxy (SEC)"]
            G13["GES-13 air-gap: runtime_settings (SEC)"]
            G14["GES-14 air-gap: kb + doc_scope (SEC)"]
            G15["GES-15 air-gap: sources/plugins/qa (SEC)"]
        end
        G12["GES-12 auth.py IAM extension (SEQ, SEC)"]
        G16["GES-16 Wave 1 tests + shared fixtures"]
        CP1{{"CP-1"}}
    end

    subgraph W2 ["Wave 2: Routes & Integration Wiring"]
        subgraph PG2 ["PG-W2-ROUTES"]
            G20["GES-20 oauth_broker (SEC)"]
            G21["GES-21 gateway_v1 (SEC)"]
            G22["GES-22 pm_team (SEC)"]
            G23["GES-23 admin_gateway (SEC)"]
        end
        G25["GES-25 api.py wiring (SEQ, SEC)"]
        G26["GES-26 internal gateway hook (SEQ)"]
        G27["GES-27 Wave 2 route tests"]
        CP2{{"CP-2"}}
    end

    subgraph W3 ["Wave 3: UI Console, PM Workbench, Onboarding Hub & Client Kit"]
        subgraph PG3 ["PG-W3-UI"]
            G30["GES-30 admin_gateway_console.js"]
            G31["GES-31 pm_team_workbench.js"]
            G32["GES-32 audit_console.js"]
            G33["GES-33 onboarding service + routes (SEC)"]
        end
        G34["GES-34 SPA shell integration (SEQ, Neon)"]
        G35["GES-35 Wave 3 UI + onboarding tests"]
        CP3{{"CP-3"}}
    end

    subgraph W4 ["Wave 4: Tests, Review, Security Audit & Option A Deployment"]
        subgraph PG4A ["PG-W4-TESTS"]
            G40["GES-40 test_ges_hierarchical_iam"]
            G41["GES-41 test_ges_oauth_broker"]
            G42["GES-42 test_ges_gateway_proxy"]
            G43["GES-43 test_ges_airgap_dlp_audit"]
        end
        G49["GES-49 full regression + test_report.json (SEQ)"]
        subgraph PG4B ["PG-W4-AUDIT"]
            G44["GES-44 code review sign-off (Neon)"]
            G45["GES-45 security audit (Carbon)"]
            G46["GES-46 Option A deployment kit (Neon)"]
        end
        G47["GES-47 remediation (conditional, SEQ, Carbon)"]
        G48["GES-48 deploy + smoke on 192.168.80.70:8090"]
        CP4{{"CP-4 sign-off"}}
    end

    G01 --> PG1A
    PG1A --> PG1B
    PG1B --> G12
    G12 --> G16 --> CP1
    CP1 --> PG2 --> G25 --> G26 --> G27 --> CP2
    CP2 --> PG3 --> G34 --> G35 --> CP3
    CP3 --> PG4A --> G49 --> PG4B
    G49 --> G47
    PG4B --> G47 --> G48 --> CP4
```

### 4.3 Wave Table

| Task | Wave / Group | Depends on | Size | `security_impact` | Channel & Model | Owned files (complete list) |
| :--- | :--- | :--- | :---: | :---: | :--- | :--- |
| GES-01 | W1 · SEQ | GATE-0 | S | **true** | B · Carbon `pro` | `src/projectbrain/core/db.py`, `src/projectbrain/core/tenant_manager.py`, `src/projectbrain/core/config.py` |
| GES-02 | W1 · PG-W1-CORE | GES-01 | M | **true** | B · Carbon `pro` | `src/projectbrain/gateway/__init__.py`, `src/projectbrain/gateway/db_tx.py`, `src/projectbrain/gateway/schema.py`, `src/projectbrain/migrations/016_ges_odc_gateway_ecosystem.sql` |
| GES-03 | W1 · PG-W1-CORE | GES-01 | S | **true** | B · Carbon `pro` | `src/projectbrain/gateway/config.py` |
| GES-04 | W1 · PG-W1-CORE | GES-01 | S | **true** | B · Carbon `pro` | `src/projectbrain/gateway/validators.py` |
| GES-05 | W1 · PG-W1-CORE | GES-01 | M | **true** | B · Carbon `pro` | `src/projectbrain/gateway/dlp.py` |
| GES-06 | W1 · PG-W1-CORE | GES-01 | S | **true** | B · Carbon `pro` | `src/projectbrain/gateway/presets.py` |
| GES-07 | W1 · PG-W1-CORE | GES-01 | S | false | C · `lan/qwen4-coding` | `src/projectbrain/gateway/upstream_pool.py` |
| GES-08 | W1 · PG-W1-CORE | GES-01 | S | false | C · `lan/qwen4-coding` | `src/projectbrain/gateway/quota.py` |
| GES-09 | W1 · PG-W1-SERVICES | GES-02, GES-06 | S | **true** | B · Carbon `pro` | `src/projectbrain/gateway/offboarding.py` |
| GES-10 | W1 · PG-W1-SERVICES | GES-02, 03, 04 | L | **true** | B · Carbon `pro` | `src/projectbrain/gateway/oauth_service.py` |
| GES-11 | W1 · PG-W1-SERVICES | GES-02, 03, 05, 07, 08 | L | **true** | B · Carbon `pro` | `src/projectbrain/gateway/proxy.py` |
| GES-12 | W1 · SEQ | GES-06, GES-09 | M | **true** | B · Carbon `pro` | `src/projectbrain/server/routes/auth.py` |
| GES-13 | W1 · PG-W1-SERVICES | GES-03 | S | **true** | B · Carbon `pro` | `src/projectbrain/ai/runtime_settings.py` |
| GES-14 | W1 · PG-W1-SERVICES | GES-06 | S | **true** | B · Carbon `pro` | `src/projectbrain/server/routes/kb.py`, `src/projectbrain/graphify_engine/doc_scope_engine.py` |
| GES-15 | W1 · PG-W1-SERVICES | GES-04 | M | **true** | B · Carbon `pro` | `src/projectbrain/server/routes/sources.py`, `src/projectbrain/server/routes/plugins_v3.py`, `src/projectbrain/server/routes/qa_uat.py` |
| GES-16 | W1 · SEQ | GES-12 | M | false | C · `deepseek-v4.1-flash` | `tests/ges_helpers.py`, `tests/ges_mock_upstream.py`, `tests/test_ges_w1_foundation.py` |
| GES-20 | W2 · PG-W2-ROUTES | CP-1 | M | **true** | B · Carbon `pro` | `src/projectbrain/server/routes/oauth_broker.py` |
| GES-21 | W2 · PG-W2-ROUTES | CP-1 | M | **true** | B · Carbon `pro` | `src/projectbrain/server/routes/gateway_v1.py` |
| GES-22 | W2 · PG-W2-ROUTES | CP-1 | M | **true** | B · Carbon `pro` | `src/projectbrain/server/routes/pm_team.py` |
| GES-23 | W2 · PG-W2-ROUTES | CP-1 | M | **true** | B · Carbon `pro` | `src/projectbrain/server/routes/admin_gateway.py` |
| GES-25 | W2 · SEQ | GES-20, 21, 22, 23 | S | **true** | B · Carbon `pro` | `src/projectbrain/server/api.py` |
| GES-26 | W2 · SEQ | GES-11, GES-25 | S | false | B · Helium `inherit` | `src/projectbrain/ai/runtime_settings.py` |
| GES-27 | W2 · SEQ | GES-25, GES-26 | M | false | C · `lan/qwen4-coding` | `tests/test_ges_w2_routes.py` |
| GES-30 | W3 · PG-W3-UI | CP-2 | M | false | B · Helium `inherit` | `src/projectbrain/server/static/modules/admin_gateway_console.js` |
| GES-31 | W3 · PG-W3-UI | CP-2 | M | false | B · Helium `inherit` | `src/projectbrain/server/static/modules/pm_team_workbench.js` |
| GES-32 | W3 · PG-W3-UI | CP-2 | S | false | C · `lan/qwen4-coding` | `src/projectbrain/server/static/modules/audit_console.js` |
| GES-33 | W3 · PG-W3-UI | CP-2 | M | **true** | B · Carbon `pro` | `src/projectbrain/gateway/onboarding.py`, `src/projectbrain/server/routes/onboarding_hub.py` |
| GES-34 | W3 · SEQ | GES-30, 31, 32, 33 | M | false | B · Neon `pro` | `src/projectbrain/server/static/index.html`, `src/projectbrain/server/static/app.js`, `src/projectbrain/server/static/style.css`, `src/projectbrain/server/static/modules/persona_nav.js` |
| GES-35 | W3 · SEQ | GES-34 | S | false | C · `deepseek-v4.1-flash` | `tests/test_ges_w3_ui_onboarding.py` |
| GES-40 | W4 · PG-W4-TESTS | CP-3 | L | audited by GES-45 | C · `lan/qwen4-coding` | `tests/test_ges_hierarchical_iam.py` |
| GES-41 | W4 · PG-W4-TESTS | CP-3 | L | audited by GES-45 | C · `lan/qwen4-coding` | `tests/test_ges_oauth_broker.py` |
| GES-42 | W4 · PG-W4-TESTS | CP-3 | L | audited by GES-45 | C · `lan/qwen4-coding` | `tests/test_ges_gateway_proxy.py` |
| GES-43 | W4 · PG-W4-TESTS | CP-3 | L | audited by GES-45 | C · `deepseek-v4.1-flash` | `tests/test_ges_airgap_dlp_audit.py` |
| GES-49 | W4 · SEQ | GES-40, 41, 42, 43 | S | false | C · `deepseek-v4.1-flash` | `docs/reports/test_report.json` |
| GES-44 | W4 · PG-W4-AUDIT | GES-49 | S | read-only | B · Neon `pro` (code-reviewer) | `docs/reviews/ges-odc-gateway-ecosystem.review_signoff.md` |
| GES-45 | W4 · PG-W4-AUDIT | GES-49 | S | **true** | B · Carbon `pro` (security-auditor) | `docs/security/ges-odc-gateway-ecosystem.security_audit.md` |
| GES-46 | W4 · PG-W4-AUDIT | GES-49 | S | false | B · Neon `pro` | `deploy/ges/.env.ges.example`, `deploy/ges/projectbrain-ges.service`, `deploy/ges/nginx-ges.conf`, `deploy/ges/pf-lmstudio.anchor`, `deploy/ges/README.md`, `.gitignore` |
| GES-47 | W4 · SEQ | GES-44, GES-45, GES-46 | S–M | **true** | B · Carbon `pro` | Conditional. Only files named as Critical or High findings. One task, so no overlap. |
| GES-48 | W4 · SEQ | GES-47 | ops | — | Orchestrator and operator | No source files. Writes `docs/reports/ges-odc-deploy-smoke.md`. |

Per-wave ownership of shared files: `runtime_settings.py` is owned by GES-13 in Wave 1 and GES-26 in Wave 2. `auth.py` is owned by GES-12 only. `api.py` is owned by GES-25 only. The four SPA shell files are owned by GES-34 only.

### 4.4 Task Cards

**GES-01 — Core registration** (`security_impact=true`). Add the 11 table names to `_MASTER_ONLY_TABLES`. Add the prefix handling to `sanitize_project_db_name()`. Add the `EnvConfig` fields. Verify: `py_compile` on the three files; `$PY -m pytest tests/test_multi_db_and_branch_schema.py tests/test_migration_014_multidb.py -q` stays green with no env set; `PB_PROJECT_DB_PREFIX=pb_ges_proj_` makes `sanitize_project_db_name("ges-alpha")` start with `pb_ges_proj_ges_alpha_`.

**GES-02 — Schema, migration, transactions** (`security_impact=true`). Write migration `016` with the DDL of spec §4.2. Implement `db_tx.py` and `schema.py` (Section 2.1, 2.2). Verify: `py_compile`; in a scratch SQLite file, `ensure_gateway_schema()` twice in a row succeeds and `mcp_accounts` has the six columns; the `_migrations` table contains `016_...` after `db.connect()`.

**GES-03 — Gateway settings** (`security_impact=true`). Implement Section 2.3. Verify: `py_compile`; with `PB_ODC_LOCAL_ONLY=true` in the environment and `odc.local_only=0` in `auth_settings`, `is_odc_local_only()` is `True`; `update_gateway_settings({"audit_mode": "masked_preview"})` persists `gw.audit_mode`; `update_gateway_settings({"local_only": False})` raises `GatewaySettingsError(403)`.

**GES-04 — Validators** (`security_impact=true`). Implement Section 2.4 following `code-ges-gen/services/gateway-broker/src/security/validators.ts:273-364`. Verify: `py_compile`; a scratch script confirms the five blocked URLs from the Gherkin table are rejected and `http://192.168.80.50:1234/v1` is accepted; `validate_redirect_uri("https://evil.example/callback")` raises; `verify_pkce_s256` matches RFC 7636 appendix B.

**GES-05 — DLP** (`security_impact=true`). Port `masked_langfuse.py` and add the `projectbrain-token` rule. Implement Section 2.5. Verify: `py_compile`; a scratch script confirms the four secret samples from the Gherkin table return their rule IDs, `is_placeholder("AKIAIOSFODNN7EXAMPLE")` behaves as in the source, and `compile_custom_patterns` rejects `(a+)+$`.

**GES-06 — Presets** (`security_impact=true`). Implement Section 2.6 with the INV-03 matrix values copied literally. Verify: `py_compile`; a scratch script asserts each preset's capability tuple equals the spec row and `validate_quota_ceiling({"rpm_limit": 31}, {"max_rpm_limit": 30})` raises `PolicyViolation(403)`.

**GES-07 — Upstream pool**. Implement Section 2.7. Verify: `py_compile`; `pytest tests/test_ges_w1_foundation.py -k queue` after GES-16, or an `asyncio.run` scratch script showing `acquire()` raises `QueueFullError` beyond `max_queue_size` and round-robin ordering between two users.

**GES-08 — Quota**. Implement Section 2.8. Verify: `py_compile`; scratch check that `record_usage()` twice increments the same row on SQLite.

**GES-09 — Offboarding** (`security_impact=true`). Implement Section 2.9. Verify: `py_compile`; scratch script on SQLite seeds rows in the six credential tables, calls `offboard_user()`, and confirms every row is revoked and `mcp_accounts.token` starts with `__revoked__`.

**GES-10 — OAuth service** (`security_impact=true`). Implement Section 2.10. Verify: `py_compile`; scratch script runs code exchange, refresh, replay of the old refresh token (expects `invalid_grant` and family revoked), and device poll `pending` → `slow_down`.

**GES-11 — Proxy** (`security_impact=true`). Implement Section 2.11. Verify: `py_compile`; scratch check that `authenticate_gateway_request()` rejects a `?token=` query and accepts a valid `pb_gw_` header; `write_audit()` in `metadata_only` stores `NULL` for `input_json` and `output_json`.

**GES-12 — `auth.py` IAM extension** (`security_impact=true`). Apply the eleven edits in Section 2.13. Verify: `py_compile`; `$PY -m pytest tests/test_security_iam_v31.py tests/test_full_auth_system.py tests/test_mcp_auth.py -q` has the same pass count as the GATE-0 baseline; `PERSONA_CAPABILITIES["trainee"]` equals `("doc:read_approved", "onboarding:read", "copilot:ask")`.

**GES-13 — Air-gap lock in AI settings** (`security_impact=true`). Verify: `py_compile`; `$PY -m pytest tests/test_ai_provider_settings.py -q` stays green without `PB_ODC_LOCAL_ONLY`; with it set, `update_ai_settings({"provider": "openai"})` raises HTTP 403.

**GES-14 — Export capability and trainee scope** (`security_impact=true`). Verify: `py_compile`; `$PY -m pytest tests/test_kb_routes.py tests/test_doc_scope_engine.py -q` stays green.

**GES-15 — Connector and tracker lock** (`security_impact=true`). Verify: `py_compile`; `$PY -m pytest tests/test_tracker_bridges.py tests/test_qa_uat_routes.py tests/test_v3_plugin_integration.py -q` stays green.

**GES-16 — Wave 1 tests and shared fixtures**. `tests/ges_helpers.py` provides `make_ges_env(monkeypatch, tmp_path)` (SQLite Master DB, `PB_ODC_LOCAL_ONLY`, fixed `PB_SECRET_KEY`, `http://testserver` URLs), `seed_account(...)`, `login_session(...)`, and `ges_client` (Starlette `TestClient` over `create_app()`). `tests/ges_mock_upstream.py` runs an in-process ASGI upstream on `127.0.0.1` with an ephemeral port serving `/v1/models`, `/v1/chat/completions` (JSON and SSE) and `/v1/embeddings`, and counting requests. `tests/test_ges_w1_foundation.py` covers units from GES-02 to GES-09 (schema idempotency, settings precedence and lock, URL and PKCE validators, DLP rules, preset matrix and ceilings, queue, quota, offboarding). The four Wave 4 suites import `ges_helpers` and `ges_mock_upstream` by bare name (pytest's default `prepend` import mode puts `tests/` on `sys.path`). Verify: the new file passes and the CP-1 regression list in Section 7.2 is green.

**GES-20…GES-23 — Route modules** (`security_impact=true`). Implement Section 2.12. Each verifies with `py_compile` and an import check: `$PY -c "import projectbrain.server.routes.<module>"` with `OM_METADATA_BACKEND=sqlite`.

**GES-25 — `api.py` wiring** (`security_impact=true`). Apply the eleven edits in Section 2.13. Verify: `py_compile`; `$PY -c "from projectbrain.server.api import create_app; create_app()"` succeeds; `tests/test_e2e_v31_suite.py` stays green.

**GES-26 — Internal gateway hook**. Add the `gateway` provider branch to `_call_explicit_provider()`. Verify: `py_compile`; `tests/test_ai_provider_settings.py` and `tests/test_copilot_unified_and_qc_gen.py` stay green.

**GES-27 — Wave 2 route tests**. Route-level smoke tests with the mock upstream: full PKCE login and token exchange, device flow, `/pm/team/users` create and escalation rejection, `/admin/gateway/upstreams` register, test and alias, `/v1/models` and `/v1/chat/completions` (JSON and SSE). Verify: the file passes with `tests/test_mcp_http_transports.py tests/test_acceptance_e2e.py` as regression.

**GES-30…GES-32 — SPA modules**. Each module exports `init({workbench, container, route})` and `onActivate()`, calls only `/admin/gateway/*`, `/pm/team/*` or `/audit/*`, renders every dynamic string through `escapeHTML` or `PBWorkbench.renderSafeMarkdown`, and shows nothing when the endpoint returns 403. Verify: `node --check <file>`; the DOM ID check finds no duplicate `id` values.

**GES-33 — Onboarding service and routes** (`security_impact=true`). Implement Section 2.12 (`onboarding_hub.py`, `onboarding.py`). `include_token=true` is refused for `trainee`, `auditor` and `client`; every response carries `Cache-Control: no-store`; a tokenized download writes an `auth_audit_logs` row. Verify: `py_compile`; `$PY -c "import projectbrain.server.routes.onboarding_hub"`; after the module exists, `create_app()` exposes `GET /pm/projects/{project_id}/onboarding-kit`.

**GES-34 — SPA shell integration** (Neon). In `index.html`: add four `<a class="menu-link" data-route-link>` entries (`/app/admin/gateway`, `/app/pm/team`, `/app/admin/audit`, `/app/onboarding`) and four `<section class="tab-content" data-module="./modules/<name>.js">` blocks. In `app.js`: add the matching `ROUTES` entries with `modulePath`, keep the `adminOnly` flag on the gateway route, and bump `PB_MODULE_VERSION` to `3.3.0`. In `persona_nav.js`: add `trainee` and `auditor` to `PERSONA_META` and `PERSONA_PRIMARY_DOMAIN`. The existing `pm → /app/copilot` default is kept so `tests/test_ui_routing.py` stays green. In `style.css`: add the page styles. Verify: `node --check` on both JS files; a script compares every `data-tab` with a `section id`; `$PY -m pytest tests/test_ui_routing.py tests/test_portal_routes.py -q` stays green.

**GES-35 — Wave 3 tests**. Onboarding kit default mode contains no token; tokenized mode returns a `pb_pat_` once; `lockdown_mcp_note` is present; `tests/test_client_kit.py` stays green (the legacy `/client-kit/*` routes are unchanged).

**GES-40…GES-43 — Stage 4 suites** (the four files named in spec §7.5). Each test names its invariant in the test ID (`test_inv01_pm_cannot_assign_admin`). Positive and negative cases are required for every invariant.

**GES-46 — Deployment kit**. Contents are described in Section 8. `.gitignore` gains `!.env.ges.example`; `.env.ges` is already ignored by the existing `.env.*` rule. Verify: `git check-ignore -q .env.ges` returns 0 and `git check-ignore -q deploy/ges/.env.ges.example` returns 1; `systemd-analyze verify deploy/ges/projectbrain-ges.service` reports no errors (or a unit-file parse check); `nginx -t -c` on a temp wrapper is clean when Nginx is installed.

**GES-48 — Deployment and smoke**. Executed by the operator from the Ubuntu host following Section 8; the orchestrator records results in `docs/reports/ges-odc-deploy-smoke.md`.

---

## 5. 3-Stage Circuit Breaker Policy

| Stage | Trigger | Action |
| :--- | :--- | :--- |
| 1 · Retry in place | First failure (compile error, failing verification, scope drift) | Re-dispatch the same task to the same channel with one reasoning step raised. Channel C `deepseek-v4.1-flash` → `lan/qwen4-coding`. Channel B Helium → Neon `pro`. Channel B Carbon → Carbon `pro`, `xhigh`. The retry receives the failing command output and the task's file list. |
| 2 · Escalate | Second failure | Dispatch the `debugger` persona (Channel C `lan/qwen4-coding`, Channel B Neon `pro` `high`) to reproduce and isolate the cause with a minimal patch inside the task's file scope. Then re-run the task's verification. Any file outside scope is reverted before the fix continues. |
| 3 · Trip | Third failure, or a failure that touches `auth`, `rbac`, `secret`, `oauth`, `dlp` or `xss`, or a `security_impact=true` task failing twice | Hard trip. Channel B Carbon `pro` `xhigh` takes the task in a fresh context. The task's `parallel_group` stops dispatching new siblings. The orchestrator marks the task `blocked` through `client.py update --status blocked` and escalates to the human operator if Carbon also fails. |

- A tripped security task blocks its whole wave; later waves do not start until it is resolved or explicitly waived.
- A failed verification counts as a failure even when the builder reports success.
- Every stage change is logged with `client.py log --task <id> --message "circuit stage N: <cause>"`.

---

## 6. Integration Verification Checklist

Run at the checkpoint named in each row. `$PY` is the Wave 0 interpreter.

| # | Check | Command | Expected | At |
| :--- | :--- | :--- | :--- | :--- |
| I-01 | Existing IAM suite unchanged | `$PY -m pytest tests/test_security_iam_v31.py -q` | Same pass count as baseline; `test_canonical_persona_capabilities_matrix` and `test_q4_locked_option_a_unprofiled_reader_defaults_to_client` pass. | CP-1 |
| I-02 | Tenant prefix isolation | `$PY -c "import os; os.environ['PB_PROJECT_DB_PREFIX']='pb_ges_proj_'; from projectbrain.core.tenant_manager import sanitize_project_db_name as s; n=s('ges-alpha'); assert n.startswith('pb_ges_proj_') and len(n.encode())<=60; print(n)"` | Prints `pb_ges_proj_ges_alpha_<hash8>`. | CP-1 |
| I-03 | Master-only routing | `$PY -m pytest tests/test_multi_db_and_branch_schema.py -q` plus a scratch query showing `DB._analyze_route("SELECT * FROM gateway_keys")` resolves to master | Green; master. | CP-1 |
| I-04 | Schema idempotency | Call `ensure_gateway_schema()` twice on a temporary SQLite DB | No error; 11 tables; 6 columns on `mcp_accounts`. | CP-1 |
| I-05 | Air-gap on AI settings | `PUT /pm/ai-settings` with `provider=openai` while `PB_ODC_LOCAL_ONLY=true` | HTTP 403. | CP-1 |
| I-06 | Air-gap on connectors | `POST /sources/google_drive/ingest`, `POST /sources/web_crawler/ingest`, `POST /sources/webhook/github`, `POST /auth/register` | All HTTP 403. | CP-2 |
| I-07 | App boots with new routers | `OM_METADATA_BACKEND=sqlite $PY -c "from projectbrain.server.api import create_app; app=create_app(); print(sorted({r.path for r in app.routes if hasattr(r,'path')}))"` | Output contains `/oauth/token`, `/oauth/userinfo`, `/device`, `/pm/team/users`, `/admin/gateway/upstreams`, `/audit/gateway-logs`. | CP-2 |
| I-08 | `/v1` bypasses `rest_auth_middleware` | `GET /v1/models` without a header | HTTP 401 with OpenAI error envelope `invalid_token` (not the REST 401 `detail` shape). | CP-2 |
| I-09 | `/v1` rejects query and cookie tokens | `GET /v1/models?token=<valid>` and with `Cookie: pb_session=<valid>` | Both HTTP 401. | CP-2 |
| I-10 | OAuth strict headers | `GET /oauth/authorize?...` | CSP contains `default-src 'none'` and a nonce; `Cache-Control: no-store`; `X-Frame-Options: DENY`. | CP-2 |
| I-11 | PKCE wire format | Full flow against the mock upstream: authorize → login → 302 with `code=pbac_` → `POST /oauth/token` | Response has `access_token` starting `pb_gw_`, `token_type: Bearer`, `expires_in: 28800`, `refresh_token` starting `pbrt_`, `gateway_url`, non-null `user.email`, `models`. | CP-2 |
| I-12 | Reader stream route | `trainee` calls `POST /pm/search/stream` | HTTP 200 `text/event-stream`. | CP-2 |
| I-13 | Offboarding kill switch | Offboard a user holding one of each credential, then use each credential | Every call returns HTTP 401; refresh returns HTTP 400 `invalid_grant`; in-flight stream cancelled within 500 ms. | CP-2 |
| I-14 | Trainee and auditor export block | `POST /kb/export`, `GET /kb/exports/list`, `GET /kb/exports/download` as `trainee` and `auditor` | All HTTP 403. | CP-2 |
| I-15 | SPA wiring | `$PY -m pytest tests/test_ui_routing.py tests/test_portal_routes.py -q`; every new `data-tab` has a matching `section id`; every `data-module` file exists | Green; no missing IDs or modules. | CP-3 |
| I-16 | Onboarding kit hygiene | Default kit contains the literal `${PB_MCP_TOKEN}` and no `pb_pat_`; `include_token=true` as `trainee` | HTTP 200 without a token; HTTP 403 for the trainee. | CP-3 |
| I-17 | Four Stage 4 suites | `$PY -m pytest tests/test_ges_hierarchical_iam.py tests/test_ges_oauth_broker.py tests/test_ges_gateway_proxy.py tests/test_ges_airgap_dlp_audit.py -q` | All pass; every invariant INV-01…INV-12 has a positive and a negative test. | CP-4 |
| I-18 | Full regression | `$PY -m pytest -q` | 0 failures; pass count equals baseline plus the new tests. | CP-4 |
| I-19 | Deployment smoke | Commands in Section 8.6 | All expected statuses match. | CP-4 |

---

## 7. Execution Notes

### 7.1 Wave 0 pre-flight (GATE-0)

1. Confirm `git branch --show-current` prints `develop-ges` and the tree is clean apart from the spec and this plan.
2. Provision the test interpreter, because the system `python3` has no `pytest` or `httpx`: `uv venv .venv && uv pip install --python .venv/bin/python -e . pytest httpx`. Confirm `.venv` is git-ignored.
3. Record the baseline: `$PY -m pytest -q` pass, skip and fail counts. Later checkpoints compare against these numbers.
4. `client.py preflight` to confirm Channel B and Channel C are reachable.

### 7.2 Regression list per checkpoint

- **CP-1**: `test_security_iam_v31.py`, `test_full_auth_system.py`, `test_mcp_auth.py`, `test_multi_db_and_branch_schema.py`, `test_migration_014_multidb.py`, `test_ai_provider_settings.py`, `test_kb_routes.py`, `test_doc_scope_engine.py`, `test_tracker_bridges.py`, `test_qa_uat_routes.py`, `test_v3_plugin_integration.py`, `test_ges_w1_foundation.py`.
- **CP-2**: CP-1 list plus `test_e2e_v31_suite.py`, `test_acceptance_e2e.py`, `test_mcp_http_transports.py`, `test_copilot_unified_and_qc_gen.py`, `test_ges_w2_routes.py`.
- **CP-3**: `test_ui_routing.py`, `test_portal_routes.py`, `test_client_kit.py`, `test_ges_w3_ui_onboarding.py`.
- **CP-4**: full suite.

### 7.3 Commit plan

One conventional commit per task, in dependency order, for example `feat(gateway): add ODC role presets and delegation validators`, `security(auth): add trainee/auditor presets and disabled-account kill switch`, `feat(ui): add gateway console, PM team workbench and onboarding hub`. Deployment files are committed separately as `chore(deploy): add GES Option A deployment kit`.

---

## 8. Option A Deployment Plan

### 8.1 Targets

| Parameter | Value |
| :--- | :--- |
| Host / port | `192.168.80.70:8090` (uvicorn on `0.0.0.0:8090`, or `127.0.0.1:8090` behind Nginx) |
| Code | `/opt/projectbrain-ges/repo` on branch `develop-ges`, virtualenv `/opt/projectbrain-ges/.venv` |
| Master DB | `projectbrain_ges` on `127.0.0.1:5432` (existing `projectbrain-postgres`, PostgreSQL 16 + pgvector + pg_trgm) |
| Tenant DBs | `pb_ges_proj_<slug>_<hash8>` via `PB_PROJECT_DB_PREFIX=pb_ges_proj_` |
| Upstream | Mac Mini LM Studio `http://<MAC_MINI_LAN_IP>:1234/v1` |
| Workers | `--workers 1` (single event loop; in-memory queue and limiter state) |

### 8.2 PostgreSQL

```sql
CREATE DATABASE projectbrain_ges OWNER postgres;
\c projectbrain_ges
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
```

The `projectbrain` database and its `pb_proj_*` tenant databases are not touched. Migration `016` runs automatically on first start.

### 8.3 Environment file `.env.ges` (git-ignored)

Template: `deploy/ges/.env.ges.example`. The real file lives at `/opt/projectbrain-ges/.env.ges` with mode `0600`.

```dotenv
OM_METADATA_BACKEND=postgres
OM_PG_HOST=127.0.0.1
OM_PG_PORT=5432
OM_PG_DB=projectbrain_ges
OM_PG_USER=postgres
OM_PG_PASSWORD=<CHANGE_ME>
PB_PROJECT_DB_PREFIX=pb_ges_proj_
PB_PUBLIC_BASE_URL=http://192.168.80.70:8090
PB_PUBLIC_GATEWAY_URL=http://192.168.80.70:8090/v1
PB_ODC_LOCAL_ONLY=true
PB_ALLOW_REGISTRATION=false
PB_REQUIRE_REST_AUTH=true
PB_SECRET_KEY=<openssl rand -hex 32>
PB_GATEWAY_BLOCK_SECRETS=true
PB_GATEWAY_AUDIT_MODE=metadata_only
PB_GATEWAY_AUDIT_PREVIEW_CHARS=2000
PB_AUDIT_RETENTION_DAYS=30
PB_OAUTH_ACCESS_TOKEN_TTL_SECONDS=28800
PB_OAUTH_REFRESH_TOKEN_TTL_SECONDS=2592000
PB_OAUTH_ALLOW_DEVICE_FLOW=true
PB_OAUTH_FALLBACK_EMAIL_DOMAIN=odc.local
PB_ALLOWED_UPSTREAM_HOSTS=
PB_TRUSTED_PROXIES=127.0.0.1
PB_NO_PROXY=localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12
```

`.gitignore` already matches `.env.ges` through `.env.*`. GES-46 adds `!.env.ges.example` so the template can be committed.

### 8.4 systemd unit `deploy/ges/projectbrain-ges.service`

```ini
[Unit]
Description=Project-Brain GES ODC Gateway (:8090)
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
Type=simple
User=projectbrain
WorkingDirectory=/opt/projectbrain-ges/repo
EnvironmentFile=/opt/projectbrain-ges/.env.ges
ExecStart=/opt/projectbrain-ges/.venv/bin/uvicorn projectbrain.server.api:create_app --factory --host 0.0.0.0 --port 8090 --workers 1 --no-access-log --timeout-keep-alive 300
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/opt/projectbrain-ges
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

`--no-access-log` keeps Bearer tokens and `?token=` attempts out of the uvicorn log.

### 8.5 Mac Mini LM Studio and `pf`

**LM Studio**: in the Server tab enable *Serve on Local Network*, keep port `1234`, disable CORS (only Project-Brain calls the server), load the models to expose, and note the Mac Mini LAN address.

**`deploy/ges/pf-lmstudio.anchor`**

```pf
# /etc/pf.anchors/com.ges.lmstudio
# Allow the Project-Brain host and local tooling only.
pass in quick proto tcp from 192.168.80.70 to any port 1234 keep state
pass in quick proto tcp from 127.0.0.1 to any port 1234 keep state
block drop in quick proto tcp from any to any port 1234
```

**Activation**: add these two lines to `/etc/pf.conf` before the default pass rules, then run `sudo pfctl -f /etc/pf.conf`.

```
anchor "com.ges.lmstudio"
load anchor "com.ges.lmstudio" from "/etc/pf.anchors/com.ges.lmstudio"
```

**Verification**: `sudo pfctl -sr | grep 1234` shows the three rules; `curl -m 5 http://<MAC_MINI_IP>:1234/v1/models` succeeds from `192.168.80.70` and times out from a developer workstation.

### 8.6 Deployment and smoke test steps

```bash
# 1. Install code and environment
sudo mkdir -p /opt/projectbrain-ges && sudo git clone <repo-url> /opt/projectbrain-ges/repo
cd /opt/projectbrain-ges/repo && sudo git checkout develop-ges
sudo uv venv /opt/projectbrain-ges/.venv && sudo uv pip install --python /opt/projectbrain-ges/.venv/bin/python -e /opt/projectbrain-ges/repo
sudo cp deploy/ges/.env.ges.example /opt/projectbrain-ges/.env.ges && sudo chmod 600 /opt/projectbrain-ges/.env.ges   # then edit secrets

# 2. Start
sudo cp deploy/ges/projectbrain-ges.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now projectbrain-ges
journalctl -u projectbrain-ges -n 50 --no-pager

# 3. Health and air-gap
curl -s http://192.168.80.70:8090/health
curl -s http://192.168.80.70:8090/auth/config                              # "allow_registration": false
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://192.168.80.70:8090/auth/register -H 'Content-Type: application/json' -d '{"username":"x1","password":"Password!123","role":"admin"}'   # 403

# 4. Day-0 admin bootstrap: log in, rotate the admin password and the pb_tok_admin seed token
curl -s -c /tmp/ges.jar -X POST http://192.168.80.70:8090/auth/login -H 'Content-Type: application/json' -d '{"identifier":"admin","password":"<CURRENT>"}'
curl -s -b /tmp/ges.jar -X POST http://192.168.80.70:8090/auth/accounts/admin/rotate-token

# 5. Register and probe the Mac Mini upstream, then create aliases
ADMIN_TOKEN=<rotated pb_pat_*>
H="Authorization: Bearer $ADMIN_TOKEN"
curl -s -X POST http://192.168.80.70:8090/admin/gateway/upstreams -H "$H" -H 'Content-Type: application/json' \
  -d '{"upstream_id":"macmini-m5","display_name":"Mac Mini M5 Pro LM Studio","base_url":"http://<MAC_MINI_IP>:1234/v1","max_concurrent_requests":2,"max_queue_size":20}'
curl -s -X POST http://192.168.80.70:8090/admin/gateway/upstreams/macmini-m5/test -H "$H"
curl -s -X POST http://192.168.80.70:8090/admin/gateway/upstreams/macmini-m5/sync-models -H "$H"
curl -s -X POST http://192.168.80.70:8090/admin/gateway/models -H "$H" -H 'Content-Type: application/json' \
  -d '{"alias_id":"ges-coder-fast","display_name":"GES Coder Fast","upstream_id":"macmini-m5","upstream_model_name":"<raw model id from sync-models>"}'
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://192.168.80.70:8090/admin/gateway/upstreams -H "$H" -H 'Content-Type: application/json' \
  -d '{"upstream_id":"bad","display_name":"blocked","base_url":"https://api.openai.com/v1"}'   # 400 (air-gap)
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://192.168.80.70:8090/sources/google_drive/ingest -H "$H"   # 403

# 6. Project policy and a developer key
curl -s -X PUT http://192.168.80.70:8090/admin/gateway/project-policies/ges-alpha -H "$H" -H 'Content-Type: application/json' \
  -d '{"allowed_models":["ges-coder-fast"],"max_rpm_limit":30,"max_tpm_limit":100000,"max_daily_token_limit":1000000,"max_key_ttl_days":30}'
curl -s -X POST http://192.168.80.70:8090/pm/team/users/dev_01/keys -H "$H" -H 'Content-Type: application/json' -d '{"key_type":"pat","project_id":"ges-alpha","ttl_days":30}'

# 7. Inference through the gateway
DEV_TOKEN=<pb_pat_ from step 6>
curl -s http://192.168.80.70:8090/v1/models -H "Authorization: Bearer $DEV_TOKEN"          # lists ges-coder-fast only
curl -s -N http://192.168.80.70:8090/v1/chat/completions -H "Authorization: Bearer $DEV_TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"ges-coder-fast","stream":true,"messages":[{"role":"user","content":"Say hello."}]}'
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.80.70:8090/v1/models?token=$DEV_TOKEN   # 401

# 8. CodeVista device flow from a workstation
codevista login --device --gateway-url http://192.168.80.70:8090
codevista whoami && codevista auth status --verify
```

Record the status codes in `docs/reports/ges-odc-deploy-smoke.md`.

### 8.7 Nginx (optional, `deploy/ges/nginx-ges.conf`)

Terminate internal TLS, forward `X-Forwarded-For` and `X-Forwarded-Proto`, restrict `8090` to the ODC LAN, and set `proxy_buffering off; proxy_read_timeout 300s;` on `/v1/chat/completions`, `/mcp`, `/mcp-http` and `/pm/search/stream`. With Nginx in front, bind uvicorn to `127.0.0.1:8090` and keep `PB_TRUSTED_PROXIES=127.0.0.1`.

### 8.8 Rollback

`sudo systemctl stop projectbrain-ges && sudo systemctl disable projectbrain-ges`, then redeploy the previous revision. The `:8080` instance, the `projectbrain` database and the `pb_proj_*` tenant databases are never modified by this deployment.

---

## 9. Risks

| Risk | Level | Mitigation |
| :--- | :---: | :--- |
| `auth.py` persona changes break the 9 existing `test_security_iam_v31.py` tests | High | GES-12 is the only owner of `auth.py`; the existing seven persona tuples are not edited; I-01 runs at CP-1. |
| Atomic transactions silently not atomic on PostgreSQL (`db.transaction()` is a pass-through) | High | All multi-statement writes go through `db_tx.atomic_txn()`; GES-41 includes a concurrency test for refresh rotation; GES-45 checks that no gateway code calls `db.transaction()` directly. |
| `PB_PROJECT_DB_PREFIX` changes existing tenant DB names | High | Default stays `pb_proj_`; GATE-0 and CP-1 run the two tenant naming tests; only `.env.ges` sets the prefix. |
| BaseHTTPMiddleware breaks `/v1` SSE streaming | High | `_GatewayAsgiMiddleware` is pure ASGI and added outside the Starlette middleware stack (F-3). |
| In-memory queue and limiter state is wrong with several workers | Medium | Unit runs `--workers 1`; documented in Section 8.1. |
| Shared-file conflicts between waves | Medium | Per-wave single owner (Section 4.3); `api.py` pre-registers `onboarding_hub` so Wave 3 does not reopen it. |
| Mock upstream and real LM Studio differ in SSE framing | Medium | The mock emits the same `data: {...}\n\n` frames and a final `usage` chunk; the first deployment smoke test includes a streaming call. |
| DLP false positives block legitimate code | Medium | Mask-only rules stay non-blocking; only the spec's blocking rules return HTTP 400; the project policy can add custom non-blocking patterns. |
