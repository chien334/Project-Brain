# Technical Specification: M8 v2 Hindsight-Inspired Self-Learning Engine

> **Specification ID**: `SPEC-M8V2-SELF-LEARNING`
> **Revision**: `v1.0 — Implementation-Ready Specification (Stage 1 Output)`
> **Feature ID**: `m8-v2-hindsight-self-learning`
> **Target Branch**: `feat/m8-v2-hindsight-self-learning` (`Project-Brain`)
> **Approved Blueprint**: `hindsight_project_brain_blueprint.md`
> **Codebase Analysis**: `oc-20261220-140209-cd4402.md`
> **Author**: Spec Engineer (`spec-engineer`)
> **Status**: `READY FOR STAGE 2 PLANNING (workflow-plan)`
> **Artifact Path**: `docs/specs/m8-v2-hindsight-self-learning.spec.md`

---

## 0. Grounded Codebase Audit Summary & Locked Design Decisions

Every table, column, signature, hook, middleware rule, and contract in this specification was verified directly against the live source code in `/home/andrew/Documents/local-device/Project-Brain`.

| File | Verified Symbols & Current Behavior | Spec Integration Point / Finding |
| :--- | :--- | :--- |
| `src/projectbrain/graphify_engine/v31_contracts.py` | `AuditHook`, `LearnedRulesProvider`, `UATStatusProvider`, `NoOp*`, `register_*`, `get_*`, `reset_v31_contracts` | Add `MistakeSignalObserver`, `NoOpMistakeSignalObserver`, `register_mistake_signal_observer`, `get_mistake_signal_observer`; update `reset_v31_contracts()` and `__all__`. |
| `src/projectbrain/graphify_engine/learning_engine.py` | `VALID_SOURCE_SURFACES` (already includes `"mcp_tool"`), `VALID_RULE_STATUSES` (`"active"`, `"needs_revalidation"`, `"superseded"`, `"revoked"`), `submit_feedback`, `review_feedback`, `detect_rule_conflicts`, `_allocate_and_insert_rule_row`, `rate_learned_rule`, `revoke_learned_rule`, `get_attribution_report`, `SQLLearnedRulesProvider.retrieve_matching_rules`, `format_nonce_prompt_block`, `handle_document_mutated` | **Finding 1**: `learned_knowledge_rules.approved_by_username` and `approved_at` are `NOT NULL`, and `_allocate_and_insert_rule_row` currently hardcodes `status="active"`. **Finding 2**: `VALID_RULE_STATUSES` lacks `"pending"`. **Finding 3**: `learned_rule_applications.outcome` is always written as `"applied"` and lacks `episode_id` and `score`. |
| `src/projectbrain/memory/hsg.py` | `add_hsg_memory` (initializes `feedback_score=0` at line 707), `_memory_passes_learned_rule_quarantine` (line 1054, returns `True` immediately for non-rule memories), `_memory_matches_source_target` (line 1140), `invalidate_source_query_cache` (line 770) | Non-rule memories currently bypass quarantine even if invalidated/superseded. Extend `_memory_passes_learned_rule_quarantine` to filter `meta.invalidated == True` / `meta.superseded_by` on **all** memories while keeping rows auditable and restorable. Add `quarantine_mistake_memories` and `restore_quarantined_memory`. |
| `src/projectbrain/memory/decay.py` | `active_q`, `inc_q`, `dec_q`, `apply_decay` (line 135 aliases `feedback_score as coactivations`; line 151 computes `act = max(0, ...)` and line 152 scales `sal * (1 + math.log1p(act))`) | **Finding 4**: `feedback_score` was never written anywhere; when negative, `max(0, ...)` clamps it to `0` (disabling hot boost). Extend `apply_decay` to apply a bounded damping factor when `feedback_score < 0` in addition to bounded salience decay during quarantine. |
| `src/projectbrain/memory/reflect.py` | `reflection_loop`, `start_reflection`, `stop_reflection` | Currently **not started** anywhere in `server/api.py`; uses Jaccard clustering only. Leave `reflect.py` intact and add dedicated `mistake_consolidator.py` wired into `server/api.py` `lifespan`. |
| `src/projectbrain/ai/runtime_settings.py` | `run_rag_chat` (line 2602), `run_pm_doc_generation` (line 2740+), `_stream_rag_or_doc` (line 3146), `_resolve_learned_rules_context` | Return dicts already carry `provider_used`, `model_used`, `fallback_reason`, and `applied_learned_rules`. Add `record_ai_episode(...)` before returning/completing each call and update `learned_rule_applications` with `episode_id`, `outcome`, and `score`. |
| `src/projectbrain/gateway/proxy.py` | `invoke_internal_chat(messages, model_alias, *, username, project_id=None, stream=False, timeout=None)` (line 2904) | **SEC-07 note**: `clean_user = (username or "system").strip() or "system"`. Consolidator MUST pass `username="system_learner"` explicitly on every internal chat call. |
| `src/projectbrain/plugins/builtins/brain_consumer_plugins.py` | `OracleKnowledgeJudgePlugin.execute` (line 1247, returns `verdict`, `violated_rules`, `unmet_criteria`, `confidence`, `explanation`, `applied_learned_rules`), `RCATriageMemoryPlugin.execute` (line 2280, returns `incident_id`, `signature_hash`, `fault_domain`, `is_duplicate`, `occurrence_count`, `severity`, `incident_status`, `self_heal_hint`) | Emit structured signals to `get_mistake_signal_observer()` on failed oracle verdicts and RCA incidents. |
| `src/projectbrain/server/security_guards.py` | `strip_prompt_injection_delimiters(text, nonce="")` (line 731), `strip_external_markdown_images(text)` (line 760) | Host canonical `strip_memory_echo_blocks(text)` here to stay acyclic across `hsg.py`, `learning_engine.py`, `mistake_consolidator.py`, and `runtime_settings.py`. |
| `src/projectbrain/core/db.py` | `_PROJECT_ROOT_TABLES` (lines 63–86, contains `ai_feedback_records`, `learned_knowledge_rules`, `learned_rule_applications`, `learned_rule_votes`), `_MASTER_ONLY_TABLES` (lines 30–61) | Append all 5 new per-project tables (`ai_episodes`, `mistake_episodes`, `mistake_observations`, `mistake_observation_history`, `project_living_pages`) to `_PROJECT_ROOT_TABLES` (NOT `_MASTER_ONLY_TABLES`). |
| `src/projectbrain/core/tenant_manager.py` | `_TENANT_COMMON_STATEMENTS` (lines 438–1150+), `_ensure_source_columns_sqlite`/`_pg`, `_ensure_doc_v2_columns_sqlite`/`_pg` | Add all 5 new tables + indexes to `_TENANT_COMMON_STATEMENTS` and add idempotent column upgrade helper `_ensure_m8v2_columns_on_conn` for `learned_rule_applications` (`episode_id`, `score`) so existing SQLite/PostgreSQL tenant DBs upgrade cleanly. |
| `src/projectbrain/migrations/` | Latest file: `016_ges_odc_gateway_ecosystem.sql` | Create `017_m8_v2_self_learning.sql` containing dual-compatible SQLite 3 / PostgreSQL 16 DDL (no foreign keys). |
| `src/projectbrain/server/api.py` | `_V31_OPTIONAL_ROUTER_SPECS` (line 228, already mounts `("learning", "/learning", "learning")`), `_PROTECTED_REST_PREFIXES` (line 147 includes `"/learning"`), `_PROJECT_SCOPED_PREFIXES` (line 161 includes `"/learning"`), `_CLIENT_ALLOWED_GET_EXACT` (line 166), `_CLIENT_ALLOWED_WRITE_PATTERNS` (line 190), `lifespan` (line 1051), `/client-kit/` unauthenticated bypass (lines 1156–1157) | **Finding 5 (Security)**: `/client-kit/*` currently **bypasses** `rest_auth_middleware`! Do NOT modify `_V31_OPTIONAL_ROUTER_SPECS`. Mount new endpoints on existing `routes/learning.py` and `routes/client_kit.py`, explicitly carving `/client-kit/reports/` out of the unauthenticated bypass in `api.py` AND enforcing `auth._require_capability(...)` inside the route handler. Start background consolidation loop in `api.py` `lifespan` (there is no `src/projectbrain/server/main.py` or `lifespan` in `src/projectbrain/main.py`). |
| `src/projectbrain/server/routes/learning.py` | Existing `/learning/feedback`, `/learning/feedback/from-comment`, `/learning/feedback/{id}/review`, `/learning/rules`, `/learning/rules/{id}/rate`, `/learning/rules/{id}/revoke`, `/learning/attribution` | Extend with `GET /learning/episodes`, `GET /learning/observations`, `POST /learning/consolidate`, `GET /learning/pitfalls-page`, `POST /learning/ingest-report`, `POST /learning/memories/{memory_id}/restore`. |
| `src/projectbrain/server/routes/client_kit.py` | Existing `/client-kit/manifest`, `/client-kit/bundle.*`, `/client-kit/install.*`, `/client-kit/mcp-proxy.py` | Add authenticated project-scoped `POST /client-kit/reports/ingest` forwarding to the shared report ingestion service (`source_surface="mcp_tool"`). |
| `src/projectbrain/ai/mcp.py` | `projectbrain_submit_feedback` (line 5799), `projectbrain_query_learned_rules` (line 5907), `projectbrain_trace_feedback_attribution` (line 5984), `projectbrain_v3_oracle_context` (line 4625), `projectbrain_v3_rca_triage` (line 4669) | Add `projectbrain_get_project_pitfalls` (`readOnlyHint=True`) and `projectbrain_report_mistake` (`readOnlyHint=False`). |
| `src/projectbrain/server/static/modules/learning_hub.js` | `state.activeSubTab` (`queue | rules | ledger`), `loadSubTabData`, `runConflictDryRun`, `submitReviewDecision` | Extend with `proposed` (Machine-Proposed Lessons awaiting approval), `observations` (`proof_count` & history timeline), and `pitfalls` (Living Project Pitfalls Page preview). |

### Locked Design Decisions

1. **D1 (No Foreign Keys, Dual-Compatible DDL)**: All 5 new tables omit SQL `FOREIGN KEY`, `AUTOINCREMENT`, `JSONB`, `TEXT[]`, `TIMESTAMPTZ`, `UUID`, and `BOOLEAN` types so identical SQL executes on SQLite 3 and PostgreSQL 16 (matching `014_*.sql` and `016_*.sql`). Epoch timestamps use `BIGINT` milliseconds; lists/objects use `TEXT` storing UTF-8 JSON.
2. **D2 (Per-Project Root Table Scope)**: All 5 new tables belong to `_PROJECT_ROOT_TABLES` in `core/db.py` and `_TENANT_COMMON_STATEMENTS` in `core/tenant_manager.py`, queried exclusively inside `tenant_context(project_id, _effective_root_branch())`. Logical `source_id` and `branch` columns isolate branch-specific data without duplicating tables per branch.
3. **D3 (Machine-Proposed `LR-n` Compatibility Without Destructive Rebuild)**: Preserve `NOT NULL` constraints on `learned_knowledge_rules.approved_by_username` and `approved_at` (using `""` and `0` while `status='pending'`). Extend `VALID_RULE_STATUSES` with `"pending"` while keeping `retrieve_matching_rules` and default `list_learned_rules(status="active")` strictly limited to `status='active'`. Every auto-proposed `LR-n` creates a paired `ai_feedback_records` row (`status='pending_review'`, `submitted_by_username='system_learner'`) so human approval reuses the existing `review_feedback()` 2-person gate and promotes the pending row in place without allocating a duplicate `LR-n` code.
4. **D4 (Strict Chronology vs. Semantic Classification Split)**: Borrowing directly from Hindsight's `consolidator.py`, LLM calls may ONLY classify the semantic relation (`unrelated`, `repeats`, `changes`, `ends`) and suggest merged concise phrasing. Deterministic Python code owns ALL timestamp comparisons (`occurred_at` vs `occurred_end`), `proof_count` increments, status transitions, visibility lattice (`internal` always wins over `client_visible`), and memory quarantine calls.
5. **D5 (Zero-Touch Local / Air-Gap Parity)**: When `PB_AI_PROVIDER=local_rag`, when `PB_ODC_LOCAL_ONLY=true` has no healthy local gateway upstream, or when `invoke_internal_chat` raises/times out/returns invalid JSON, the consolidator executes a deterministic fallback classifier (multilingual token overlap + TF-cosine + negation/supersede lexical cues) so all 4 phases operate end-to-end with zero external API calls and synthetic embeddings.
6. **D6 (No Router-Spec Churn)**: Do NOT add new router modules or touch `_V31_OPTIONAL_ROUTER_SPECS` in `server/api.py`; mount all endpoints on existing `routes/learning.py` and `routes/client_kit.py`.

---

## 1. Phase 0 Prerequisites & Scope

Before enabling semantic consolidation in production (`:8090` GES instance), the operator SHOULD complete:
1. Replace `PB_EMBED_KIND=synthetic` with a local CPU-bound semantic embedding model (`bge-small` / `ges-embed-local` on Ubuntu — avoid PyTorch MPS on Apple Silicon to prevent `MPSGraph` memory leaks documented in blueprint §3.2).
2. Close existing `develop-ges` open items (commit baseline branch changes, resolve the 2 cached pytest failures in `tests/test_security_iam_v31.py` and `tests/test_ges_airgap_dlp_audit.py`, and finalize SEC-07 internal caller attribution — addressed directly for M8 v2 by passing `username="system_learner"`).

> [!NOTE]
> All 4 phases specified below **MUST** function correctly even while `PB_EMBED_KIND=synthetic` and `PB_AI_PROVIDER=local_rag` are active, using deterministic token/simhash/TF-cosine matching and fallback classification.

### Environment Variables

| Variable | Default | Bounds / Notes |
| :--- | :--- | :--- |
| `PB_M8_PROMOTE_PROOF_THRESHOLD` | `2` | Integer `>= 1`. Minimum `proof_count` required to auto-propose an `LR-n` rule (`severity == "critical"` verified facts bypass count threshold). |
| `PB_M8_CONSOLIDATE_INTERVAL_SECONDS` | `300` | Integer `>= 0`. `0` disables the background consolidation loop in `api.py` `lifespan`. |
| `PB_M8_CONSOLIDATE_BATCH_SIZE` | `25` | Integer `1..200`. Max `open` `mistake_episodes` processed per consolidation pass per project. |
| `PB_M8_CONSOLIDATE_MAX_CONCURRENT` | `1` | Integer clamped `1..2`. Concurrency limit for background LLM calls (protects Mac mini M5 Pro slot fairness). |
| `PB_M8_CONSOLIDATE_LLM_MODEL` | `""` | Optional gateway model alias (e.g., `ges-coder-fast`). When empty or `PB_AI_PROVIDER=local_rag`, uses deterministic fallback. |
| `PB_M8_CONSOLIDATE_MAX_TOKENS` | `8192` | Integer clamped `512..16384`. Hard ceiling on `max_completion_tokens` for structured JSON classification. |
| `PB_M8_FEEDBACK_SCORE_PENALTY` | `1.0` | Float `> 0`. Amount subtracted from `memories.feedback_score` when quarantined. |
| `PB_M8_ECHO_STRIP_ENABLED` | `true` | Boolean. Enables `strip_memory_echo_blocks` on memory ingest and mistake capture paths. |
| `PB_M8_SYSTEM_LEARNER_USER` | `"system_learner"` | Explicit service identity passed to `invoke_internal_chat(username=...)`, `ai_feedback_records.submitted_by_username`, and `learned_knowledge_rules.contributed_by_username`. |

---

## 2. Formal System Invariants (`INV-01` .. `INV-10`)

Every phase implementation and review MUST preserve these invariants:

- **`INV-01` (Dual-DB & No-FK Portability)**: All DDL in `017_m8_v2_self_learning.sql` and `_TENANT_COMMON_STATEMENTS` MUST execute identically on SQLite 3 and PostgreSQL 16 with zero foreign keys and zero dialect-specific types.
- **`INV-02` (Multi-Tenant Isolation)**: All 5 new tables are registered in `_PROJECT_ROOT_TABLES` (`core/db.py`) and `_TENANT_COMMON_STATEMENTS` (`core/tenant_manager.py`). Every read/write MUST execute inside `tenant_context(project_id, _effective_root_branch())` with explicit `project_id = ?` predicates.
- **`INV-03` (Air-Gap & Local-Only Guarantee)**: When `PB_ODC_LOCAL_ONLY=true`, zero outbound network calls are made to external LLM, embedding, or evaluation services. All LLM calls route exclusively through `gateway.proxy.invoke_internal_chat()` or fall back cleanly to deterministic Python logic.
- **`INV-04` (Strict Visibility Inheritance)**: Visibility forms a two-point lattice `internal > client_visible`. Any `mistake_episode`, `mistake_observation`, auto-proposed `LR-n` rule, or `project_living_pages` block derived from **at least one** `internal` source MUST be stamped `visibility = "internal"`. `portal:only` (`client`) accounts MUST NEVER read `internal` items, `ai_episodes`, `mistake_episodes`, `mistake_observations`, `pending` machine-proposed rules, or call mutating consolidation/ingest/restore endpoints.
- **`INV-05` (Prompt Injection & Echo-Loop Defense)**: Every learned rule, observation, or living-page snippet injected into any prompt MUST pass `strip_external_markdown_images` + `strip_prompt_injection_delimiters(..., nonce=nonce)` and be wrapped in a randomized nonce tag. Every text entering HSG memory extraction, `mistake_episodes`, or `mistake_observations` MUST pass `strip_memory_echo_blocks(text)` so injected `<pb_learned_rules_*>`, `[BEGIN LEARNED_RULES...]`, `<hindsight_memory>`, `<pb_doc_nonce_*>`, and `<pb_pitfalls_*>` blocks never become fake new evidence.
- **`INV-06` (Metadata-Only Episode Ledger)**: `ai_episodes` MUST NEVER store raw user queries, prompt texts, system instructions, retrieved memory contents, model outputs, or secrets. Only SHA-256 hash prefixes (`query_hash`), IDs (`retrieved_memory_ids`, `applied_rule_ids`), provider/model identifiers, redacted `fallback_reason` (via `sanitize_secret` + truncated `<= 500` chars), `outcome`, `source_surface`, `visibility`, and timestamps are stored.
- **`INV-07` (Two-Person Human Approval Gate)**: `system_learner` MUST NEVER auto-activate a learned rule (`status='active'`). All machine-proposed rules enter `status='pending'` with a paired `ai_feedback_records` row (`status='pending_review'`) and require an authenticated human with `learning:approve` (non-seed token, non-client, `reviewer_username != contributed_by_username`) to activate via `review_feedback`.
- **`INV-08` (Deterministic Chronology)**: For any `mistake_episode` with `occurred_at < observation.occurred_end`, consolidation MUST NEVER overwrite `observation.statement` or transition `observation.status` backward to reflect stale/backfill evidence; it appends a dated historical note `(YYYY-MM-DD: earlier state)` to `mistake_observation_history` instead.
- **`INV-09` (SEC-07 Internal Attribution & Auth Boundary)**: Every internal LLM call passes `username=PB_M8_SYSTEM_LEARNER_USER` (`"system_learner"`). `POST /client-kit/reports/ingest` is explicitly excluded from the unauthenticated `/client-kit/*` bypass in `server/api.py` and enforces `auth._require_capability(...)`.
- **`INV-10` (Backward Compatibility & Non-Regression)**: `_V31_OPTIONAL_ROUTER_SPECS` in `server/api.py` MUST NOT be altered. Existing `AuditHook`, `LearnedRulesProvider`, and `UATStatusProvider` signatures, `submit_feedback`/`review_feedback` return contracts, `hsg_query` filtering for non-invalidated memories, and `client_kit` download routes MUST remain 100% intact.

---

## 3. Architecture Overview

```mermaid
flowchart TD
    subgraph P1["Phase 1: Episode Ledger, Quarantine & Echo Stripping"]
        RS["runtime_settings.py\nrun_rag_chat / run_pm_doc_generation / _stream_rag_or_doc"] --> EP["record_ai_episode()\nTable: ai_episodes (metadata_only)"]
        RS --> LRA["learned_rule_applications\n(+episode_id, outcome, score)"]
        HSG["memory/hsg.py\nquarantine_mistake_memories()\nrestore_quarantined_memory()"] --> MEM["memories\n(feedback_score, salience,\nmeta.invalidated / superseded_by)"]
        MEM --> DEC["memory/decay.py\napply_decay() live feedback_score"]
        ECHO["security_guards.py\nstrip_memory_echo_blocks()"] --> HSG
    end

    subgraph P2["Phase 2: Automated Mistake Detection & Zero-Touch Capture"]
        FB["learning_engine.py\nsubmit_feedback / review_feedback"] --> OBSV["v31_contracts.py\nMistakeSignalObserver"]
        OR["brain.oracle / brain.rca"] --> OBSV
        GW["Gateway fallback_reason /\ngateway_usage_daily.error_count"] --> OBSV
        API_IN["POST /learning/ingest-report\nPOST /client-kit/reports/ingest\nMCP: projectbrain_report_mistake"] --> OBSV
        OBSV --> ECHO
        ECHO --> ME["Table: mistake_episodes\n(claim_type: agent_claim | verified_fact)"]
    end

    subgraph P3["Phase 3: Iterative Consolidator & Auto-Proposed LR-n"]
        ME --> MC["mistake_consolidator.py\n1. Deterministic pre-triage\n2. LLM relation / deterministic fallback\n3. Python chronology guard"]
        MC --> MO["Table: mistake_observations\n+ mistake_observation_history"]
        MC -->|"changes / ends"| HSG
        MC -->|"proof_count >= 2\nor critical verified"| LR["learning_engine._allocate_and_insert_rule_row\n(status='pending', contributor='system_learner')"]
    end

    subgraph P4["Phase 4: Living Project Pitfalls Page, MCP & UI"]
        MO -->|"delta_ops +\npartition_retracted()"| LP["Table: project_living_pages\n(slug='pitfalls', version, based_on)"]
        LP --> MCP_R["MCP: projectbrain_get_project_pitfalls\nGET /learning/pitfalls-page (0 LLM)"]
        LR --> UI["static/modules/learning_hub.js\nMachine-Proposed / Observations / Pitfalls"]
        MO --> UI
        LP --> UI
        LR -->|"2-person human approve"| ACT["Active LR-n Rule\n(nonce-wrapped recall)"]
        ACT --> RS
    end
```

---

## 4. Database Schema (`migrations/017_m8_v2_self_learning.sql` & `_TENANT_COMMON_STATEMENTS`)

All 5 tables below are appended to `_PROJECT_ROOT_TABLES` in `src/projectbrain/core/db.py` and `_TENANT_COMMON_STATEMENTS` in `src/projectbrain/core/tenant_manager.py`, and written to `src/projectbrain/migrations/017_m8_v2_self_learning.sql`.

### 4.1 Table `ai_episodes` (Phase 1 — Metadata-Only AI Execution Ledger)

```sql
CREATE TABLE IF NOT EXISTS ai_episodes (
    episode_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    query_hash TEXT NOT NULL,
    retrieved_memory_ids TEXT NOT NULL DEFAULT '[]',
    applied_rule_ids TEXT NOT NULL DEFAULT '[]',
    provider_used TEXT NOT NULL DEFAULT 'local_rag',
    model_used TEXT NOT NULL DEFAULT '',
    fallback_reason TEXT,
    outcome TEXT NOT NULL DEFAULT 'ok',
    source_surface TEXT NOT NULL DEFAULT 'rag',
    actor_username TEXT,
    visibility TEXT NOT NULL DEFAULT 'internal',
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_episodes_proj_ts
    ON ai_episodes(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_episodes_query_hash
    ON ai_episodes(project_id, query_hash);
CREATE INDEX IF NOT EXISTS idx_ai_episodes_outcome
    ON ai_episodes(project_id, outcome, created_at);
```

Column semantics:
- `episode_id`: `ep_{uuid4().hex}`.
- `query_hash`: first 32 hex chars of `SHA-256(normalized_query)` (NO raw query text!).
- `retrieved_memory_ids`: JSON array of HSG memory IDs retrieved for this call (empty `[]` for `client_visible` portal calls if internal IDs must be stripped).
- `applied_rule_ids`: JSON array of `learned_knowledge_rules.id` (or `rule_code`) applied in the nonce block.
- `fallback_reason`: `None` on nominal completion; sanitized + truncated (`<= 500` chars) error summary if fallback occurred.
- `outcome`: one of `{"ok", "fallback", "error", "empty_context", "feedback_flagged", "feedback_confirmed"}`.
- `source_surface`: e.g. `"pm_search"`, `"copilot"`, `"doc_generation"`, `"rag_stream"`, `"doc_stream"`, `"ai_oracle"`, `"mcp_tool"`.
- `visibility`: `"internal"` | `"client_visible"`.

### 4.2 Extension to `learned_rule_applications` (Phase 1 — Idempotent `ALTER TABLE`)

Existing columns remain unchanged: `id`, `project_id`, `rule_id`, `source_surface`, `query_hash`, `actor_username`, `outcome`, `created_at`.
Add two nullable columns in:
1. `_TENANT_COMMON_STATEMENTS` (`CREATE TABLE IF NOT EXISTS learned_rule_applications (...)`)
2. `_ensure_m8v2_columns_sqlite` / `_ensure_m8v2_columns_pg` inside `src/projectbrain/core/tenant_manager.py` (invoked alongside `_ensure_doc_v2_columns_on_conn`!)
3. Documented header comment in `017_m8_v2_self_learning.sql` (following `016_ges_odc_gateway_ecosystem.sql` convention because SQLite 3 lacks `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`).

New columns:
- `episode_id TEXT` (nullable; joins `ai_episodes.episode_id`)
- `score REAL` (nullable; normalized retrieval match score recorded by `retrieve_matching_rules`)
- Index: `CREATE INDEX IF NOT EXISTS idx_rule_apps_episode ON learned_rule_applications(project_id, episode_id);`

### 4.3 Table `mistake_episodes` (Phase 2 — Structured Failure / Correction Signals)

```sql
CREATE TABLE IF NOT EXISTS mistake_episodes (
    mistake_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    episode_id TEXT,
    signal_source TEXT NOT NULL,
    claim_type TEXT NOT NULL DEFAULT 'agent_claim',
    source_surface TEXT NOT NULL DEFAULT 'mcp_tool',
    doc_key TEXT,
    subject TEXT NOT NULL,
    facet TEXT NOT NULL,
    summary TEXT NOT NULL,
    method_and_evidence TEXT DEFAULT '',
    rejected_alternative TEXT DEFAULT '',
    source_memory_ids TEXT NOT NULL DEFAULT '[]',
    severity TEXT NOT NULL DEFAULT 'medium',
    visibility TEXT NOT NULL DEFAULT 'internal',
    status TEXT NOT NULL DEFAULT 'open',
    actor_username TEXT,
    dedup_hash TEXT,
    occurred_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mistake_ep_proj_status
    ON mistake_episodes(project_id, status, occurred_at);
CREATE INDEX IF NOT EXISTS idx_mistake_ep_subject_facet
    ON mistake_episodes(project_id, subject, facet);
CREATE INDEX IF NOT EXISTS idx_mistake_ep_dedup
    ON mistake_episodes(project_id, dedup_hash);
```

Allowed enum values (validated in Python):
- `signal_source`: `{"human_feedback", "oracle_verdict", "rca_finding", "pb_test", "pb_review", "pb_security", "gateway_fallback", "contradiction", "mcp_agent"}`
- `claim_type`: `{"agent_claim", "verified_fact"}`
  - Execution-verified sources (`pb_test`, `oracle_verdict`, `pb_security` with deterministic scanner evidence, human-approved `review_feedback`) default to `"verified_fact"` when evidence is non-empty.
  - Self-reported coding-agent narratives, `gateway_fallback`, and unreviewed notes default to `"agent_claim"` unless backed by explicit command/file verification evidence.
- `severity`: `{"critical", "high", "medium", "low"}`
- `visibility`: `{"internal", "client_visible"}`
- `status`: `{"open", "consolidated", "dismissed"}`
- `dedup_hash`: `SHA-256(f"{project_id}|{signal_source}|{subject}|{facet}|{summary[:240]}|{occurred_day}")[:32]` to collapse duplicate retries inside the same UTC day without dropping genuinely recurring mistakes across runs.

### 4.4 Table `mistake_observations` (Phase 3 — Consolidated Atomic Beliefs)

```sql
CREATE TABLE IF NOT EXISTS mistake_observations (
    observation_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__shared__',
    branch TEXT NOT NULL DEFAULT 'main',
    subject TEXT NOT NULL,
    facet TEXT NOT NULL,
    statement TEXT NOT NULL,
    proof_count INTEGER NOT NULL DEFAULT 1,
    source_episode_ids TEXT NOT NULL DEFAULT '[]',
    source_memory_ids TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active',
    visibility TEXT NOT NULL DEFAULT 'internal',
    severity TEXT NOT NULL DEFAULT 'medium',
    proposed_rule_id TEXT,
    simhash TEXT,
    occurred_start BIGINT NOT NULL,
    occurred_end BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mistake_obs_proj_status
    ON mistake_observations(project_id, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_mistake_obs_subj_facet
    ON mistake_observations(project_id, subject, facet, status);
```

Allowed enum values:
- `status`: `{"active", "superseded", "ended"}`
- `visibility`: `{"internal", "client_visible"}` (lattice: once `"internal"`, never downgraded to `"client_visible"` by a subsequent `"client_visible"` episode).
- `severity`: `{"critical", "high", "medium", "low"}` (max severity wins across merged episodes).

### 4.5 Table `mistake_observation_history` (Phase 3 — Evolution & Backfill Audit Trail)

```sql
CREATE TABLE IF NOT EXISTS mistake_observation_history (
    history_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    previous_statement TEXT,
    new_statement TEXT NOT NULL,
    relation TEXT NOT NULL,
    trigger_mistake_id TEXT NOT NULL,
    recorded_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mistake_obs_hist_obs
    ON mistake_observation_history(project_id, observation_id, recorded_at);
```

Allowed enum values:
- `relation`: `{"created", "repeats", "changes", "ends"}`

### 4.6 Table `project_living_pages` (Phase 4 — Living Project Pitfalls & Patterns Page)

```sql
CREATE TABLE IF NOT EXISTS project_living_pages (
    page_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__shared__',
    branch TEXT NOT NULL DEFAULT 'main',
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    content_md TEXT NOT NULL DEFAULT '',
    blocks_json TEXT NOT NULL DEFAULT '[]',
    based_on_observation_ids TEXT NOT NULL DEFAULT '[]',
    version INTEGER NOT NULL DEFAULT 1,
    visibility TEXT NOT NULL DEFAULT 'internal',
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, source_id, branch, slug)
);
CREATE INDEX IF NOT EXISTS idx_living_pages_proj_slug
    ON project_living_pages(project_id, slug, updated_at);
```

Schema of each entry inside `blocks_json`:
```json
{
  "block_id": "blk_obs_abc123",
  "heading": "auth / token-refresh",
  "body_md": "Avoid reusing rotated refresh tokens across parallel CLI tabs (proof_count: 3, severity: high).",
  "based_on_observation_ids": ["obs_abc123"],
  "retracted_notes": [],
  "visibility": "internal",
  "updated_at": 1766240000000
}
```

---

## 5. Detailed Phase Specifications

### 5.1 Phase 1 — Episode Ledger, Source-Memory Quarantine & Echo-Loop Stripping

#### 5.1.1 Echo-Loop Stripping (`src/projectbrain/server/security_guards.py`)
```python
def strip_memory_echo_blocks(text: str) -> str:
```
Behavior:
- When `PB_M8_ECHO_STRIP_ENABLED` is truthy (default `true`), strips all matched prompt-injected / recalled memory blocks **including their inner bodies**:
  1. `<pb_learned_rules_[^>]+>.*?</pb_learned_rules_[^>]+>` (case-insensitive, `re.DOTALL`)
  2. `<pb_doc_nonce_[^>]+>.*?</pb_doc_nonce_[^>]+>` (case-insensitive, `re.DOTALL`)
  3. `<pb_pitfalls_[^>]+>.*?</pb_pitfalls_[^>]+>` (case-insensitive, `re.DOTALL`)
  4. `<hindsight_memory(?:\s[^>]*)?>.*?</hindsight_memory>` (case-insensitive, `re.DOTALL`)
  5. `\[BEGIN LEARNED_RULES[^\]]*\].*?\[END LEARNED_RULES[^\]]*\]` (case-insensitive, `re.DOTALL`)
- Unclosed stray opening/closing delimiter tags matching the above prefixes are also removed cleanly (delegating stray tag cleanup to existing `_PB_DELIMITER_RE` logic).
- Collapses excessive blank lines (`\n{3,}` → `\n\n`) and returns `.strip()`.
- Non-string input returns `"" if text is None else str(text)`.
- Invoked on:
  - `add_hsg_memory` in `src/projectbrain/memory/hsg.py` before simhash/embedding/storage (skip only when `metadata.get("is_learned_rule")` is True? No — rule content itself is formatted as plain `[LR-xxx · góp ý bởi @user]` without outer `<pb_learned_rules_*>` tags, so stripping never harms real rules!).
  - `submit_feedback` / `record_mistake_signal` / `mistake_consolidator` before extracting `summary`, `method_and_evidence`, `rejected_alternative`, and `statement`.
  - If stripping leaves empty text on an incoming non-rule mistake episode, the episode is discarded/skipped (no echo-only noise recorded).

#### 5.1.2 `record_ai_episode` & Application Outcome Enrichment (`src/projectbrain/ai/runtime_settings.py` + `learning_engine.py`)
```python
def record_ai_episode(
    *,
    project_id: Optional[str],
    query: str,
    retrieved_memory_ids: Sequence[str] = (),
    applied_rule_ids: Sequence[str] = (),
    provider_used: str = "local_rag",
    model_used: str = "",
    fallback_reason: Optional[str] = None,
    outcome: Optional[str] = None,
    source_surface: str = "rag",
    source_id: Optional[str] = None,
    branch: str = "main",
    actor_username: Optional[str] = None,
    visibility: Optional[str] = None,
    application_ids: Sequence[str] = (),
    rule_scores: Optional[Mapping[str, float]] = None,
    secrets_to_redact: Sequence[str] = (),
) -> Optional[str]:
```
Behavior:
- If `project_id` is empty/None, returns `None` without error (keeps unit tests calling `run_rag_chat` without `project_id` 100% green).
- Computes `query_hash = hashlib.sha256(" ".join(query.strip().lower().split()).encode("utf-8")).hexdigest()[:32]`. **Never stores `query`**.
- Strips empty IDs and deduplicates `retrieved_memory_ids` and `applied_rule_ids` preserving order. If `visibility == "client_visible"`, stores `retrieved_memory_ids = []` so internal memory IDs never leak into client-scoped rows.
- Determines `outcome`:
  - Explicit `outcome` if provided and valid; else
  - `"fallback"` if `fallback_reason` is non-empty; else
  - `"empty_context"` if `retrieved_memory_ids` is empty; else
  - `"ok"`.
- Sanitizes `fallback_reason` with `sanitize_secret(fallback_reason, *secrets_to_redact)` and truncates to `500` chars.
- Inserts into `ai_episodes` inside `tenant_context(proj, _effective_root_branch())`.
- If `application_ids` (or matching `(project_id, rule_id, query_hash)` rows created in this request) are supplied, updates `learned_rule_applications`:
  - `episode_id = episode_id`
  - `outcome = eff_outcome` (e.g., `"applied_ok"`, `"applied_fallback"`, `"applied_error"`, or `"applied_empty_context"`)
  - `score = rule_scores.get(rule_id)` when provided.
- **Exception isolation**: logging failures emit `logger.debug(...)` and return `None`; episode capture MUST NEVER fail a user's RAG chat or document generation response.
- Wired into:
  1. `run_rag_chat(...)` — all return paths (`local_rag`, `auto` no candidate, `auto` success, `auto` fallback, explicit success, explicit fallback). Adds `"episode_id": episode_id` to returned dict.
  2. `run_pm_doc_generation(...)` — all return paths. Adds `"episode_id": episode_id`.
  3. `_stream_rag_or_doc(...)` — emits `episode_id` in the terminal metadata/done payload (including `fallback_reason` and `applied_learned_rules`).
- Extends `SQLLearnedRulesProvider.retrieve_matching_rules(...)` with optional `episode_id: Optional[str] = None` and returns `application_id` inside each returned rule dict (or records `score = item["score"]` directly in `INSERT INTO learned_rule_applications`), so `_resolve_learned_rules_context` passes `application_ids` & `rule_scores` back to `record_ai_episode` cleanly.
- When `fallback_reason` is non-empty, `record_ai_episode` also notifies `get_mistake_signal_observer().record_mistake_signal(...)` with `signal_source="gateway_fallback"`, `claim_type="agent_claim"`, `severity="low"` (escalating to `"medium"` if repeated), `episode_id=episode_id`, metadata-only summary (no raw prompt text!).

#### 5.1.3 Grounded Source-Memory Quarantine & Restore (`src/projectbrain/memory/hsg.py` + `decay.py`)
```python
def quarantine_mistake_memories(
    project_id: str,
    memory_ids: Sequence[str],
    *,
    reason: str,
    superseded_by: Optional[str] = None,
    feedback_score_delta: Optional[float] = None,
    salience_decay_step: float = 0.2,
    salience_floor: float = 0.1,
    actor_username: str = "system_learner",
    branch: str = "main",
    source_id: str = "__default__",
) -> Dict[str, Any]:
```
```python
def restore_quarantined_memory(
    project_id: str,
    memory_id: str,
    *,
    actor_username: str,
    reason: str = "manual_restore",
    branch: str = "main",
    source_id: str = "__default__",
) -> Dict[str, Any]:
```
Behavior of `quarantine_mistake_memories`:
- Resolves each `mid` across candidate tenant contexts `(hinted proj/branch/src, requested proj/branch/src, __shared__, __default__)` matching `_purge_rule_from_hsg`.
- Reads current `meta` JSON, `feedback_score`, and `salience` from `memories`.
- Preserves prior values **only on first quarantine** (idempotent across repeated calls):
  - `meta["prev_feedback_score"] = old_fs` (if not already set)
  - `meta["prev_salience"] = old_sal` (if not already set)
- Stamps quarantine metadata:
  - `meta["invalidated"] = True`
  - `meta["invalidation_reason"] = str(reason or "mistake_confirmed")[:300]`
  - `meta["invalidated_at"] = now_ms`
  - `meta["invalidated_by"] = actor_username`
  - If `superseded_by`: `meta["superseded_by"] = str(superseded_by)`
- Updates row in place (**never deletes row** — auditable & restorable!):
  - `new_fs = float(old_fs or 0.0) - abs(delta)` where `delta = feedback_score_delta if feedback_score_delta is not None else env_penalty` (`PB_M8_FEEDBACK_SCORE_PENALTY`, default `1.0`).
  - `new_sal = max(salience_floor, float(old_sal if old_sal is not None else 0.5) - abs(salience_decay_step))`
  - `UPDATE memories SET feedback_score = ?, salience = ?, meta = ?, updated_at = ? WHERE id = ?`
- Calls `invalidate_source_query_cache(proj)` once if at least one memory was updated.
- Returns `{"project_id": proj, "quarantined_ids": [...], "skipped_ids": [...], "count": len(quarantined_ids)}`.

Behavior of `restore_quarantined_memory`:
- Clears `invalidated`, `invalidation_reason`, `invalidated_at`, `invalidated_by`, `superseded_by` from `meta` (archiving restoration metadata `meta["restored_at"]`, `meta["restored_by"]`, `meta["restore_reason"]`).
- Restores `feedback_score` and `salience` from `prev_feedback_score` / `prev_salience` if present, then pops those backup keys.
- Calls `invalidate_source_query_cache(proj)` and emits `AuditHook.record_audit(entity_type="memory", action="restore_quarantined_memory", ...)`.
- Returns `{"project_id": proj, "memory_id": memory_id, "restored": True, "feedback_score": ..., "salience": ...}` (or raises `LookupError` if not found).

Quarantine filter update in `_memory_passes_learned_rule_quarantine(...)` (`src/projectbrain/memory/hsg.py:1054`):
- **Before** the `if not is_rule: return True` short-circuit:
  ```python
  if m_meta.get("invalidated") is True or bool(str(m_meta.get("superseded_by") or "").strip()):
      return False
  ```
- Because `_memory_matches_source_target` (line 1163) calls `_memory_passes_learned_rule_quarantine` for every retrieved candidate in `hsg_query`, invalidated/superseded memories vanish immediately from retrieval while remaining intact in SQLite/PostgreSQL for audit and `restore_quarantined_memory`.

Update to `src/projectbrain/memory/decay.py`:
- Line 151–152 currently clamps `act = max(0, fs)`. Extend to:
  ```python
  raw_fs = float(dict_m.get("coactivations") or dict_m.get("feedback_score") or 0.0)
  base_sal = float(dict_m["salience"] if dict_m["salience"] is not None else 0.5)
  if raw_fs >= 0.0:
      sal = max(0.0, min(1.0, base_sal * (1.0 + math.log1p(raw_fs))))
  else:
      sal = max(0.05, min(1.0, base_sal / (1.0 + math.log1p(abs(raw_fs)))))
  ```
- Positive `feedback_score` boosts salience / hot tier as before; negative `feedback_score` actively dampens salience and prevents hot-tier promotion (`pick_tier` already requires `coactivations > 5`).

---

### 5.2 Phase 2 — Automated Mistake Detection & Zero-Touch Capture

#### 5.2.1 Acyclic Contract `MistakeSignalObserver` (`src/projectbrain/graphify_engine/v31_contracts.py`)
Mirrors `AuditHook` cleanly:
```python
class MistakeSignalObserver(ABC):
    """M8 v2 (`mistake_consolidator.py`) implements; learning_engine, brain.oracle, brain.rca, runtime_settings, routes invoke."""

    @abstractmethod
    def record_mistake_signal(
        self,
        *,
        project_id: str,
        signal_source: str,
        summary: str,
        subject: str = "general",
        facet: str = "behavior",
        claim_type: str = "agent_claim",
        method_and_evidence: str = "",
        rejected_alternative: str = "",
        source_memory_ids: Optional[List[str]] = None,
        episode_id: Optional[str] = None,
        source_surface: str = "mcp_tool",
        source_id: str = "__default__",
        branch: str = "main",
        doc_key: Optional[str] = None,
        severity: str = "medium",
        visibility: str = "internal",
        actor_username: Optional[str] = None,
        occurred_at: Optional[int] = None,
    ) -> Optional[str]:
        """Persist a normalized mistake episode and return `mistake_id` (or `None` if deduplicated/skipped)."""
```
Companion classes/functions in `v31_contracts.py`:
- `NoOpMistakeSignalObserver(MistakeSignalObserver)` returning `None`.
- `register_mistake_signal_observer(observer: Optional[MistakeSignalObserver]) -> Optional[MistakeSignalObserver]`
- `get_mistake_signal_observer() -> MistakeSignalObserver` (falls back to `_NOOP_MISTAKE_SIGNAL_OBSERVER`)
- Update `reset_v31_contracts()` to clear `_mistake_signal_observer = None`.
- Export all new symbols in `__all__`.

#### 5.2.2 Automatic Signal Producers

| Producer | Exact Hook Location | `signal_source` | `claim_type` | `severity` | Key Mapping |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `learning_engine.submit_feedback` | Right after `_emit_audit(...)` (line ~730) | `"human_feedback"` | `"agent_claim"` (escalated to `"verified_fact"` upon review approval) | `sev` from feedback | `subject = eff_doc_key or surface`, `facet = fb_type`, `summary = correction`, `rejected_alternative = ai_original_answer[:1000]`, `source_memory_ids = eff_mem_ids`, `visibility = eff_vis` |
| `learning_engine.review_feedback` | After approval/reject commit (skip when `dry_run=True` or `submitter == system_learner` to prevent loop!) | `"human_feedback"` | `"verified_fact"` (on `approve`) | `fb["severity"]` | On `approve`, also triggers `quarantine_mistake_memories` on `source_mem_ids` (in addition to existing bounded salience decay, preserving `superseded_by=rule_code`). On `reject` of a `system_learner` proposed rule, marks pending rule non-active (`status='revoked'`) and records dismissed signal. |
| `OracleKnowledgeJudgePlugin.execute` | Before `return {..., "verdict": verdict, ...}` (`brain_consumer_plugins.py:1662`) | `"oracle_verdict"` | `"verified_fact"` if `violated_rules` or `unmet_criteria` else `"agent_claim"` | `"high"` if `violated_rules` else `"medium"` | Trigger ONLY when `verdict` normalized lower is in `{"fail", "failed", "reject", "rejected", "violated", "error", "mismatch"}` or `bool(violated_rules)`. `subject = test_intent_id or version_tag or "oracle"`, `facet = "oracle_verdict"`, `method_and_evidence = json.dumps({"violated_rules": violated_rules, "unmet_criteria": unmet_criteria})[:4000]`. |
| `RCATriageMemoryPlugin.execute` | Before `return {..., "incident_id": ...}` (`brain_consumer_plugins.py:2341`) | `"rca_finding"` | `"verified_fact"` if `occurrence_count >= 2` else `"agent_claim"` | `row["severity"]` | Trigger on every non-resolved incident (`incident_status != "resolved"`). `subject = fault_domain`, `facet = signature_hash[:24]`, `summary = normalized_signature`, `method_and_evidence = self_heal_hint`. |
| `runtime_settings.record_ai_episode` | When `fallback_reason` is non-empty | `"gateway_fallback"` | `"agent_claim"` | `"low"` | Metadata-only: `subject = provider_used`, `facet = source_surface`, `summary = f"Fallback triggered: {clean_err[:240]}"`, `episode_id = episode_id`, `visibility = "internal"`. |
| `gateway.proxy` error summary (read-only health) | Helper `get_gateway_error_signals(project_id, since_ms)` reading `gateway_usage_daily.error_count` | `"gateway_fallback"` | `"agent_claim"` | `"medium"` | Read-only signal with **zero schema change** to gateway tables; surfaced during consolidation pass or diagnostics. |

> [!IMPORTANT]
> Every producer MUST wrap `get_mistake_signal_observer().record_mistake_signal(...)` in a `try/except Exception` block logging at `DEBUG` level so observer failures NEVER break feedback submission, oracle checks, RCA triage, or AI chat responses.

#### 5.2.3 Authenticated Project-Scoped Ingest Endpoints

Both endpoints share one backend helper `ingest_mistake_report(project_id, payload, *, actor_username, actor_persona, actor_role)` inside `mistake_consolidator.py` (mapped strictly to `source_surface="mcp_tool"` per existing `VALID_SOURCE_SURFACES`).

1. **Primary route** (`src/projectbrain/server/routes/learning.py`): `POST /learning/ingest-report`
   - Already covered by `_PROTECTED_REST_PREFIXES` and `_PROJECT_SCOPED_PREFIXES`.
   - NOT added to `_CLIENT_ALLOWED_WRITE_PATTERNS` → `portal:only` accounts receive `403`.
   - Auth: `auth._require_capability(request, min_role="collaborator", capability="learning:submit_feedback", project_id=req.project_id)`.
2. **Client-Kit / Coding-Agent convenience route** (`src/projectbrain/server/routes/client_kit.py`): `POST /client-kit/reports/ingest`
   - Auth: **Explicit** `auth._require_capability(request, min_role="collaborator", capability="learning:submit_feedback", project_id=req.project_id)` AND carve-out in `src/projectbrain/server/api.py`:
     ```python
     # line ~1157: keep downloads public, keep report ingest strictly authenticated
     or (path.startswith("/client-kit/") and not path.startswith("/client-kit/reports/"))
     ```
   - Rejects unauthenticated requests (`401`) and `portal:only` clients (`403`).
   - Does **NOT** modify `_V31_OPTIONAL_ROUTER_SPECS`.

Request schema (`MistakeReportIngestRequest`):
```python
class MistakeReportIngestRequest(BaseModel):
    project_id: str
    report_kind: Literal["pb_test", "pb_review", "pb_security", "mcp_agent", "contradiction"]
    source_id: str = "__default__"
    branch: str = "main"
    doc_key: Optional[str] = None
    subject: str = Field(..., min_length=1, max_length=200)
    facet: str = Field(default="general", min_length=1, max_length=120)
    summary: str = Field(..., min_length=1, max_length=4000)
    method_and_evidence: str = Field(default="", max_length=8000)
    rejected_alternative: str = Field(default="", max_length=4000)
    claim_type: Optional[Literal["agent_claim", "verified_fact"]] = None
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    visibility: Literal["internal", "client_visible"] = "internal"
    source_memory_ids: List[str] = Field(default_factory=list)
    episode_id: Optional[str] = None
    occurred_at: Optional[int] = None
    items: Optional[List[MistakeReportItem]] = None  # optional batch of <= 50 findings
```
Mapping rules:
- `report_kind` maps directly to `signal_source`.
- Always forces `source_surface="mcp_tool"`.
- If `items` is provided (e.g., `/pb-review` emitting multiple findings or `/pb-test` emitting multiple failed tests), caps batch size at `50` items (`400` if exceeded).
- Strips echo blocks (`strip_memory_echo_blocks`), prompt-injection delimiters (`strip_prompt_injection_delimiters`), and external images (`strip_external_markdown_images`) from all text fields before insert.
- Returns `{"status": "ok", "project_id": proj, "source_surface": "mcp_tool", "ingested_count": n, "deduplicated_count": d, "mistake_ids": [...]}`.

---

### 5.3 Phase 3 — Iterative Consolidator & Auto-Proposed `LR-n` Directives

New dedicated module: **`src/projectbrain/graphify_engine/mistake_consolidator.py`**.
Auto-registers `SQLMistakeSignalObserver` via `register_mistake_signal_observer(...)` on module import (mirroring `SQLLearnedRulesProvider` in `learning_engine.py`).

#### 5.3.1 Consolidation Pipeline (`consolidate_project_mistakes`)
```python
async def consolidate_project_mistakes(
    project_id: str,
    *,
    batch_size: Optional[int] = None,
    use_llm: bool = True,
    source_id: str = "__shared__",
    branch: str = "main",
    actor_username: str = "system_learner",
) -> Dict[str, Any]:
```
Step-by-step execution per `open` row in `mistake_episodes` (ordered deterministically by `(occurred_at ASC, created_at ASC)`):

1. **Sanitize & Guard**:
   - Run `strip_memory_echo_blocks` on `summary`, `method_and_evidence`, `rejected_alternative`.
   - If sanitized `summary` is empty, mark `status='dismissed'` and continue.
2. **Deterministic Pre-Triage (CPU-only, zero LLM tokens)**:
   - Fetch active/recent `mistake_observations` for `(project_id, branch)`.
   - Compute similarity score against each existing observation:
     - Exact `(subject, facet)` match bonus: `+0.35`.
     - 64-bit `simhash` similarity: `1.0 - (hamming_dist / 64.0)`.
     - `_tf_cosine_similarity(ep_text, obs_text)` from `learning_engine.py` (multilingual EN/VI/JA).
     - Combined `triage_score = max(tf_cos, 0.7 * simhash_sim) + subject_facet_bonus`.
   - Select top candidate observation(s) with `triage_score >= 0.45` (max `5` candidates passed to classifier). If **zero** candidates qualify, short-circuit to `relation = "created"` (no LLM call needed!).
3. **Relation Classification (Hindsight Core Split)**:
   - Allowed relations: `{"unrelated", "repeats", "changes", "ends"}`.
   - **LLM path** (used ONLY when `use_llm=True`, `PB_AI_PROVIDER != "local_rag"`, and a healthy local gateway model alias is resolved):
     - Acquires module-level `asyncio.Semaphore(max(1, min(2, max_concurrent)))`.
     - Calls `gateway.proxy.invoke_internal_chat(messages, model_alias, username=PB_M8_SYSTEM_LEARNER_USER, project_id=proj, stream=False, timeout=30.0)`.
     - System prompt enforces **concise** single-object JSON output:
       `{"relation": "unrelated|repeats|changes|ends", "target_observation_id": "...", "merged_statement": "<= 400 chars", "reason": "<= 200 chars"}`.
     - Caps `max_completion_tokens <= min(PB_M8_CONSOLIDATE_MAX_TOKENS, 16384)`.
     - Wraps candidate/episode texts inside randomized `<pb_doc_nonce_{nonce}>` tags stripped via `strip_prompt_injection_delimiters`.
     - Strict JSON validation; any exception, timeout, malformed JSON, or unknown `relation`/`target_observation_id` falls through immediately to the deterministic fallback!
   - **Deterministic fallback path**:
     - Let `best_obs` be top candidate, `best_sim` its `tf_cos`.
     - Detect end/retraction lexical markers (`_END_MARKERS`: `"fixed permanently"`, `"resolved"`, `"no longer"`, `"deprecated"`, `"removed"`, `"obsolete"`, `"invalidated"`, `"false positive"`, `"wrong"`, `"khong con"`, `"da sua"`, `"sai"`).
     - Detect change/supersede lexical markers (`_CHANGE_MARKERS`: `"instead"`, `"replaced by"`, `"changed to"`, `"migrated to"`, `"now uses"`, `"should be"`, `"thay vi"`, `"chuyen sang"`, `"cap nhat"`).
     - Classification rules:
       - If same `(subject, facet)` and negation/end markers present AND `best_sim >= 0.30` → `"ends"`.
       - Else if same `(subject, facet)` and change markers present AND `best_sim >= 0.25` → `"changes"`.
       - Else if `best_sim >= 0.58` OR (same `(subject, facet)` AND `best_sim >= 0.38`) → `"repeats"`.
       - Else → `"unrelated"` (creates new observation).
4. **Deterministic Python Chronology Enforcement (`INV-08` — NEVER delegated to LLM)**:
   - Compare `ep_ts = int(episode["occurred_at"])` against `obs_end = int(target_obs["occurred_end"])`:
   - **Case A: Older / Backfill Episode (`ep_ts < obs_end`)**:
     - `repeats`: merge `source_episode_ids` & `source_memory_ids`, `proof_count += 1`, `occurred_start = min(occurred_start, ep_ts)`, keep `occurred_end` and `statement` unchanged. Append history row (`relation="repeats"`).
     - `changes` or `ends`: **DO NOT** overwrite `target_obs.statement` and **DO NOT** flip `target_obs.status`! Format dated historical note: `f"({utc_date(ep_ts)}: earlier state: {sanitized_summary[:240]})"`. Append to `mistake_observation_history` with `previous_statement=target_obs.statement`, `new_statement=f"{target_obs.statement} {note}"` (only persisted in history; active observation keeps newer truth!).
   - **Case B: Current / Newer Episode (`ep_ts >= obs_end`)**:
     - `repeats`: merge IDs, `proof_count += 1`, `occurred_end = ep_ts`, `visibility = strictest(obs.visibility, ep.visibility)`, `severity = max_severity(obs.severity, ep.severity)`, optionally tighten `statement` only if existing statement is shorter and `merged_statement` is concise & clean. Log history (`relation="repeats"`).
     - `changes`: archive `previous_statement = obs.statement`, update `statement = new_statement`, merge IDs, `proof_count += 1`, `occurred_end = ep_ts`, enforce strictest visibility & max severity, log history (`relation="changes"`). Call `quarantine_mistake_memories` on any **old** `source_memory_ids` not present in the new episode (`superseded_by=observation_id`, `reason="observation_changed"`).
     - `ends`: transition `status = "ended"`, `occurred_end = ep_ts`, log history (`relation="ends"`). Call `quarantine_mistake_memories` on `obs.source_memory_ids` + `ep.source_memory_ids` (`reason="observation_ended"`).
     - `unrelated` (or no candidate): insert new `mistake_observations` row (`status="active"`, `proof_count=1`, `occurred_start=ep_ts`, `occurred_end=ep_ts`) and log history (`relation="created"`).
   - Mark processed `mistake_episodes` row `status = 'consolidated'`.
5. **Auto-Promotion to Pending `LR-n` Directive (`INV-07`)**:
   - Trigger condition on any `active` observation where `proposed_rule_id IS NULL`:
     - `proof_count >= PB_M8_PROMOTE_PROOF_THRESHOLD` (default `2`), **OR**
     - `severity == "critical"` AND observation contains at least one `claim_type == "verified_fact"` episode.
   - Steps:
     1. Compute `eff_vis = "internal"` if ANY source episode/memory is `"internal"` (strictest inheritance per `INV-04`).
     2. Insert paired `ai_feedback_records` row (`source_surface="mcp_tool"`, `feedback_type="domain_rule"`, `severity=obs.severity`, `submitted_by_username=system_learner`, `submitted_by_persona="system"`, `submitted_by_role="system"`, `visibility=eff_vis`, `status="pending_review"`, `user_correction_text=obs.statement`, `rationale=f"Auto-proposed from {obs.proof_count} mistake episodes ({obs.observation_id})"`).
     3. Call `_allocate_and_insert_rule_row(..., status="pending", contributed_by_username=system_learner, contributed_by_persona="system", approved_by_username="", approved_at=0, visibility=eff_vis)`.
     4. Update `mistake_observations.proposed_rule_id = rule_id`.
     5. Emit `AuditHook.record_audit(entity_type="learned_rule", action="auto_propose_pending_rule", actor_username=system_learner, ...)`.
6. **Living Page Delta Update**:
   - For every created/updated/changed/ended observation in the pass, invoke `sync_project_pitfalls_page(proj, source_id=source_id, branch=branch, changed_observation_ids=[...])`.

#### 5.3.2 Background Loop (`src/projectbrain/server/api.py` `lifespan`)
- `mistake_consolidation_loop()` runs every `PB_M8_CONSOLIDATE_INTERVAL_SECONDS` (default `300s`; skipped entirely if `0`).
- **Idle-aware guard**: checks `decay.active_q > 0`; if active RAG queries are executing, logs at `DEBUG` and defers immediately to the next tick.
- Enumerates known active project IDs from `master_projects` (fallback `["default"]` in single-DB SQLite mode), running `consolidate_project_mistakes(proj)` serially inside `asyncio.sleep(0)` yields.
- Started alongside `retention_purge_loop()` inside `server/api.py` `lifespan` and cancelled cleanly in `finally:`.

#### 5.3.3 `learning_engine.py` Amendments for Pending Auto-Proposed Rules
1. `VALID_RULE_STATUSES = ("pending", "active", "needs_revalidation", "superseded", "revoked")`.
2. `_allocate_and_insert_rule_row(...)`: add optional keyword parameters `status: str = "active"` and default `approved_by_username: str = ""`, `approved_at: int = 0`. Validate `status in ("pending", "active")`.
3. `review_feedback(...)`:
   - On `decision == "approve"`: check if a row already exists in `learned_knowledge_rules WHERE project_id = ? AND feedback_id = ? AND status = 'pending'`. If found:
     - Do **NOT** allocate a new `LR-n` code.
     - Run `detect_rule_conflicts` as usual (excluding the pending row itself because conflict check queries `status='active'`).
     - Update the existing pending row in place: `status='active'`, `approved_by_username=reviewer`, `approved_at=now`, updated `trigger_pattern`, `verified_correction`, `visibility` (allow downgrade `client_visible -> internal` only!), `responsible_owner`.
     - Proceed seamlessly with Step 2 (HSG reflective memory insert with salience `0.95`), Step 3 (quarantine/decay), Step 4 (supersede), and Step 5 (audit).
   - On `decision == "reject"`: if a pending `learned_knowledge_rules` row exists for `feedback_id`, update `status='revoked'`, `updated_at=now`, and audit-log rejection so it never remains queued in `pending`.
4. `list_learned_rules(...)`: keep default `status="active"` unchanged so existing callers and portal clients never see `pending` rules unless explicitly queried with `status="pending"` by an internal user (`client_only=True` ALWAYS overrides `status` to `"active"` and `visibility` to `"client_visible"`!).
5. `get_attribution_report(...)`: cleanly represent `contributed_by_username="system_learner"` and `approved_by_username=""` (maps empty approver to `"pending_approval"` in exported CSV/XLSX display cell without raising `TypeError`).

---

### 5.4 Phase 4 — Living Project Pitfalls Page (`delta_ops` + Retraction Tracking), MCP Tools & UI

#### 5.4.1 Block-Level `delta_ops` & `partition_retracted` (`mistake_consolidator.py`)
Allowed delta operations on `blocks_json`:
- `append_block`: append a new block `{block_id, heading, body_md, based_on_observation_ids, retracted_notes, visibility, updated_at}`.
- `update_block`: replace `body_md`, `heading`, `based_on_observation_ids`, `visibility`, `updated_at` **only** for matching `block_id`; leave all other blocks byte-for-byte untouched (prevents semantic drift!).
- `remove_block`: delete block matching `block_id`.
- `replace_all`: rebuild entire `blocks_json` from current `active` observations (used on initial build or when `grounding_gone == True`).

Retraction tracking:
```python
def partition_retracted(
    blocks: Sequence[Dict[str, Any]],
    observation_status_map: Mapping[str, str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
    """Return `(valid_blocks, retracted_blocks, grounding_gone)`.

    A block is retracted if any ID in its `based_on_observation_ids` maps to
    `ended`, `superseded`, or is absent from `observation_status_map`.
    `grounding_gone` is True iff `blocks` was non-empty and ALL blocks are retracted.
    """
```
Retraction reconciliation rules in `sync_project_pitfalls_page(...)`:
1. Call `partition_retracted(existing_blocks, obs_status_map)`.
2. If `grounding_gone` is `True`: emit `replace_all` from remaining `active` observations (produces clean empty-state Markdown if none remain).
3. For each retracted block:
   - If **zero** `based_on_observation_ids` on that block remain `active` → emit `remove_block(block_id)`.
   - If **some** IDs remain `active` → emit `update_block(block_id)` filtering `based_on_observation_ids` to remaining active IDs and appending concise note `"[Retracted earlier claim: <obs_id> ended]"` (or re-rendering from remaining active observations only).
4. For each newly `active` observation not yet represented → emit `append_block`.
5. For each updated `active` observation (`repeats`/`changes`) → emit `update_block` touching ONLY its block.
6. Compute page-level:
   - `based_on_observation_ids` = sorted unique union across all final blocks.
   - `visibility` = `"internal"` if ANY block is `"internal"`, else `"client_visible"`.
   - `content_md` = deterministic Markdown render of header + blocks (zero LLM tokens!).
   - Increment `version = existing_version + 1` **only** when `blocks_json` or `content_md` actually changed (idempotent no-op otherwise).

#### 5.4.2 REST API Contract (`src/projectbrain/server/routes/learning.py`)

| Method & Path | Auth / Role | Portal Client (`portal:only`) | Behavior |
| :--- | :--- | :--- | :--- |
| `GET /learning/pitfalls-page` | `min_role="reader"` | Allowed (see note below) | Zero-LLM read of `project_living_pages` (`slug` default `"pitfalls"`, `source_id`, `branch`). For `portal:only` clients, filters `blocks_json` to `visibility == "client_visible"` and re-renders `content_md` cleanly (**never returns `internal` blocks or internal observation IDs**). Add `"/learning/pitfalls-page"` to `_CLIENT_ALLOWED_GET_EXACT` ONLY if filtered client view is enabled; otherwise omit from `_CLIENT_ALLOWED_GET_EXACT` (spec locks: **omit** from `_CLIENT_ALLOWED_GET_EXACT` in v1 unless explicitly opted in — wait: check AC! Let's allow `client_visible` filtered view safely by returning `404`/empty when no `client_visible` blocks exist, OR blocking `portal:only` with `403`? Better: enforce strict `INV-04` — add `"/learning/pitfalls-page"` to `_CLIENT_ALLOWED_GET_EXACT` and return ONLY `client_visible` blocks with `internal` stripped, or return `empty` page when none exist!). |
| `GET /learning/episodes` | `min_role="reader"` | **403 Denied** | Lists metadata-only `ai_episodes` (filter: `outcome`, `source_surface`, `query_hash`, `limit`). |
| `GET /learning/observations` | `min_role="reader"` | **403 Denied** | Lists `mistake_observations` (filter: `status`, `subject`, `severity`, `limit`) with optional `include_history=true` embedding `mistake_observation_history`. |
| `POST /learning/consolidate` | `min_role="collaborator"`, `capability="learning:approve"` | **403 Denied** | Triggers `consolidate_project_mistakes(project_id, batch_size=..., use_llm=...)` and returns summary counts (`processed`, `created`, `repeated`, `changed`, `ended`, `backfill_guarded`, `proposed_rules`, `quarantined_memories`, `page_version`, `mode`). |
| `POST /learning/ingest-report` | `min_role="collaborator"`, `capability="learning:submit_feedback"` | **403 Denied** | Accepts `MistakeReportIngestRequest` (`pb_test`, `pb_review`, `pb_security`, `mcp_agent`, `contradiction`), maps to `source_surface="mcp_tool"`. |
| `POST /learning/memories/{memory_id}/restore` | `min_role="collaborator"`, `capability="learning:approve"` | **403 Denied** | Calls `restore_quarantined_memory(...)` and returns restored metadata & audit ID. |
| `POST /client-kit/reports/ingest` *(on `routes/client_kit.py`)* | `min_role="collaborator"`, `capability="learning:submit_feedback"` (explicit + `api.py` carve-out) | **403 Denied** | Same schema & handler as `POST /learning/ingest-report`. |

#### 5.4.3 MCP Tools (`src/projectbrain/ai/mcp.py`)

1. **`projectbrain_get_project_pitfalls`**
   - Annotations: `ToolAnnotations(readOnlyHint=True)`
   - Parameters: `project_id: Optional[str] = None`, `source_id: Optional[str] = None`, `branch: str = "main"`, `slug: str = "pitfalls"`
   - Auth: `_check_mcp_auth_context(target_proj, write=False, allow_portal=True)`
   - Behavior: Zero-LLM read of `project_living_pages` (supports `is_pb_remote_mode()` via `GET /learning/pitfalls-page`). If `auth_info["client_only"]`, returns strictly `client_visible` blocks only. Wraps returned text safely and includes version, `updated_at`, and `based_on` count.

2. **`projectbrain_report_mistake`**
   - Annotations: `ToolAnnotations(readOnlyHint=False)`
   - Parameters: `summary: str`, `subject: str = "general"`, `facet: str = "behavior"`, `report_kind: str = "mcp_agent"`, `method_and_evidence: str = ""`, `rejected_alternative: str = ""`, `claim_type: Optional[str] = None`, `severity: str = "medium"`, `visibility: str = "internal"`, `source_memory_ids: Optional[List[str]] = None`, `episode_id: Optional[str] = None`, `doc_key: Optional[str] = None`, `project_id: Optional[str] = None`, `source_id: Optional[str] = None`, `branch: str = "main"`
   - Auth: respects `check_read_only()` and `_check_mcp_auth_context(target_proj, write=True, allow_portal=False)` (internal team / coding agents only).
   - Behavior: Maps to `source_surface="mcp_tool"` and invokes `ingest_mistake_report(...)` (or `POST /learning/ingest-report` when `is_pb_remote_mode()`). Returns JSON string with `mistake_id`, `status`, `deduplicated`.

#### 5.4.4 UI Integration (`src/projectbrain/server/static/modules/learning_hub.js`)
Extend `state.activeSubTab` with 3 new sub-tabs alongside existing `queue | rules | ledger`:
- **`proposed` ("Machine-Proposed Lessons")**:
  - Fetches `GET /learning/rules?project_id=...&status=pending` + paired feedback details.
  - Displays contributor badge `@system_learner`, `rule_code` (`LR-xxx`), trigger, proposed verified correction, evidence `proof_count`, visibility badge, **Live Conflict Check (`dry_run=true`)**, and 1-click Approve / Reject actions reusing existing `submitReviewDecision(feedbackId, decision)` (gated by `learning:approve`).
- **`observations` ("Mistake Observations")**:
  - Fetches `GET /learning/observations?project_id=...&include_history=true`.
  - Filterable by `status` (`active`, `superseded`, `ended`, `all`) and `severity`.
  - Displays `subject / facet`, `statement`, `proof_count` pill, `occurred_start .. occurred_end`, linked `proposed_rule_id` chip, and expandable `mistake_observation_history` timeline showing `created` / `repeats` / `changes` / `ends` + backfill notes.
  - Includes "Run Consolidation" button calling `POST /learning/consolidate` (gated by `learning:approve`).
- **`pitfalls` ("Project Pitfalls Page")**:
  - Fetches `GET /learning/pitfalls-page?project_id=...` (zero-LLM read).
  - Renders `content_md` via safe escaping / existing DOMPurify sanitizer (zero raw `innerHTML` injection!), version badge, `updated_at`, visibility pill, and `based_on_observation_ids` chips.
- Portal client (`portal:only`) guard: hides `proposed`, `observations`, and `ledger` tabs; shows only `client_visible` active rules and `client_visible` pitfalls blocks.

---

## 6. Acceptance Criteria (Gherkin)

### Phase 1 — Episode Ledger, Quarantine & Echo-Loop Stripping

```gherkin
Feature: Phase 1 — Episode Ledger, Source-Memory Quarantine & Echo-Loop Stripping

  Scenario: AC-M8V2-01 Record metadata-only AI episode on RAG chat
    Given a project "proj_a" has an active learned rule "LR-001" and HSG memory "mem_1"
    When run_rag_chat executes with project_id="proj_a" and query="secret customer token 12345"
    Then a row is inserted into ai_episodes with query_hash equal to sha256 prefix (32 hex chars)
    And the raw text "secret customer token 12345" does not appear in any column of ai_episodes
    And retrieved_memory_ids contains "mem_1" and applied_rule_ids contains the rule id of "LR-001"
    And the matching learned_rule_applications row is updated with episode_id, score, and outcome

  Scenario: AC-M8V2-02 Record fallback_reason cleanly when LLM provider fails
    Given an explicit provider fails with error text containing an API key secret
    When run_rag_chat falls back to local_rag with project_id="proj_a"
    Then ai_episodes stores outcome="fallback", provider_used="local_rag", and a redacted fallback_reason
    And the raw API key secret is absent from fallback_reason

  Scenario: AC-M8V2-03 Grounded source-memory quarantine hides bad memory without deleting it
    Given an HSG memory "mem_bad" exists with feedback_score=0 and salience=0.8
    When quarantine_mistake_memories is called for ["mem_bad"] with reason="review_rejected" and superseded_by="LR-007"
    Then memories.feedback_score decreases below 0 and memories.salience decreases by 0.2 (floor 0.1)
    And memories.meta records invalidated=true, invalidation_reason="review_rejected", and superseded_by="LR-007"
    And hsg_query excludes "mem_bad" via _memory_passes_learned_rule_quarantine
    And the row "mem_bad" still exists in the memories table for audit

  Scenario: AC-M8V2-04 Restore quarantined memory reverses quarantine cleanly
    Given "mem_bad" was quarantined from original feedback_score=2.0 and salience=0.8
    When restore_quarantined_memory("proj_a", "mem_bad", actor_username="lead_pm") is called
    Then invalidated and superseded_by are cleared from meta
    And feedback_score=2.0 and salience=0.8 are restored
    And hsg_query returns "mem_bad" again

  Scenario: AC-M8V2-05 Decay honors negative feedback_score signal
    Given "mem_neg" has feedback_score=-3.0 and salience=0.8
    And "mem_pos" has feedback_score=3.0 and salience=0.8 with identical timestamps
    When decay.apply_decay runs with active_q=0
    Then "mem_neg" decays to a strictly lower salience than "mem_pos"

  Scenario: AC-M8V2-06 Echo-loop stripping prevents injected rules from re-entering memory
    Given input text contains "<pb_learned_rules_abcd1234>Rule body</pb_learned_rules_abcd1234>",
      "[BEGIN LEARNED_RULES]Old rule[END LEARNED_RULES]", and "<hindsight_memory>Recalled fact</hindsight_memory>"
      plus real content "Postgres port is 5432."
    When strip_memory_echo_blocks(text) runs
    Then only "Postgres port is 5432." remains
```

### Phase 2 — Automated Mistake Detection & Zero-Touch Capture

```gherkin
Feature: Phase 2 — Automated Mistake Detection & Zero-Touch Capture

  Scenario: AC-M8V2-07 MistakeSignalObserver captures human feedback automatically
    Given SQLMistakeSignalObserver is registered in v31_contracts
    When learning_engine.submit_feedback succeeds for project "proj_a"
    Then a mistake_episodes row is inserted with signal_source="human_feedback" and status="open"
    And reset_v31_contracts() clears the observer back to NoOpMistakeSignalObserver

  Scenario: AC-M8V2-08 Oracle failed verdict and RCA incident become mistake episodes
    Given OracleKnowledgeJudgePlugin returns verdict="fail" with violated_rules=["RULE-42"]
    And RCATriageMemoryPlugin returns incident_status="open" with occurrence_count=2
    Then two mistake_episodes rows are created with signal_source="oracle_verdict" and "rca_finding"
    And both carry claim_type="verified_fact"

  Scenario: AC-M8V2-09 Authenticated /pb-* report ingest maps to mcp_tool surface
    Given an authenticated collaborator calls POST /learning/ingest-report with report_kind="pb_test"
    Then HTTP 200 is returned with ingested_count=1 and source_surface="mcp_tool"
    And the stored mistake_episodes row has signal_source="pb_test" and status="open"

  Scenario: AC-M8V2-10 client-kit report ingest fails closed when unauthenticated
    When an unauthenticated client calls POST /client-kit/reports/ingest
    Then HTTP 401 is returned
    And GET /client-kit/manifest remains publicly accessible without breaking existing behavior

  Scenario: AC-M8V2-11 Portal client cannot ingest mistake reports
    Given an authenticated user with capability "portal:only"
    When they call POST /learning/ingest-report or POST /client-kit/reports/ingest
    Then HTTP 403 is returned
```

### Phase 3 — Iterative Consolidator & Auto-Proposed `LR-n` Directives

```gherkin
Feature: Phase 3 — Iterative Consolidator & Auto-Proposed LR-n Directives

  Scenario: AC-M8V2-12 Repeating episodes increment proof_count and merge evidence (deterministic fallback)
    Given PB_AI_PROVIDER="local_rag" and PB_ODC_LOCAL_ONLY="true"
    And two open mistake_episodes share subject="db" and facet="migration" with similar summaries
    When consolidate_project_mistakes("proj_a") runs
    Then one active mistake_observations row exists with proof_count=2
    And mistake_observation_history contains "created" and "repeats" entries
    And zero external HTTP requests are issued

  Scenario: AC-M8V2-13 Older backfill episode never overwrites newer observation state
    Given an active mistake_observation exists with statement="Use psycopg3 pool" and occurred_end=2000000
    When an open mistake_episode arrives with occurred_at=1000000 classified as "changes" or "ends" ("Use sqlite3 only")
    Then observation.statement remains "Use psycopg3 pool" and status remains "active"
    And mistake_observation_history appends a dated historical note "(YYYY-MM-DD: earlier state: ...)"

  Scenario: AC-M8V2-14 Newer changes/ends transition quarantines obsolete source memories
    Given an active observation references source_memory_ids=["mem_old"] with occurred_end=1000000
    When a newer episode (occurred_at=2000000) is classified as "ends"
    Then observation.status transitions to "ended" and history logs relation="ends"
    And "mem_old" is quarantined via quarantine_mistake_memories (meta.invalidated=true)

  Scenario: AC-M8V2-15 Auto-proposed LR-n rule respects 2-person approval gate
    Given PB_M8_PROMOTE_PROOF_THRESHOLD=2
    And a mistake_observation reaches proof_count=2 with visibility="internal"
    When consolidate_project_mistakes completes
    Then a learned_knowledge_rules row exists with status="pending" and contributed_by_username="system_learner"
    And a paired ai_feedback_records row exists with status="pending_review"
    And SQLLearnedRulesProvider.retrieve_matching_rules does NOT return the pending rule
    When a human reviewer with learning:approve calls review_feedback(..., decision="approve")
    Then the existing pending rule row is promoted in place to status="active" without allocating a duplicate LR-n code

  Scenario: AC-M8V2-16 Critical verified_fact bypasses proof_count=2 threshold
    Given a single mistake_episode has signal_source="pb_security", claim_type="verified_fact", severity="critical"
    When consolidate_project_mistakes runs
    Then a pending LR-n rule is auto-proposed immediately with status="pending"

  Scenario: AC-M8V2-17 Strict visibility inheritance prevents internal leak
    Given an observation is formed from one "internal" episode and one "client_visible" episode
    When the observation and its auto-proposed LR-n rule are created
    Then both carry visibility="internal"

  Scenario: AC-M8V2-18 Consolidator calls invoke_internal_chat with explicit system_learner identity and skips when busy
    Given a healthy local gateway model is configured
    When mistake_consolidator classifies a candidate via LLM
    Then invoke_internal_chat is called with username="system_learner" (not default "system")
    And when decay.active_q > 0, the background loop skips the pass until idle
```

### Phase 4 — Living Project Pitfalls Page, MCP Tools & UI

```gherkin
Feature: Phase 4 — Living Project Pitfalls Page, MCP Tools & UI

  Scenario: AC-M8V2-19 Block-level delta_ops preserve unrelated blocks without drift
    Given project_living_pages has blocks [blk_1, blk_2] at version=1
    When observation for blk_1 receives a "repeats" update
    Then only blk_1 is updated via update_block, blk_2 remains byte-for-byte identical, and version increments to 2

  Scenario: AC-M8V2-20 partition_retracted removes or unsays claims grounded in ended observations
    Given project_living_pages has blk_1 based_on=["obs_1"] and blk_2 based_on=["obs_2"]
    When "obs_1" transitions to status="ended"
    Then partition_retracted marks blk_1 retracted and keeps blk_2 valid
    And sync_project_pitfalls_page removes blk_1, keeps blk_2, and increments version

  Scenario: AC-M8V2-21 Zero-LLM read endpoints and MCP tools respect portal isolation
    Given project_living_pages has one internal block and one client_visible block
    When a collaborator calls GET /learning/pitfalls-page or MCP projectbrain_get_project_pitfalls
    Then both blocks are returned without invoking any LLM
    When a portal:only client calls GET /learning/pitfalls-page or MCP projectbrain_get_project_pitfalls
    Then only the client_visible block is returned and internal block text/IDs are absent

  Scenario: AC-M8V2-22 MCP projectbrain_report_mistake records signal as mcp_tool
    Given an authenticated non-client MCP caller invokes projectbrain_report_mistake
    When read-only mode is disabled
    Then a mistake_episodes row is created with source_surface="mcp_tool" and signal_source="mcp_agent"

  Scenario: AC-M8V2-23 learning_hub.js exposes Proposed, Observations, and Pitfalls tabs safely
    Given an internal user opens /app/learning
    Then sub-tabs "proposed", "observations", and "pitfalls" render machine-proposed pending rules,
      mistake observations with proof_count/history, and the living pitfalls Markdown page using escaped/sanitized HTML
    And a portal:only user cannot see "proposed", "observations", or "ledger"

  Scenario: AC-M8V2-24 Existing router and M8 regression suites remain intact
    Given _V31_OPTIONAL_ROUTER_SPECS is unchanged
    When existing tests for learning, HSG, and security IAM are executed
    Then no existing contract or assertion is broken by M8 v2 changes
```

---

## 7. Implementation File Map & Verification Matrix (for Stage 2 `workflow-plan`)

| Phase | Files to Create / Modify | Key Verification Target |
| :--- | :--- | :--- |
| **Schema & Core** | Create `src/projectbrain/migrations/017_m8_v2_self_learning.sql`; edit `src/projectbrain/core/db.py` (`_PROJECT_ROOT_TABLES`), `src/projectbrain/core/tenant_manager.py` (`_TENANT_COMMON_STATEMENTS` + `_ensure_m8v2_columns_on_conn`) | Dual SQLite/PG DDL check; fresh & upgraded tenant DB tests |
| **Phase 1** | Edit `src/projectbrain/server/security_guards.py` (`strip_memory_echo_blocks`), `src/projectbrain/memory/hsg.py` (`quarantine_mistake_memories`, `restore_quarantined_memory`, `_memory_passes_learned_rule_quarantine`, echo strip in `add_hsg_memory`), `src/projectbrain/memory/decay.py` (negative `feedback_score` damping), `src/projectbrain/ai/runtime_settings.py` (`record_ai_episode` across RAG/doc/stream paths), `src/projectbrain/graphify_engine/learning_engine.py` (`episode_id` & `score` on `learned_rule_applications`) | `tests/test_m8v2_phase1_episodes_quarantine.py` (`AC-M8V2-01..06`) |
| **Phase 2** | Edit `src/projectbrain/graphify_engine/v31_contracts.py` (`MistakeSignalObserver`), `src/projectbrain/graphify_engine/learning_engine.py` (observer hooks in `submit_feedback`/`review_feedback`), `src/projectbrain/plugins/builtins/brain_consumer_plugins.py` (oracle & RCA observer hooks), `src/projectbrain/server/routes/client_kit.py` (`POST /client-kit/reports/ingest`), `src/projectbrain/server/routes/learning.py` (`POST /learning/ingest-report`), `src/projectbrain/server/api.py` (carve-out `/client-kit/reports/` from unauthenticated bypass ONLY) | `tests/test_m8v2_phase2_detection_ingest.py` (`AC-M8V2-07..11`) |
| **Phase 3** | Create `src/projectbrain/graphify_engine/mistake_consolidator.py`; edit `src/projectbrain/graphify_engine/learning_engine.py` (`VALID_RULE_STATUSES` + `"pending"`, `_allocate_and_insert_rule_row` status param, in-place promotion in `review_feedback`, `get_attribution_report` safe formatting), `src/projectbrain/server/api.py` (`lifespan` starts/cancels `mistake_consolidation_loop`) | `tests/test_m8v2_phase3_consolidator.py` (`AC-M8V2-12..18`) |
| **Phase 4** | Extend `src/projectbrain/graphify_engine/mistake_consolidator.py` (`delta_ops`, `partition_retracted`, `sync_project_pitfalls_page`), `src/projectbrain/server/routes/learning.py` (`GET /pitfalls-page`, `GET /episodes`, `GET /observations`, `POST /consolidate`, `POST /memories/{id}/restore`), `src/projectbrain/server/api.py` (`_CLIENT_ALLOWED_GET_EXACT` adds `"/learning/pitfalls-page"`), `src/projectbrain/ai/mcp.py` (`projectbrain_get_project_pitfalls`, `projectbrain_report_mistake`), `src/projectbrain/server/static/modules/learning_hub.js` (`proposed`, `observations`, `pitfalls` sub-tabs) | `tests/test_m8v2_phase4_pitfalls_mcp_ui.py` (`AC-M8V2-19..24`) |

---

## 8. Out of Scope for M8 v2

- External cloud evaluator services or CUDA-only `hs-decide-1-flash` triage models (forbidden under `PB_ODC_LOCAL_ONLY=true`).
- Replacing LM Studio or installing `hindsight-api` as a separate sidecar database/service.
- Automatic activation of machine-proposed `LR-n` rules without human `learning:approve` review.
- `hindsight fs mount` FUSE filesystem integration (can be considered in a future v3.x slice after MCP `projectbrain_get_project_pitfalls` ships).
- Modifying `_V31_OPTIONAL_ROUTER_SPECS` or gateway `/v1/*` wire schemas.
