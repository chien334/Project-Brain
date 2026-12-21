# Architectural Plan: M8 v2 Hindsight-Inspired Self-Learning Engine

> **Plan ID**: `PLAN-M8V2`
> **Feature ID**: `m8-v2-hindsight-self-learning`
> **Input Spec**: `docs/specs/m8-v2-hindsight-self-learning.spec.md` (`SPEC-M8V2-SELF-LEARNING`, v1.0)
> **Target Branch**: `feat/m8-v2-hindsight-self-learning` (`/home/andrew/Documents/local-device/Project-Brain`)
> **Status**: `READY FOR STAGE 3 EXECUTION (workflow-build)`
> **Channel Note**: `opencode-go/*` cloud weekly allowance is currently exhausted (`429`). Execute via Channel B (`invoke_subagent` — Helium `inherit` for `<= 3` non-security files, Neon `pro` for `>= 4` files / complex logic, Carbon `pro` for Rule 1 security lock) and optional local `$0.00` `lan/qwen4-coding` for eligible non-security bounded slices.

---

## 0. Grounded Verification Findings Incorporated into This Plan

Two live-codebase discoveries refined the Stage 1 file map so Wave 1/2 builders avoid runtime migration errors and import cycles:

1. **`tenant_manager.py` Tuple Placement (`_V2_PROJECT_ROOT_STATEMENTS`, NOT `_TENANT_COMMON_STATEMENTS`)**:
   - In `src/projectbrain/core/tenant_manager.py`, existing M8 tables (`ai_feedback_records` at line 1013, `learned_knowledge_rules` at line 1080, `learned_rule_applications` at line 1088, `learned_rule_votes` at line 1101) live inside **`_V2_PROJECT_ROOT_STATEMENTS`** (lines 742–1167), which is unpacked into `_ROOT_ONLY_STATEMENTS` (line 1234) and run by `_ensure_v2_project_root_tables_sqlite` / `_pg` (lines 1925–1963), called from `core/db.py` lines 523, 1782, and 1788.
   - Placing the 5 new tables inside `_V2_PROJECT_ROOT_STATEMENTS` prevents duplicating project-root tables across non-root branch schemas in multi-DB PostgreSQL mode and guarantees upgraded existing DBs receive them.
   - **Critical ordering for `idx_rule_apps_episode`**: `core/db.py:run_migrations()` executes `017_m8_v2_self_learning.sql` directly on startup. Do **NOT** put `CREATE INDEX idx_rule_apps_episode` inside `017_m8_v2_self_learning.sql` (because `episode_id` does not yet exist on legacy DBs). Document the two `ALTER TABLE` columns in a header comment in `017_m8_v2_self_learning.sql` (matching `016_ges_odc_gateway_ecosystem.sql`), and run `_ensure_m8v2_columns_sqlite` / `_pg` **between** `table_stmts` and `index_stmts` inside `_ensure_v2_project_root_tables_sqlite` / `_pg`.
2. **`master_projects` Primary Key & `security_guards.py` Wave Placement**:
   - In `012_master_project_branch_catalog.sql`, the PK column of `master_projects` is **`project_id`** (not `id`).
   - `strip_memory_echo_blocks(text)` belongs in `src/projectbrain/server/security_guards.py` (which imports only stdlib, `fastapi.HTTPException`, and optional `defusedxml` — zero internal imports). Assign `server/security_guards.py` to **Wave 1 `BUILD-02`** so both `memory/hsg.py` and `mistake_consolidator.py` / `living_pitfalls.py` share one acyclic canonical sanitizer.
3. **Cohesive Split of Consolidation vs. Living Pitfalls**:
   - `BUILD-03` creates two strictly acyclic modules: `living_pitfalls.py` (zero dependency on `mistake_consolidator.py`) and `mistake_consolidator.py` (imports `living_pitfalls.sync_project_pitfalls_page`).
4. **No Double-Decay on `review_feedback` Approval**:
   - In `learning_engine.py:1562`, `review_feedback` currently calls `_apply_bounded_salience_decay` (`-0.2`, floor `0.1`). In M8 v2, Step 3 calls `quarantine_mistake_memories(..., reason="review_approved_correction", superseded_by=rule_code, salience_decay_step=NEGATIVE_SALIENCE_DECAY_STEP, salience_floor=NEGATIVE_SALIENCE_FLOOR)` **in place of** calling both helpers sequentially, so `meta.prev_salience` records the true pre-quarantine salience and `restore_quarantined_memory` reverses accurately.
5. **Auth Carve-Out Routing Rule (Rule 1)**:
   - `BUILD-05` modifies `server/api.py` (`rest_auth_middleware` carve-out removing `/client-kit/reports/` from the unauthenticated `/client-kit/*` bypass + `_CLIENT_ALLOWED_GET_EXACT` + `lifespan`). Keep `BUILD-05` exclusively on Channel B AGY (`gemini-4-neon` `pro`; never `lan/qwen4-coding`), and lock Stage 6 `SEC-M8V2` to `gemini-4-carbon` (`pro`, `high`).

---

## 1. System Topology & Exact Contracts

### 1.1 Strictly Acyclic Import Graph

```mermaid
flowchart TD
    SG["server/security_guards.py\n(+strip_memory_echo_blocks)"]
    VC["graphify_engine/v31_contracts.py\n(+MistakeSignalObserver)"]
    DB["core/db.py + core/tenant_manager.py\n(+5 root tables, +episode_id/score)"]

    DEC["memory/decay.py\n(negative feedback_score damping)"]
    HSG["memory/hsg.py\n(quarantine/restore, echo strip)"]
    LP["graphify_engine/living_pitfalls.py [NEW]\n(delta_ops, partition_retracted, sync/get)"]
    LE["graphify_engine/learning_engine.py\n(pending LR-n, observer hooks, app_id/score)"]
    MC["graphify_engine/mistake_consolidator.py [NEW]\n(SQLMistakeSignalObserver, ingest, consolidate, loop)"]

    PLUG["plugins/builtins/brain_consumer_plugins.py\n(Oracle & RCA observer hooks)"]
    RS["ai/runtime_settings.py\n(record_ai_episode, rule app enrichment)"]
    RL["server/routes/learning.py"]
    RCK["server/routes/client_kit.py"]
    API["server/api.py\n(lifespan loop, /client-kit/reports/ carve-out)"]
    MCP["ai/mcp.py\n(get_project_pitfalls, report_mistake)"]
    UI["server/static/modules/learning_hub.js\n(proposed, observations, pitfalls)"]

    DB --> DEC
    DB --> HSG
    SG --> HSG
    DB --> LP
    SG --> LP
    DB --> LE
    SG --> LE
    VC --> LE
    HSG --> LE
    VC --> MC
    SG --> MC
    DB --> MC
    HSG --> MC
    DEC --> MC
    LP --> MC
    LE --> MC
    VC --> PLUG
    DB --> RS
    VC --> RS
    MC --> RL
    LE --> RL
    MC --> RCK
    MC --> API
    MC --> MCP
    LP --> MCP
    RL --> UI
```

**Cycle Check**:
- `learning_engine.py` imports `v31_contracts` + `memory.hsg` + `server.security_guards` — **NEVER** imports `mistake_consolidator` or `living_pitfalls`.
- `mistake_consolidator.py` imports `gateway.proxy.invoke_internal_chat` **lazily inside the async LLM helper** so there is zero eager import cycle with `gateway.proxy`.
- `living_pitfalls.py` imports only `core.db`, `core.tenant_manager`, `server.security_guards` (plus stdlib).
- `ai/runtime_settings.py` writes `ai_episodes` & updates `learned_rule_applications` directly via `core.db` + `tenant_context` and notifies `v31_contracts.get_mistake_signal_observer()` — **NEVER** imports `mistake_consolidator` or `learning_engine`.
- `plugins/builtins/brain_consumer_plugins.py` notifies `v31_contracts.get_mistake_signal_observer()` only — **NEVER** imports `mistake_consolidator`.

### 1.2 Database Schema Summary (`017_m8_v2_self_learning.sql` + `core/db.py` + `core/tenant_manager.py`)

All 5 new tables are **dual-compatible SQLite 3 / PostgreSQL 16**, **zero `FOREIGN KEY`**, **zero dialect-specific types** (`BIGINT` epoch ms, `TEXT` JSON strings, `INTEGER`, `REAL`):

| Table | Scope | Key Columns & Indexes |
| :--- | :--- | :--- |
| `ai_episodes` | `_PROJECT_ROOT_TABLES` & `_V2_PROJECT_ROOT_STATEMENTS` | `episode_id TEXT PK`, `project_id`, `source_id`, `branch`, `query_hash` (32-hex SHA-256 prefix, NO raw query), `retrieved_memory_ids TEXT`, `applied_rule_ids TEXT`, `provider_used`, `model_used`, `fallback_reason TEXT`, `outcome`, `source_surface`, `actor_username`, `visibility`, `created_at BIGINT`. Indexes: `idx_ai_episodes_proj_ts`, `idx_ai_episodes_query_hash`, `idx_ai_episodes_outcome`. |
| `mistake_episodes` | `_PROJECT_ROOT_TABLES` & `_V2_PROJECT_ROOT_STATEMENTS` | `mistake_id TEXT PK`, `project_id`, `source_id`, `branch`, `episode_id`, `signal_source`, `claim_type`, `source_surface`, `doc_key`, `subject`, `facet`, `summary`, `method_and_evidence`, `rejected_alternative`, `source_memory_ids TEXT`, `severity`, `visibility`, `status`, `actor_username`, `dedup_hash`, `occurred_at BIGINT`, `created_at BIGINT`. Indexes: `idx_mistake_ep_proj_status`, `idx_mistake_ep_subject_facet`, `idx_mistake_ep_dedup`. |
| `mistake_observations` | `_PROJECT_ROOT_TABLES` & `_V2_PROJECT_ROOT_STATEMENTS` | `observation_id TEXT PK`, `project_id`, `source_id` (default `'__shared__'`), `branch`, `subject`, `facet`, `statement`, `proof_count INTEGER`, `source_episode_ids TEXT`, `source_memory_ids TEXT`, `status`, `visibility`, `severity`, `proposed_rule_id`, `simhash`, `occurred_start BIGINT`, `occurred_end BIGINT`, `updated_at BIGINT`. Indexes: `idx_mistake_obs_proj_status`, `idx_mistake_obs_subj_facet`. |
| `mistake_observation_history` | `_PROJECT_ROOT_TABLES` & `_V2_PROJECT_ROOT_STATEMENTS` | `history_id TEXT PK`, `project_id`, `observation_id`, `previous_statement`, `new_statement`, `relation`, `trigger_mistake_id`, `recorded_at BIGINT`. Index: `idx_mistake_obs_hist_obs`. |
| `project_living_pages` | `_PROJECT_ROOT_TABLES` & `_V2_PROJECT_ROOT_STATEMENTS` | `page_id TEXT PK`, `project_id`, `source_id` (default `'__shared__'`), `branch`, `slug`, `title`, `content_md`, `blocks_json`, `based_on_observation_ids`, `version INTEGER`, `visibility`, `updated_at BIGINT`, `UNIQUE(project_id, source_id, branch, slug)`. Index: `idx_living_pages_proj_slug`. |
| `learned_rule_applications` *(column upgrade)* | `_V2_PROJECT_ROOT_STATEMENTS` + `_ensure_m8v2_columns_{sqlite,pg}` | Append `episode_id TEXT` and `score REAL` (nullable). Index `idx_rule_apps_episode` on `(project_id, episode_id)` placed inside `_V2_PROJECT_ROOT_STATEMENTS` (NOT in `017_*.sql`) and executed after column upgrade. |

Exact column definitions match Spec §4.1–§4.6 verbatim.

### 1.3 Cross-Module Function Signatures & Exact Contracts

#### `BUILD-01` (`017_m8_v2_self_learning.sql`, `core/db.py`, `core/tenant_manager.py`)
- `core/db.py`: append `("ai_episodes", "mistake_episodes", "mistake_observations", "mistake_observation_history", "project_living_pages")` to `_PROJECT_ROOT_TABLES` (after `"document_working_set_items"`, line 85). Do NOT touch `_MASTER_ONLY_TABLES`.
- `core/tenant_manager.py`:
  - Add `episode_id TEXT` and `score REAL` to `CREATE TABLE IF NOT EXISTS learned_rule_applications (...)` (lines 1088–1097).
  - Append all 5 new `CREATE TABLE IF NOT EXISTS ...` and `CREATE INDEX IF NOT EXISTS ...` statements (plus `idx_rule_apps_episode`) to `_V2_PROJECT_ROOT_STATEMENTS` (after line 1166).
  - Define module-level tuple `_M8V2_RULE_APP_COLUMNS: Tuple[Tuple[str, str], ...] = (("episode_id", "TEXT"), ("score", "REAL"))`.
  - Add methods on `TenantManager`:
    - `_ensure_m8v2_columns_sqlite(self, conn: sqlite3.Connection) -> None`
    - `_ensure_m8v2_columns_pg(self, cur: Any) -> None`
    - `_ensure_m8v2_columns_on_conn(self, conn: Any, is_pg: bool) -> None`
  - Call `self._ensure_m8v2_columns_sqlite(conn)` inside `_ensure_v2_project_root_tables_sqlite` (right before `for stmt in index_stmts:`) and `self._ensure_m8v2_columns_pg(cur)` inside `_ensure_v2_project_root_tables_pg` (right before `for stmt in index_stmts:`).
- `migrations/017_m8_v2_self_learning.sql`: Header comment documenting `learned_rule_applications.(episode_id, score)` + exact 5 `CREATE TABLE IF NOT EXISTS` statements and their indexes (excluding `idx_rule_apps_episode`).

#### `BUILD-02` (`v31_contracts.py`, `security_guards.py`, `memory/hsg.py`, `memory/decay.py`)
- `src/projectbrain/graphify_engine/v31_contracts.py`:
  - `class MistakeSignalObserver(ABC)` with abstract `record_mistake_signal(self, *, project_id: str, signal_source: str, summary: str, subject: str = "general", facet: str = "behavior", claim_type: str = "agent_claim", method_and_evidence: str = "", rejected_alternative: str = "", source_memory_ids: Optional[List[str]] = None, episode_id: Optional[str] = None, source_surface: str = "mcp_tool", source_id: str = "__default__", branch: str = "main", doc_key: Optional[str] = None, severity: str = "medium", visibility: str = "internal", actor_username: Optional[str] = None, occurred_at: Optional[int] = None) -> Optional[str]`
  - `class NoOpMistakeSignalObserver(MistakeSignalObserver)` returning `None`.
  - `register_mistake_signal_observer(observer: Optional[MistakeSignalObserver]) -> Optional[MistakeSignalObserver]`
  - `get_mistake_signal_observer() -> MistakeSignalObserver` (always returns observer or `_NOOP_MISTAKE_SIGNAL_OBSERVER`).
  - Reset `_mistake_signal_observer = None` in `reset_v31_contracts()`; export all 4 symbols in `__all__`.
- `src/projectbrain/server/security_guards.py`:
  - `strip_memory_echo_blocks(text: str) -> str`
  - Reads `os.getenv("PB_M8_ECHO_STRIP_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")`; if disabled, returns original string (or `""` for `None`).
  - Strips full matched blocks (case-insensitive, `re.DOTALL`): `<pb_learned_rules_[^>]+>.*?</pb_learned_rules_[^>]+>`, `<pb_doc_nonce_[^>]+>.*?</pb_doc_nonce_[^>]+>`, `<pb_pitfalls_[^>]+>.*?</pb_pitfalls_[^>]+>`, `<hindsight_memory(?:\s[^>]*)?>.*?</hindsight_memory>`, `\[BEGIN LEARNED_RULES[^\]]*\].*?\[END LEARNED_RULES[^\]]*\]`.
  - Strips stray unclosed opening/closing tags matching `<\/?(?:pb_(?:learned_rules|doc_nonce|pitfalls)[^>]*|hindsight_memory(?:\s[^>]*)?)>` and `\[(?:BEGIN|END)\s+LEARNED_RULES[^\]]*\]`.
  - Collapses `\n{3,}` → `\n\n` and `.strip()`.
- `src/projectbrain/memory/hsg.py`:
  - In `add_hsg_memory(...)`: sanitize `content = strip_memory_echo_blocks(content)` near the top before `compute_simhash`, `chunk_text`, `extract_essence`, and `embed_multi_sector` (import from `..server.security_guards`).
  - In `_memory_passes_learned_rule_quarantine(...)` (line 1063, **before** `if not is_rule: return True`):
    ```python
    if m_meta.get("invalidated") is True or bool(str(m_meta.get("superseded_by") or "").strip()):
        return False
    ```
  - Add `quarantine_mistake_memories(project_id: str, memory_ids: Sequence[str], *, reason: str, superseded_by: Optional[str] = None, feedback_score_delta: Optional[float] = None, salience_decay_step: float = 0.2, salience_floor: float = 0.1, actor_username: str = "system_learner", branch: str = "main", source_id: str = "__default__") -> Dict[str, Any]`
    - Returns `{"project_id": proj, "quarantined_ids": [...], "skipped_ids": [...], "count": len(quarantined_ids), "details": [{"memory_id", "old_salience", "new_salience", "old_feedback_score", "new_feedback_score"}]}`.
    - Sets `meta.prev_feedback_score` and `meta.prev_salience` **only if absent** (idempotent across repeated calls).
    - Reads default penalty from `float(os.getenv("PB_M8_FEEDBACK_SCORE_PENALTY", "1.0"))` (`> 0`). Never deletes rows. Calls `invalidate_source_query_cache(proj)` once if `quarantined_ids` is non-empty.
  - Add `restore_quarantined_memory(project_id: str, memory_id: str, *, actor_username: str, reason: str = "manual_restore", branch: str = "main", source_id: str = "__default__") -> Dict[str, Any]`
    - Raises `LookupError` if not found.
    - Clears `invalidated`, `invalidation_reason`, `invalidated_at`, `invalidated_by`, `superseded_by`; records `restored_at`, `restored_by`, `restore_reason`.
    - Restores & pops `prev_feedback_score` / `prev_salience` when present.
    - Calls `invalidate_source_query_cache(proj)` and `get_audit_hook().record_audit(entity_type="memory", entity_key=memory_id, action="restore_quarantined_memory", ...)` (lazy import from `..graphify_engine.v31_contracts` to keep import order clean).
    - Returns `{"project_id": proj, "memory_id": memory_id, "restored": True, "feedback_score": new_fs, "salience": new_sal, "audit_id": audit_id}`.
- `src/projectbrain/memory/decay.py`:
  - Update `apply_decay()` lines 151–152:
    ```python
    raw_fs = float(dict_m.get("coactivations") or dict_m.get("feedback_score") or 0.0)
    base_sal = float(dict_m["salience"] if dict_m["salience"] is not None else 0.5)
    if raw_fs >= 0.0:
        sal = max(0.0, min(1.0, base_sal * (1.0 + math.log1p(raw_fs))))
    else:
        sal = max(0.05, min(1.0, base_sal / (1.0 + math.log1p(abs(raw_fs)))))
    ```

#### `BUILD-03` (`graphify_engine/living_pitfalls.py` [new], `graphify_engine/mistake_consolidator.py` [new])
- `src/projectbrain/graphify_engine/living_pitfalls.py`:
  - `partition_retracted(blocks: Sequence[Dict[str, Any]], observation_status_map: Mapping[str, str]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]`
    - Returns `(valid_blocks, retracted_blocks, grounding_gone)`.
    - A block is retracted if any ID in `based_on_observation_ids` maps to a status other than `"active"` (e.g., `"ended"`, `"superseded"`, or missing).
    - `grounding_gone` is `True` iff `len(blocks) > 0 and len(valid_blocks) == 0`.
  - `apply_delta_ops(blocks: Sequence[Dict[str, Any]], ops: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]`
    - Supports `{"op": "append_block", "block": ...}`, `{"op": "update_block", "block_id": ..., "block": ...}`, `{"op": "remove_block", "block_id": ...}`, `{"op": "replace_all", "blocks": [...]}`.
    - Leaves untouched blocks **byte-for-byte identical** (deep-copy only modified blocks).
  - `render_pitfalls_markdown(blocks: Sequence[Dict[str, Any]], *, title: str = "Project Pitfalls & Lessons", version: int = 1) -> str`
    - Pure deterministic Markdown renderer (zero LLM tokens), sanitizing body text via `strip_external_markdown_images` + `strip_memory_echo_blocks`.
  - `sync_project_pitfalls_page(project_id: str, *, source_id: str = "__shared__", branch: str = "main", slug: str = "pitfalls", changed_observation_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]`
    - Queries `mistake_observations` inside `tenant_context(proj, _effective_root_branch())` for `(project_id = ?, branch = ?)`.
    - Runs `partition_retracted` → computes minimal `delta_ops` → applies ops → computes `based_on_observation_ids` (sorted unique union), `visibility` (`"internal"` if ANY block is `"internal"`, else `"client_visible"`), `content_md`.
    - Increments `version` **only** when `blocks_json` or `content_md` actually changed. Returns `{"page_id", "project_id", "slug", "version", "changed", "visibility", "blocks_count", "grounding_gone", "based_on_observation_ids"}`.
  - `get_project_pitfalls_page(project_id: str, *, source_id: str = "__shared__", branch: str = "main", slug: str = "pitfalls", client_only: bool = False) -> Dict[str, Any]`
    - Zero-LLM read. When `client_only=True`, filters `blocks` strictly to `visibility == "client_visible"`, strips internal observation IDs, re-renders `content_md` from filtered blocks only, and sets `visibility="client_visible"`. Returns clean empty-state page if no row exists (never raises 500).
- `src/projectbrain/graphify_engine/mistake_consolidator.py`:
  - Constants: `VALID_SIGNAL_SOURCES`, `VALID_CLAIM_TYPES`, `VALID_SEVERITIES`, `VALID_VISIBILITIES`, `VALID_MISTAKE_STATUSES`, `VALID_RELATIONS`, `MAX_REPORT_BATCH_SIZE = 50`, `_END_MARKERS`, `_CHANGE_MARKERS`.
  - Helpers reading env dynamically at call time: `_get_promote_threshold()` (`PB_M8_PROMOTE_PROOF_THRESHOLD`, default `2`), `_get_consolidate_interval()` (`PB_M8_CONSOLIDATE_INTERVAL_SECONDS`, default `300`), `_get_batch_size()` (`PB_M8_CONSOLIDATE_BATCH_SIZE`, default `25`, clamped `1..200`), `_get_max_concurrent()` (`PB_M8_CONSOLIDATE_MAX_CONCURRENT`, default `1`, clamped `1..2`), `_get_llm_model()` (`PB_M8_CONSOLIDATE_LLM_MODEL`, default `""`), `_get_max_tokens()` (`PB_M8_CONSOLIDATE_MAX_TOKENS`, default `8192`, clamped `512..16384`), `_get_system_learner_user()` (`PB_M8_SYSTEM_LEARNER_USER`, default `"system_learner"`).
  - `class SQLMistakeSignalObserver(MistakeSignalObserver)`:
    - Sanitizes `summary`, `method_and_evidence`, `rejected_alternative` via `strip_memory_echo_blocks` + `strip_prompt_injection_delimiters` + `strip_external_markdown_images`. Returns `None` if sanitized `summary` is empty.
    - Computes `dedup_hash = SHA-256(f"{proj}|{sig}|{subj}|{facet}|{summary[:240]}|{utc_day}")[:32]`; if matching row exists in `mistake_episodes`, returns `None` (deduplicated).
    - Inserts into `mistake_episodes` inside `tenant_context(proj, _effective_root_branch())` and returns `mistake_id` (`me_{uuid4().hex}`). Never raises to callers (logs DEBUG on unexpected DB failure? No — returns `None` on skip/dedup; callers already wrap in `try/except`).
  - `ensure_mistake_signal_observer_registered() -> MistakeSignalObserver` (also executed at module import time to auto-register `SQLMistakeSignalObserver()`).
  - `ingest_mistake_report(project_id: str, payload: Dict[str, Any], *, actor_username: str, actor_persona: str = "developer", actor_role: str = "collaborator") -> Dict[str, Any]`
    - Forces `source_surface="mcp_tool"`. Maps `report_kind` → `signal_source` (allowed: `pb_test`, `pb_review`, `pb_security`, `mcp_agent`, `contradiction`).
    - Caps `items` batch at `50` (raises `ValueError` with `"batch size"` if `> 50`).
    - Infers `claim_type`: `"verified_fact"` for `pb_test` / `pb_security` when `method_and_evidence.strip()` is non-empty, else explicit `claim_type` or `"agent_claim"`.
    - Returns `{"status": "ok", "project_id": proj, "source_surface": "mcp_tool", "ingested_count": n, "deduplicated_count": d, "mistake_ids": [...]}`.
  - `async def consolidate_project_mistakes(project_id: str, *, batch_size: Optional[int] = None, use_llm: bool = True, source_id: str = "__shared__", branch: str = "main", actor_username: Optional[str] = None) -> Dict[str, Any]`
    - Full Spec §5.3.1 pipeline: sanitize → deterministic pre-triage (`triage_score = max(tf_cos, 0.7 * simhash_sim) + subject_facet_bonus`, cutoff `>= 0.45`, top 5) → LLM relation classifier (lazy import `invoke_internal_chat(..., username=_get_system_learner_user(), project_id=proj, stream=False, timeout=30.0)`, nonce-wrapped prompt, `asyncio.Semaphore`, skipped if `PB_AI_PROVIDER == "local_rag"` or model alias empty) OR deterministic fallback classifier (`_END_MARKERS` / `_CHANGE_MARKERS` / similarity thresholds) → **strict Python chronology guard (`INV-08`)** → `quarantine_mistake_memories` on newer `changes`/`ends` → auto-propose pending `LR-n` rule (`status="pending"`, `approved_by_username=""`, `approved_at=0`, paired `ai_feedback_records` row with `status="pending_review"`, `submitted_by_username=_get_system_learner_user()`, visibility lattice `internal > client_visible`) when `proof_count >= threshold` OR `(severity == "critical" and has_verified_fact)` → `sync_project_pitfalls_page(...)`.
    - Calls `_allocate_and_insert_rule_row(..., status="pending", approved_by_username="", approved_at=0, ...)` from `.learning_engine` (exact Wave 2 contract!).
    - Returns `{"project_id", "processed", "created", "repeated", "changed", "ended", "dismissed", "backfill_guarded", "proposed_rules", "quarantined_memories", "page_version", "mode"}` where `mode` is `"llm"` or `"deterministic_fallback"`.
  - `async def mistake_consolidation_loop() -> None`:
    - Exits immediately if `_get_consolidate_interval() <= 0`.
    - On each tick: checks `decay.active_q > 0` (skips tick & logs DEBUG if busy). Queries `SELECT project_id FROM master_projects WHERE COALESCE(status, 'active') = 'active'` (falls back to `["default"]` on empty/error). Runs `consolidate_project_mistakes(proj)` serially with `await asyncio.sleep(0)` yields. Handles `asyncio.CancelledError` cleanly.
  - `get_gateway_error_signals(project_id: str, since_ms: Optional[int] = None) -> List[Dict[str, Any]]`: read-only check on `gateway_usage_daily` (`error_count > 0`) with zero schema mutation.
  - `list_ai_episodes(project_id: str, *, outcome: Optional[str] = None, source_surface: Optional[str] = None, query_hash: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]`
  - `list_mistake_observations(project_id: str, *, status: Optional[str] = None, subject: Optional[str] = None, severity: Optional[str] = None, branch: str = "main", include_history: bool = False, limit: int = 100) -> List[Dict[str, Any]]`

#### `BUILD-04` (`graphify_engine/learning_engine.py`, `plugins/builtins/brain_consumer_plugins.py`)
- `src/projectbrain/graphify_engine/learning_engine.py`:
  1. `VALID_RULE_STATUSES = ("pending", "active", "needs_revalidation", "superseded", "revoked")`.
  2. `_allocate_and_insert_rule_row(...)`: add optional kwarg `status: str = "active"`, change defaults `approved_by_username: str = ""`, `approved_at: int = 0`. Validate `status in ("pending", "active")`; insert `status` column value instead of hardcoded `"active"`.
  3. `submit_feedback(...)`: after `_emit_audit(...)` (line 729), notify `get_mistake_signal_observer().record_mistake_signal(...)` inside `try/except Exception` (`signal_source="human_feedback"`, `claim_type="agent_claim"`, `subject=eff_doc_key or surface`, `facet=fb_type`, `summary=sanitized_corr` [note: actual local var in `submit_feedback` — verify exact var name when editing!], `rejected_alternative=ai_original_answer[:1000]`, `source_memory_ids=eff_mem_ids`, `visibility=eff_vis`, `actor_username=submitter`).
  4. `review_feedback(...)`:
     - On `decision == "reject"` (line 1435): check for existing pending row `SELECT id, rule_code FROM learned_knowledge_rules WHERE project_id = ? AND feedback_id = ? AND status = 'pending'`; if present, update `status = 'revoked', updated_at = now` and emit audit.
     - On `decision == "approve"` (line 1478): check for existing pending row for `feedback_id`. If found, promote **in place** (`UPDATE learned_knowledge_rules SET status='active', approved_by_username=?, approved_at=?, trigger_pattern=?, verified_correction=?, visibility=?, responsible_owner=?, updated_at=? WHERE id=? AND project_id=?`) — do **NOT** allocate a duplicate `LR-n` code! Enforce visibility downgrade-only (`existing_vis == "internal"` stays `"internal"`).
     - Step 3 (line 1562): replace `_apply_bounded_salience_decay` call with `quarantine_mistake_memories(proj, source_mem_ids, reason="review_approved_correction", superseded_by=rule_code, salience_decay_step=NEGATIVE_SALIENCE_DECAY_STEP, salience_floor=NEGATIVE_SALIENCE_FLOOR, actor_username=reviewer, branch=eff_branch, source_id=fb_source_id)` (preserving return shape in `decayed_memories` / `quarantined_memories` without double-decaying!).
     - After approval commit: if `submitter.lower() != _get_system_learner_user().lower()`, emit `MistakeSignalObserver.record_mistake_signal(..., signal_source="human_feedback", claim_type="verified_fact", ...)` inside `try/except Exception` (prevents self-feedback loop on auto-proposed rules).
  5. `list_learned_rules(...)`: keep default `status="active"`; enforce `if client_only: status="active"; visibility="client_visible"`.
  6. `get_attribution_report(...)` / `_format_export_cell`: map empty `approved_by_username` (`""` when `status == "pending"`) to `"pending_approval"` in display/export row without raising `TypeError`.
  7. `SQLLearnedRulesProvider.retrieve_matching_rules(...)`: add optional kwarg `episode_id: Optional[str] = None`; store `episode_id` and `score = item["score"]` directly in `INSERT INTO learned_rule_applications`, and attach `item["application_id"] = app_id` so `runtime_settings.py` can enrich `outcome`, `episode_id`, and `score` after execution.
- `src/projectbrain/plugins/builtins/brain_consumer_plugins.py`:
  - `OracleKnowledgeJudgePlugin.execute` (before `return` at line 1662): when `str(verdict or "").strip().lower() in {"fail", "failed", "reject", "rejected", "violated", "error", "mismatch"}` or `bool(violated_rules)`, call `get_mistake_signal_observer().record_mistake_signal(...)` inside `try/except Exception` (`signal_source="oracle_verdict"`, `claim_type="verified_fact"` if `violated_rules or unmet_criteria` else `"agent_claim"`, `severity="high"` if `violated_rules` else `"medium"`, `subject=str(test_intent_id or version_tag or "oracle")`, `facet="oracle_verdict"`, `summary=explanation[:1000]`, `method_and_evidence=json.dumps({"violated_rules": violated_rules, "unmet_criteria": unmet_criteria})[:4000]`).
  - `RCATriageMemoryPlugin.execute` (before `return` at line 2341): when `str(row.get("status") or "open").strip().lower() != "resolved"`, call `get_mistake_signal_observer().record_mistake_signal(...)` inside `try/except Exception` (`signal_source="rca_finding"`, `claim_type="verified_fact"` if `occurrence_count >= 2` else `"agent_claim"`, `severity=row.get("severity") or "medium"`, `subject=fault_domain`, `facet=signature_hash[:24]`, `summary=normalized_sig[:1000]`, `method_and_evidence=str(self_heal_hint or "")[:4000]`).

#### `BUILD-05` (`ai/runtime_settings.py`, `server/api.py`)
- `src/projectbrain/ai/runtime_settings.py`:
  - Add `record_ai_episode(...) -> Optional[str]` matching Spec §5.1.2 verbatim:
    - Computes `query_hash = sha256(" ".join(query.strip().lower().split())).hexdigest()[:32]` (**never** stores raw `query`).
    - Clears `retrieved_memory_ids` to `[]` if `visibility == "client_visible"`.
    - Sanitizes `fallback_reason` via `sanitize_secret(fallback_reason, *secrets_to_redact)` and truncates to `<= 500` chars.
    - Inserts into `ai_episodes` inside `tenant_context(proj, _effective_root_branch())`.
    - Updates matching `learned_rule_applications` rows (`application_ids` or `(project_id, rule_id, query_hash)`) with `episode_id`, `outcome` (`"applied_ok"` / `"applied_fallback"` / `"applied_error"` / `"applied_empty_context"`), and `score` from `rule_scores`.
    - When `fallback_reason` is non-empty, notifies `get_mistake_signal_observer().record_mistake_signal(signal_source="gateway_fallback", claim_type="agent_claim", severity="low", subject=provider_used, facet=source_surface, summary=f"Fallback triggered: {clean_err[:240]}", episode_id=episode_id, visibility="internal")` inside `try/except Exception`.
    - Wraps DB logging in `try/except Exception` (logs DEBUG, returns `None`).
  - Wire into all return paths of `run_rag_chat` (add `"episode_id": ep_id`), `run_pm_doc_generation` (add `"episode_id": ep_id`), and `_stream_rag_or_doc` (emit `"episode_id": ep_id` in terminal `done` event for both delegated and direct stream branches). Keep `_resolve_learned_rules_context` 3-tuple return unchanged; extract `application_ids` and `rule_scores` directly from `learned_rules`.
- `src/projectbrain/server/api.py`:
  - Import `mistake_consolidation_loop` from `..graphify_engine.mistake_consolidator` (ensuring `SQLMistakeSignalObserver` auto-registers at server startup!).
  - In `lifespan` (lines 1073–1085): create `consolidate_task = asyncio.create_task(mistake_consolidation_loop())` alongside `purge_task`, and cancel/await both cleanly in `finally:`.
  - In `_CLIENT_ALLOWED_GET_EXACT` (lines 166–178): add `"/learning/pitfalls-page"`. Do **NOT** add `/learning/episodes`, `/learning/observations`, or any new write patterns.
  - In `rest_auth_middleware` (line 1157): change `or path.startswith("/client-kit/")` to:
    ```python
    or (path.startswith("/client-kit/") and not path.startswith("/client-kit/reports/"))
    ```
  - **INV-10 HARD CONSTRAINT**: Do **NOT** modify `_V31_OPTIONAL_ROUTER_SPECS` (lines 228–236).

#### `BUILD-06` (`server/routes/learning.py`, `server/routes/client_kit.py`)
- `src/projectbrain/server/routes/learning.py`:
  - Add Pydantic models `MistakeReportItem`, `MistakeReportIngestRequest`, `ConsolidateRequest`, `MemoryRestoreRequest` (matching Spec §5.2.3 & §5.4.2; cap `items` batch at `<= 50` → HTTP 400).
  - Add endpoints (all reusing `auth._require_capability(...)`, `_is_portal_client`, `_map_learning_exception`):
    1. `GET /learning/pitfalls-page` (`min_role="reader"`, passes `client_only=_is_portal_client(account)`)
    2. `GET /learning/episodes` (`min_role="reader"`, denies `_is_portal_client` with `403`)
    3. `GET /learning/observations` (`min_role="reader"`, denies `_is_portal_client` with `403`, optional `include_history: bool = False`)
    4. `POST /learning/consolidate` (`min_role="collaborator"`, `capability="learning:approve"`, denies `_is_portal_client` with `403`)
    5. `POST /learning/ingest-report` (`min_role="collaborator"`, `capability="learning:submit_feedback"`, denies `_is_portal_client` with `403`, delegates to `ingest_mistake_report`)
    6. `POST /learning/memories/{memory_id}/restore` (`min_role="collaborator"`, `capability="learning:approve"`, denies `_is_portal_client` with `403`, delegates to `restore_quarantined_memory`; maps `LookupError` → `404`).
- `src/projectbrain/server/routes/client_kit.py`:
  - Add `POST /client-kit/reports/ingest` sharing `MistakeReportIngestRequest` and `ingest_mistake_report(...)` (`source_surface="mcp_tool"`).
  - Enforce **explicit** `auth._require_capability(request, min_role="collaborator", capability="learning:submit_feedback", project_id=req.project_id)` AND reject `portal:only` / `client` accounts with `403`.
  - Do NOT alter any existing download routes (`/client-kit/manifest`, `/bundle.*`, `/install.*`, `/mcp-proxy.py`).

#### `BUILD-07` (`ai/mcp.py`, `server/static/modules/learning_hub.js`)
- `src/projectbrain/ai/mcp.py`:
  - `projectbrain_get_project_pitfalls` (`ToolAnnotations(readOnlyHint=True)`, `allow_portal=True`):
    - Parameters: `project_id: Optional[str] = None`, `source_id: Optional[str] = None`, `branch: str = "main"`, `slug: str = "pitfalls"`.
    - Supports `is_pb_remote_mode()` via `GET /learning/pitfalls-page`.
    - Passes `client_only=bool(auth_info.get("client_only"))`; wraps output JSON cleanly with `version`, `updated_at`, `visibility`, `based_on_count`, `content_md`.
  - `projectbrain_report_mistake` (`ToolAnnotations(readOnlyHint=False)`, `allow_portal=False`, respects `check_read_only()`):
    - Parameters per Spec §5.4.3.
    - Supports `is_pb_remote_mode()` via `POST /learning/ingest-report`.
    - Local mode calls `ingest_mistake_report(..., source_surface="mcp_tool")`. Returns JSON string with `mistake_id` / `mistake_ids`, `status`, `deduplicated_count`, `source_surface`.
- `src/projectbrain/server/static/modules/learning_hub.js`:
  - Extend `state.activeSubTab` to `queue | rules | ledger | proposed | observations | pitfalls`.
  - Add `state.proposedRules = []`, `state.observations = []`, `state.observationFilters = { status: 'active', severity: '' }`, `state.pitfallsPage = null`, `state.consolidating = false`.
  - **`proposed`**: loads `GET /learning/rules?project_id=...&status=pending`, shows `@system_learner` badge, `rule_code`, trigger, proposed correction, visibility badge, Conflict Check (`dry_run=true`), and Approve/Reject actions reusing `submitReviewDecision(feedbackId, decision)` (when `feedback_id` exists).
  - **`observations`**: loads `GET /learning/observations?project_id=...&include_history=true`, filters by status/severity, shows `subject / facet`, `statement`, `proof_count`, `occurred_start .. occurred_end`, linked `proposed_rule_id`, expandable history timeline, and "Run Consolidation" button calling `POST /learning/consolidate`.
  - **`pitfalls`**: loads `GET /learning/pitfalls-page?project_id=...`, renders escaped Markdown / sanitized HTML (using `esc(...)` — **zero unescaped `innerHTML`**!), version badge, `updated_at`, visibility pill, `based_on_observation_ids` chips.
  - **Portal isolation**: when `PBWorkbench.isPortalOnly()`, hide `proposed`, `observations`, and `ledger` tabs and coerce URL deep-link `?sub=proposed|observations|ledger` back to `rules`.

---

## 2. Disjoint Wave-Structured Task DAG & Channel Allocation

> **Channel Status**: `opencode-go/*` cloud weekly allowance hit `429`. Primary execution runs on **Channel B (AGY Subagents)**. Eligible non-security `<= 3`-file bounded builders (`BUILD-01`, `BUILD-03`, `BUILD-06`, `BUILD-07`) may optionally offload to local `$0.00` `lan/qwen4-coding` (omit `--reasoning-effort`) **only if** discovered healthy by `opencode models`, with immediate fallback to Channel B Helium. **`BUILD-05`** (auth middleware carve-out) and **`SEC-M8V2`** (Rule 1) NEVER route to local/OpenCode/Desktop.

| Task ID | Persona | Primary Channel & Model | Optional Local `$0.00` | Parallel Group | Depends On | Disjoint Target Files |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`BUILD-01`** | `builder` | ⚡ Ch-B: `gemini-4-helium` (`inherit`, `medium`) | `lan/qwen4-coding` | `BUILD-W1` | `PLAN-M8V2` | `src/projectbrain/migrations/017_m8_v2_self_learning.sql` *(new)*, `src/projectbrain/core/db.py`, `src/projectbrain/core/tenant_manager.py` *(3 files)* |
| **`BUILD-02`** | `builder` | ⚡✦ Ch-B: `gemini-4-neon` (`pro`, `medium`) | *(4 files → Neon)* | `BUILD-W1` | `PLAN-M8V2` | `src/projectbrain/graphify_engine/v31_contracts.py`, `src/projectbrain/server/security_guards.py`, `src/projectbrain/memory/hsg.py`, `src/projectbrain/memory/decay.py` *(4 files)* |
| **`BUILD-03`** | `builder` | ⚡ Ch-B: `gemini-4-helium` (`inherit`, `high`) | `lan/qwen4-coding` | `BUILD-W1` | `PLAN-M8V2` | `src/projectbrain/graphify_engine/living_pitfalls.py` *(new)*, `src/projectbrain/graphify_engine/mistake_consolidator.py` *(new)* *(2 files)* |
| **`BUILD-04`** | `builder` | ⚡ Ch-B: `gemini-4-helium` (`inherit`, `high`) | `lan/qwen4-coding` | `BUILD-W2` | `BUILD-W1` | `src/projectbrain/graphify_engine/learning_engine.py`, `src/projectbrain/plugins/builtins/brain_consumer_plugins.py` *(2 files)* |
| **`BUILD-05`** | `builder` | ⚡✦ Ch-B: `gemini-4-neon` (`pro`, `high`) *(auth carve-out)* | **NO** (auth boundary) | `BUILD-W2` | `BUILD-W1` | `src/projectbrain/ai/runtime_settings.py`, `src/projectbrain/server/api.py` *(2 files)* |
| **`BUILD-06`** | `builder` | ⚡ Ch-B: `gemini-4-helium` (`inherit`, `medium`) | `lan/qwen4-coding` | `BUILD-W2` | `BUILD-W1` | `src/projectbrain/server/routes/learning.py`, `src/projectbrain/server/routes/client_kit.py` *(2 files)* |
| **`BUILD-07`** | `builder` | ⚡ Ch-B: `gemini-4-helium` (`inherit`, `medium`) | `lan/qwen4-coding` | `BUILD-W2` | `BUILD-W1` | `src/projectbrain/ai/mcp.py`, `src/projectbrain/server/static/modules/learning_hub.js` *(2 files)* |
| **`TEST-M8V2`** | `test-engineer` | ⚡ Ch-B: `gemini-4-helium` (`inherit`, `high`) | `lan/qwen4-coding` | — | `BUILD-W2` | `tests/test_m8_v2_hindsight_self_learning.py` *(new)* |
| **`REVIEW-M8V2`** | `code-reviewer` | ⚡✦ Ch-B: `gemini-4-neon` (`pro`, `high`) | **NO** | — | `TEST-M8V2` | `docs/reviews/review_signoff.md` *(read-only code review)* |
| **`SEC-M8V2`** | `security-auditor` | ✦ Ch-B: `gemini-4-carbon` (`pro`, `high`) *(Rule 1 Locked)* | **NO** (Rule 1) | — | `REVIEW-M8V2` | `docs/security/security_audit.md` *(read-only security audit)* |

### File-Scope Disjointness Guarantee
- **17 production files + 1 test file**, every single file owned by **exactly 1 task across the entire DAG** (zero overlap within `BUILD-W1`, zero overlap within `BUILD-W2`, and zero overlap between `BUILD-W1` and `BUILD-W2`).
- **Wave 1 Build Gate**: Before launching `BUILD-W2`, run `python3 -m py_compile` on all 8 Python files touched/created in `BUILD-W1` and verify `017_m8_v2_self_learning.sql` parses cleanly on in-memory SQLite.
- **Wave 2 Build Gate**: Before launching `TEST-M8V2`, run `python3 -m py_compile` across all modified Python files and `node --check src/projectbrain/server/static/modules/learning_hub.js` (if Node is available).

---

## 3. 3-Stage Circuit Breaker Policy (Rule 2 — Always on AGY API)

If any build slice or test fix fails verification:
- **Stage 1 (`retry_count == 1`)**: `gemini-4-helium` (`Model="inherit"`, `xhigh` effort) — targeted root-cause patch on the failing task's disjoint files only.
- **Stage 2 (`retry_count == 2`)**: `gemini-4-neon` (`Model="pro"`, `high` / `xhigh` effort) — escalated cross-module contract check and patch.
- **Stage 3 (`retry_count >= 3`)**: `gemini-4-carbon` (`Model="pro"`, `high` effort) — deep invariant/security root-cause remediation; halt and report to user if still red.

> Local `lan/qwen4-coding` and `opencode-go/*` are **never** used for `retry_count >= 1`.

---

## 4. Verification Matrix (`TEST-M8V2` → `tests/test_m8_v2_hindsight_self_learning.py`)

### 4.1 Acceptance Criteria Coverage (`AC-M8V2-01..24`)

| AC ID | Test Function in `tests/test_m8_v2_hindsight_self_learning.py` | Key Assertions |
| :--- | :--- | :--- |
| `AC-M8V2-01` | `test_ac01_rag_chat_records_metadata_only_episode` | Row in `ai_episodes` with 32-hex `query_hash`; raw query string absent from all columns; `retrieved_memory_ids` & `applied_rule_ids` populated; `learned_rule_applications` updated with `episode_id`, `score`, `outcome`. |
| `AC-M8V2-02` | `test_ac02_fallback_reason_redacted_in_episode` | Provider failure containing synthetic API key yields `outcome="fallback"`, `provider_used="local_rag"`, redacted `fallback_reason` (`<= 500` chars), key absent. |
| `AC-M8V2-03` | `test_ac03_quarantine_hides_memory_without_delete` | `feedback_score` drops below 0, `salience` drops by `0.2` (floor `0.1`), `meta.invalidated=True`, `meta.superseded_by="LR-007"`; `hsg_query` excludes row; DB row still exists. |
| `AC-M8V2-04` | `test_ac04_restore_quarantined_memory_reverses_state` | Clears `invalidated`/`superseded_by`, restores exact original `feedback_score=2.0` & `salience=0.8`, `hsg_query` returns row again, audit emitted. |
| `AC-M8V2-05` | `test_ac05_decay_honors_negative_feedback_score` | Equal-timestamp memories with `feedback_score=-3.0` vs `+3.0`; after `decay.apply_decay()`, negative row salience is strictly lower than positive row salience. |
| `AC-M8V2-06` | `test_ac06_strip_memory_echo_blocks` | Removes `<pb_learned_rules_*>`, `[BEGIN LEARNED_RULES]...[END LEARNED_RULES]`, `<hindsight_memory>`, `<pb_doc_nonce_*>`, `<pb_pitfalls_*>` bodies; preserves `"Postgres port is 5432."`. |
| `AC-M8V2-07` | `test_ac07_observer_captures_submit_feedback_and_resets` | `submit_feedback` creates `mistake_episodes` row (`signal_source="human_feedback"`, `status="open"`); `reset_v31_contracts()` restores `NoOpMistakeSignalObserver`. |
| `AC-M8V2-08` | `test_ac08_oracle_and_rca_emit_verified_mistake_signals` | Failed `OracleKnowledgeJudgePlugin` (`violated_rules=["RULE-42"]`) + `RCATriageMemoryPlugin` (`occurrence_count=2`, open) create 2 `mistake_episodes` rows with `claim_type="verified_fact"`. |
| `AC-M8V2-09` | `test_ac09_learning_ingest_report_maps_to_mcp_tool` | Collaborator `POST /learning/ingest-report` (`report_kind="pb_test"`) returns HTTP 200, `ingested_count=1`, `source_surface="mcp_tool"`, `status="open"`. Also verifies batch `> 50` returns HTTP 400. |
| `AC-M8V2-10` | `test_ac10_client_kit_ingest_fails_closed_401` | Unauthenticated `POST /client-kit/reports/ingest` returns `401`; `GET /client-kit/manifest` remains `200` publicly accessible. |
| `AC-M8V2-11` | `test_ac11_portal_client_denied_report_ingest_403` | `portal:only` user gets `403` on both `POST /learning/ingest-report` and `POST /client-kit/reports/ingest`. |
| `AC-M8V2-12` | `test_ac12_consolidator_deterministic_repeats_merge` | With `PB_AI_PROVIDER=local_rag`, `PB_ODC_LOCAL_ONLY=true`, zero HTTP calls: 2 similar episodes yield 1 active observation (`proof_count=2`) + history `created` & `repeats`. |
| `AC-M8V2-13` | `test_ac13_backfill_chronology_guard_preserves_newer_state` | Observation at `occurred_end=2000000` (`"Use psycopg3 pool"`); backfill episode at `occurred_at=1000000` classified as `changes`/`ends` leaves active statement & status unchanged and appends dated note in history. |
| `AC-M8V2-14` | `test_ac14_newer_ends_quarantines_obsolete_source_memories` | Newer episode (`occurred_at=2000000`) classified as `ends` transitions observation to `ended`, logs history `ends`, and sets `meta.invalidated=True` on `mem_old`. |
| `AC-M8V2-15` | `test_ac15_auto_proposed_pending_rule_two_person_gate` | `proof_count=2` creates `status="pending"` rule (`contributed_by_username="system_learner"`) + paired `ai_feedback_records` (`pending_review`); `retrieve_matching_rules` excludes it; human `review_feedback(decision="approve")` promotes same row in place without duplicate `LR-n`. |
| `AC-M8V2-16` | `test_ac16_critical_verified_fact_bypasses_proof_threshold` | Single `pb_security` + `verified_fact` + `critical` episode immediately auto-proposes `status="pending"` rule. |
| `AC-M8V2-17` | `test_ac17_visibility_lattice_internal_wins` | Observation formed from one `internal` + one `client_visible` episode stamps both observation and auto-proposed rule `visibility="internal"`. |
| `AC-M8V2-18` | `test_ac18_llm_attribution_system_learner_and_busy_skip` | Mocked `invoke_internal_chat` verifies `username="system_learner"` (never `"system"`); when `decay.active_q > 0`, `mistake_consolidation_loop` defers tick without running consolidation. |
| `AC-M8V2-19` | `test_ac19_delta_ops_preserve_unrelated_blocks` | Updating `blk_1` leaves `blk_2` byte-for-byte identical and bumps `version` from `1` to `2` (and idempotent no-op keeps `version=2`). |
| `AC-M8V2-20` | `test_ac20_partition_retracted_removes_ended_claim_block` | Ending `obs_1` causes `partition_retracted` to mark `blk_1` retracted, keep `blk_2` valid, drop `blk_1`, and bump page `version`. |
| `AC-M8V2-21` | `test_ac21_pitfalls_rest_and_mcp_portal_isolation` | Collaborator reads both internal & `client_visible` blocks (zero LLM); `portal:only` client on `GET /learning/pitfalls-page` and `projectbrain_get_project_pitfalls` sees strictly `client_visible` blocks with internal text/IDs absent. |
| `AC-M8V2-22` | `test_ac22_mcp_report_mistake_records_mcp_tool` | Non-client MCP caller invokes `projectbrain_report_mistake`; row stored with `source_surface="mcp_tool"`, `signal_source="mcp_agent"`. |
| `AC-M8V2-23` | `test_ac23_learning_hub_js_tabs_and_escaping` | Static/Node verification of `learning_hub.js`: contains `proposed`, `observations`, `pitfalls` sub-tabs, calls `/learning/consolidate`, `/learning/observations`, `/learning/pitfalls-page`, uses `esc(...)` (no raw unescaped template injection of server markdown/statement), hides `proposed`/`observations`/`ledger` when `isPortalOnly()`. |
| `AC-M8V2-24` | `test_ac24_router_specs_unchanged_and_no_fk_dual_ddl` | Asserts `_V31_OPTIONAL_ROUTER_SPECS` tuple matches baseline exactly; validates `017_m8_v2_self_learning.sql` has zero `FOREIGN KEY`/`AUTOINCREMENT`/`JSONB`/`TIMESTAMPTZ`/`UUID`/`BOOLEAN`; tests fresh AND upgraded SQLite tenant DB init. |

### 4.2 Invariant Coverage (`INV-01` .. `INV-10`)
- **`INV-01`**: `test_ac24_router_specs_unchanged_and_no_fk_dual_ddl` + `test_inv01_fresh_and_upgraded_tenant_db_schema`.
- **`INV-02`**: `test_inv02_multi_tenant_project_isolation` (writes in `proj_a`, asserts zero leakage to `proj_b`, checks all 5 tables in `_PROJECT_ROOT_TABLES`).
- **`INV-03`**: `test_ac12_consolidator_deterministic_repeats_merge` (monkeypatches outbound HTTP client to fail if called).
- **`INV-04`**: `test_ac11_*`, `test_ac17_*`, `test_ac21_*`, plus `403` check for `portal:only` on `GET /learning/episodes`, `GET /learning/observations`, `POST /learning/consolidate`, `POST /learning/memories/{id}/restore`.
- **`INV-05`**: `test_ac06_*` + `test_inv05_echo_only_mistake_episode_dropped`.
- **`INV-06`**: `test_ac01_*`, `test_ac02_*` (asserts raw query/prompt/output/secret never stored in `ai_episodes`).
- **`INV-07`**: `test_ac15_*` + `test_inv07_reject_pending_auto_rule_marks_revoked` + self-approval/seed-token check.
- **`INV-08`**: `test_ac13_*`.
- **`INV-09`**: `test_ac10_*`, `test_ac18_*`.
- **`INV-10`**: `test_ac24_*` + existing regression suite below.

### 4.3 Existing Regression Test Suite to Run in `TEST-M8V2`
```bash
.venv/bin/pytest \
  tests/test_m8_v2_hindsight_self_learning.py \
  tests/test_learning_engine.py \
  tests/test_learning_routes.py \
  tests/test_hsg_doc_scope_filter.py \
  tests/test_client_kit.py \
  tests/test_brain_consumer_plugins.py \
  tests/test_security_hardening.py \
  tests/test_security_dms_v2.py \
  tests/test_v3_security_remediation.py \
  tests/test_multi_db_and_branch_schema.py
```
*(Pre-existing baseline note from Spec §1 Phase 0: `tests/test_security_iam_v31.py` and `tests/test_ges_airgap_dlp_audit.py` each have a known pre-M8v2 cached failure on `develop-ges`; report any delta separately from M8 v2 regressions.)*
