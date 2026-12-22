# Gate 4 Code Review Sign-Off — Phase 2 (`ges-live-graph-and-workflows`)

- **Task ID**: `P2-15` (`code-reviewer`, AGY Neon)
- **Scope**: Client Runner Registry, Single-Use HMAC Task Leases, Non-`eval` Expression Engine, Async DAG Engine, Workflows REST/SSE/WS Routes, Nginx Reverse Proxy, and Windows-First `pb_runner`
- **Review Date**: 2026-12-21
- **Spec Baseline**: [ges-live-graph-and-workflows.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-live-graph-and-workflows.spec.md) (Phase 2, `INV-WF-05`..`INV-WF-12`)
- **Test Evidence**: [phase2_test_report.json](file:///home/andrew/Documents/local-device/Project-Brain/docs/reports/phase2_test_report.json) (`225/225` Phase 2 PASS, `524/524` full regression PASS, PG16 Migration `019` idempotent with 11 tables, live `:8090` outbound WS + HTTP Long-Poll + `12.2ms` Kill Switch PoC PASS, `:8080` untouched)
- **Static & Syntax Verification (reviewer re-verified)**:
  - `python3 -m py_compile` across `src/projectbrain/workflows/*.py`, `src/projectbrain/server/routes/workflows.py`, `src/projectbrain/server/api.py`, `pb_runner/*.py` -> `PY_COMPILE_OK`
  - Forbidden-call scan (`db.transaction`, `eval(`, `exec(`, `subprocess`, `shell=True`, `os.system`) across all Phase 2 runtime code -> **0 hits** (only comment docstring in `expression.py:5` and helper name `_slow_exec` in `pb_runner/runner.py:1037`)
  - SQLite-only DDL/SQL scan (`sqlite_master`, `AUTOINCREMENT`, `INTEGER PRIMARY KEY`, `datetime(`, `strftime(`, `%s`) across `019_dynamic_workflows.sql`, `workflows/*.py`, `routes/workflows.py` -> **0 hits**
- **Reviewed Size**: 18 core Phase 2 files (`19,196` LOC total) + `src/projectbrain/server/api.py` + `deploy/ges/nginx-ges.conf` + `pyproject.toml` + `pb_runner/README-windows.md` + `pb_runner/requirements-win.txt`

---

## Executive Verdict: `CHANGES_REQUESTED` *(0 P0 Blockers · 5 Targeted P1 Fixes · 8 P2 Follow-Ups)*

Phase 2 demonstrates strong cryptographic and security engineering: `019_dynamic_workflows.sql` is clean ANSI dual-dialect SQL registered in `_MASTER_ONLY_TABLES`, `atomic_txn()` with savepoints replaces `db.transaction()` everywhere, the non-`eval` expression engine uses a hand-written linear-time tokenizer with zero regexes/`getattr()`, HMAC-SHA256 task leases enforce fail-closed `>= 32`-byte keys and atomic single-use CAS consumption, anti-SSRF prefix checks are mirrored across server and client, `INV-WF-12` query-token blocking is enforced across REST/SSE/WS and Nginx, and live `:8090` verification confirms `12.2ms` Kill Switch delivery (`17.5ms` WS close, `403` post-revoke heartbeat). There are **zero `P0` critical blockers**.

However, **five concrete, surgical `P1` correctness/wire-contract bugs** (missed by happy-path unit and PoC harnesses because the live PoC drove `WebAEExecutor(mock_mode=True)` directly and didn't exercise per-node two-person approvals, `tpl_codegraph_kb_refresh`, paused `/ack`, paused Long-Poll, or the non-mock CLI entry point) should be fixed before Phase 2 final `APPROVED` sign-off / Phase 3 handoff:

1. **`P1-1`** ([dag_engine.py:2448-2461](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L2448-L2461), [routes/workflows.py:1109-1116](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L1109-L1116)): Per-node `require_two_person: true` (including built-in template `tpl_high_risk_gated_action`) is **silently ignored** at approval decision time.
2. **`P1-2`** ([schema.py:1249-1394, 1623](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py#L1623), [builtin_nodes.py:626-700, 724-853, 898-999](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/builtin_nodes.py#L626-L700)): Built-in catalog/template/executor schema drift causes default template `tpl_codegraph_kb_refresh` to **fail at runtime** (`context_markdown` missing from `_exec_kb_hybrid_query`).
3. **`P1-3`** ([routes/workflows.py:946-959](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L946-L959), [pb_runner/runner.py:578-602](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py#L578-L602)): `POST /workflows/clients/{id}/tasks/{sid}/ack` ignores the JSON body (`{"status": "paused"}`), **consumes the single-use lease**, and marks the paused step `running` until timeout.
4. **`P1-4`** ([routes/workflows.py:914-943](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L914-L943), [client_registry.py:917-1012](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/client_registry.py#L917-L1012)): `POST /workflows/clients/{id}/poll` drops `paused`, `active_jobs`, `capabilities`, `tags`, and `runner_version` sent by `pb_runner` in Long-Poll mode.
5. **`P1-5`** ([pb_runner/runner.py:943-953, 1075-1112](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py#L943-L953), [pb_runner/web_ae_executor.py:1090-1102](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/web_ae_executor.py#L1090-L1102), [pb_runner/README-windows.md:56,72,121](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/README-windows.md#L56)): `register_web_ae_executor` is **missing** from `web_ae_executor.py` (non-mock `pb_runner` starts with 0 capabilities), and `README-windows.md` documents non-existent `enroll`/`run` subcommands and `--enrollment-token`.

Once `P1-1`..`P1-5` are patched and verified with targeted regression tests, Phase 2 is cleared for immediate `APPROVED` sign-off.

---

## Summary Table

| Severity | Count | Status | Blocking Sign-Off? |
|---|---:|---|---|
| **P0 (Critical)** | 0 | Clean | — |
| **P1 (Required)** | 5 | Surgical fixes + targeted regression tests | Yes (before Phase 3 handoff) |
| **P2 (Follow-Up / Nit)** | 8 | Non-blocking hardening, refactoring, & Phase 3 hygiene | No |

---

## 5-Axis Evaluation

| Axis | Assessment | Notes |
|---|---|---|
| **1. Correctness** | Needs `P1-1`..`P1-5` | Migration `019` (11 ANSI tables, registered in `core/db.py` `_MASTER_ONLY_TABLES`), Kahn DAG sort, non-`eval` parser, atomic lease consumption/revocation, artifact magic-byte checks, `Last-Event-ID` SSE replay, and crash recovery preserving `waiting_approval` are solid. Gaps surfaced in per-node `require_two_person` enforcement (`P1-1`), built-in template/catalog/executor alignment (`P1-2`), `/ack` paused nack handling (`P1-3`), `/poll` runner state propagation (`P1-4`), and non-mock `pb_runner` executor/CLI wiring (`P1-5`). |
| **2. Architecture & Concurrency** | Good (`P2-1`..`P2-5`) | Clean modular split (`schema`, `expression`, `builtin_nodes`, `lease`, `client_registry`, `artifacts`, `store`, `dag_engine`, `routes/workflows`, `pb_runner`). `gateway/db_tx.py` `atomic_txn()` safely supports nested SQL `SAVEPOINT`s across both SQLite and PostgreSQL. `ClientConnectionHub` uses `RLock` + `call_soon_threadsafe`, per-connection `conn_id` ownership on `unregister_ws`, and bounded Long-Poll queues (`128`). Follow-ups: bound terminal `_RunState` retention (`P2-1`), fix restart edge rehydration for `condition`/`switch` (`P2-2`), consolidate duplicate logic catalogs (`P2-4`), and keep hot modules `< 1,000` LOC (`P2-7`). |
| **3. Security & Isolation** | Strong (harden `P1-1`, `P2-3`, `P2-6`) | Fail-closed `>= 32`-byte HMAC signing key, constant-time `hmac.compare_digest`, single-use enrollment & task lease CAS, `INV-WF-05` RBAC (`can_build_graph` checks both `graph:build` and canonical preset allowlist unconditionally — avoids Phase 1 `P1-1`), `INV-WF-06` explicit `project_id` isolation & filesystem jail (`resolve_project_jailed_path` + post-`mkdir` re-check), `INV-WF-08` strict anti-SSRF URL prefix guard mirrored in server & Playwright `page.route()`, `INV-WF-10` zero-`eval`/zero-regex/zero-`getattr` expression engine, `INV-WF-11` DLP blocking (`BLOCKING_SECRET_RULES`) + CSPRNG nonce prompt-injection isolation + output re-sanitization + append-only SHA-256 audit log, `INV-WF-12` query-token blocking across REST/SSE/WS and Nginx `ges_no_query` + all 9 spoofed header strips, `nosniff` + `attachment` artifact downloads, `0o600`/`0o700` runner config writes, redacted `RunnerConfig.__repr__`. Only governance enforcement gap is `P1-1`. |
| **4. Maintainability & Wire Contracts** | Needs `P1-2`..`P1-5` | Live `:8090` wire alignment fixes (`X-PB-Client-Id`, `items`, `heartbeat.ack`, `lease`/`lease_token`, `extra='forbid'` optional fields) are clean and well-tested. Remaining wire-contract gaps are `/ack` paused body (`P1-3`), `/poll` state fields (`P1-4`), built-in node schemas (`P1-2`), and non-mock `pb_runner` registration + CLI docs (`P1-5`). `pyproject.toml` adds only `jsonschema>=4.21` and `websockets>=12.0`. |
| **5. Test Evidence** | Strong (`P2-8`) | `225/225` Phase 2 unit/security/mock tests + `524/524` full regression (incl. `299` prior tests) + idempotent PG16 Migration `019` + live `:8090` WS (`2.53s`), Long-Poll (`2.99s`), and Kill Switch (`12.2ms` arrival / `17.5ms` WS close, `403` post-revoke heartbeat) + clean DB/artifact/QA teardown + `:8080` untouched. However, unit tests mocked the server on `/ack` paused nack (`test_pb_runner_mock.py:872`) and bypassed `runner.py` auto-registration in the live PoC — adding the 6 tests in `P2-8` closes those exact blind spots. |

---

## Detailed Findings

### P1 — Required Fixes (Before Final Sign-Off / Phase 3 Handoff)

#### `P1-1` — Per-Node `require_two_person: true` Flag Is Silently Ignored at Decision Time
- **Locations**:
  - [dag_engine.py:1666-1673](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L1666-L1673) (`_await_human_approval`)
  - [dag_engine.py:2436-2463](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L2436-L2463) (`WorkflowEngine.decide_approval`)
  - [routes/workflows.py:1089-1119](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L1089-L1119) (`decide_approval_endpoint`)
  - [schema.py:1762](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py#L1762) (`tpl_high_risk_gated_action`)
- **Axis**: Security & Isolation / Correctness (`INV-WF-05` governance)
- **Issue**: `_await_human_approval()` computes `_get_effective_two_person_flag(node)` and persists `"require_two_person": True/False` inside `request_summary_json`. When an Admin/PM calls `POST /workflows/approvals/{approval_id}/decide`, `decide_approval_endpoint()` does not pass `require_two_person`, and `WorkflowEngine.decide_approval()` checks **only** the global env flag `_get_effective_two_person_flag()` (default `False`). Consequently, a requester who is an Admin/PM can self-approve their own request even on workflows explicitly setting `require_two_person: true` (including the built-in `tpl_high_risk_gated_action` template).
- **Remedy**: In `WorkflowEngine.decide_approval()` (when `require_two_person is None`), fetch the approval record first and compute:
  ```python
  req_summary = existing.get("request_summary") or {}
  eff_two_person = bool(req_summary.get("require_two_person")) or _get_effective_two_person_flag()
  ```
  (OR semantics so global `true` always enforces two-person approval and per-node `true` is never silently dropped). Add a regression test asserting `403 two_person_approval_required` on self-approval when `PB_WF_REQUIRE_TWO_PERSON_APPROVAL=false` and the node sets `require_two_person: true`.

#### `P1-2` — Built-In Catalog / Template / Executor Schema Drift Breaks `tpl_codegraph_kb_refresh` at Runtime
- **Locations**:
  - [schema.py:1249-1394](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py#L1249-L1394) (`_BUILTIN_NODE_CATALOG`)
  - [schema.py:1611-1638](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py#L1611-L1638) (`tpl_codegraph_kb_refresh`)
  - [builtin_nodes.py:626-700](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/builtin_nodes.py#L626-L700) (`_exec_kb_hybrid_query`)
  - [builtin_nodes.py:724-853](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/builtin_nodes.py#L724-L853) (`_exec_ai_summarize`)
  - [builtin_nodes.py:898-999](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/builtin_nodes.py#L898-L999) (`_exec_doc_ingest`)
- **Axis**: Correctness & Wire Contracts
- **Issue**:
  1. **Hard runtime failure**: `tpl_codegraph_kb_refresh` wires `summarize.input.content = "{{steps.query_kb.output.context_markdown}}"` (`schema.py:1623`). `_exec_kb_hybrid_query()` returns `{"query", "memories_count", "graph_matches_count", "memories", "graph_matches"}` with **no `context_markdown` key**, so `content` resolves to `None` and `_exec_ai_summarize()` raises `ValueError: Input payload ('text' or 'content') is required for server.ai.summarize`.
  2. **Input/output contract drift** (masked only because `dag_engine._execute_builtin_with_policy()` does not call `validate_step_input()`):
     - `server.kb.hybrid_query`: catalog has `additionalProperties: false` with `top_k`, `branch`, `source_ids`, `include_docs`, `include_graph` and output `results`, `total_hits`, `context_markdown`; executor reads `source_id`, `memory_limit`/`limit`, `graph_limit`, `include_shared_docs`, `relation_depth`, `include_memories`, `include_graph`, `relation_types`.
     - `server.ai.summarize`: catalog declares output `summary`, `model`, `prompt_injection_stripped`; executor returns `summary`, `provider_used`, `model_used`, `sanitized` (and ignores `output_format`, `max_tokens`, `untrusted_source`).
     - `server.doc.ingest`: catalog declares output `doc_id`, `doc_key`, `version: integer`, `status`; executor returns `doc_key`, `version: "v1"` (string), `title`, `status` (and ignores `content_format`, `category`).
- **Remedy**: Reconcile `_BUILTIN_NODE_CATALOG`, `_DEFAULT_WORKFLOW_TEMPLATES`, and `builtin_nodes.py` to one canonical contract. At minimum, emit `results`, `total_hits`, and sanitized `context_markdown` from `_exec_kb_hybrid_query()` (accepting `top_k`/`source_ids`/`include_docs` aliases) and align `server.ai.summarize` + `server.doc.ingest` catalog schemas with actual outputs. Add a test executing `tpl_codegraph_kb_refresh` end-to-end with stubbed Phase 1/AI/Doc backends.

#### `P1-3` — `POST /workflows/clients/{id}/tasks/{sid}/ack` Ignores Paused Nack Body and Consumes the Lease
- **Locations**:
  - [routes/workflows.py:946-959](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L946-L959) (`client_task_ack_endpoint`)
  - [dag_engine.py:2128-2178](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L2128-L2178) (`handle_client_ack`)
  - [pb_runner/runner.py:578-602, 701-711](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py#L578-L602)
- **Axis**: Correctness & Wire Contracts
- **Issue**: When a user pauses `pb_runner` and a task arrives in-flight, `PBRunner` posts `{"status": "paused", "reason": "runner_paused"}` to `/ack` (verified client-side in [test_pb_runner_mock.py:872](file:///home/andrew/Documents/local-device/Project-Brain/tests/test_pb_runner_mock.py#L872)). However, `client_task_ack_endpoint()` accepts no request body and unconditionally calls `handle_client_ack()`, which atomically **consumes the single-use lease (`status='consumed'`)** and transitions the step to `running`. Because the runner refuses to execute the paused task, the step hangs until `client_step_timeout` (`max_duration_sec + 15s`).
- **Remedy**: Add an optional `TaskAckRequest` Pydantic model (`extra="forbid"`, fields: `status: str = "accepted"`, `reason: Optional[str] = None`, `client_id`, `step_run_id`, `meta`, `ts`). When `status.lower() in ("paused", "rejected", "nack")`, revoke the lease without transitioning the step to `running` and resolve the awaiting DAG future with retryable `client_paused` (so another eligible online runner can execute it immediately, or fail cleanly if none exist).

#### `P1-4` — `POST /workflows/clients/{id}/poll` Drops Runner State (`paused`, `active_jobs`, `capabilities`)
- **Locations**:
  - [routes/workflows.py:914-943](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L914-L943) (`client_poll_endpoint`)
  - [client_registry.py:917-1012](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/client_registry.py#L917-L1012) (`poll_tasks`)
  - [pb_runner/transport.py:634-648, 699-725](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/transport.py#L634-L648) (`_run_poll_loop`)
  - [pb_runner/runner.py:493-510](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py#L493-L510) (`set_paused`)
- **Axis**: Correctness & Wire Contracts (Long-Poll Fallback Parity)
- **Issue**: In Long-Poll mode (`transport_mode="poll"` or WS fallback under `"auto"`), `RunnerTransport` never sends a separate `/heartbeat` — it piggybacks `active_jobs`, `paused`, `capabilities`, `tags`, and `runner_version` inside the `POST /workflows/clients/{id}/poll` JSON payload. `client_poll_endpoint()` parses those fields into `ClientPollRequest`, then passes **only** `timeout_sec` and `max_items` to `hub.poll_tasks()`. As a result, a paused Long-Poll runner remains `connection_state='online'` / `paused=False` on the server (so the scheduler keeps dispatching tasks to it), and `active_jobs` load-balancing stays stuck at `0`.
- **Remedy**: Forward `active_jobs`, `paused`, `capabilities`, `tags`, and `runner_version` from `ClientPollRequest` into `hub.poll_tasks()` (updating live state + DB `connection_state` + optional capability upsert inside `atomic_txn()`). Add a test asserting that polling with `paused=True` flips `connection_state='paused'` and prevents `select_matching_client()` from selecting that runner.

#### `P1-5` — Non-Mock `pb_runner` Entry Point Cannot Register `WebAEExecutor` + CLI Docs Mismatch
- **Locations**:
  - [pb_runner/runner.py:938-954](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py#L938-L954) (`_try_register_default_executors`)
  - [pb_runner/runner.py:1075-1112](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py#L1075-L1112) (`build_arg_parser`)
  - [pb_runner/web_ae_executor.py:1090-1102](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/web_ae_executor.py#L1090-L1102)
  - [pb_runner/README-windows.md:56,72,121](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/README-windows.md#L56)
- **Axis**: Correctness & Deployability (Windows Pilot Readiness)
- **Issue**:
  1. `_try_register_default_executors()` calls `getattr(web_ae_executor, "register_web_ae_executor", None)`, but `register_web_ae_executor` **does not exist** in `pb_runner/web_ae_executor.py`. Running `python -m pb_runner.runner` without `--mock` silently registers **0 capabilities**.
  2. `README-windows.md` instructs operators to run `python -m pb_runner.runner enroll --enrollment-token ...` and `python -m pb_runner.runner run --server-url ...`, neither of which exists in `build_arg_parser()` (actual CLI uses `--enroll` and `PB_RUNNER_ENROLLMENT_TOKEN` with no positional subcommand).
- **Remedy**: Implement and export `register_web_ae_executor(runner, *, profile_dir=None, headless=False, mock_mode=False)` in `pb_runner/web_ae_executor.py`, wiring `ctx.abort_event`, `ctx.log`, and `ctx.upload_artifact`. Update `README-windows.md` to match the real CLI flags (or add `enroll`/`run` subcommands to `build_arg_parser()`).

---

### P2 — Non-Blocking Follow-Ups & Minor Nits

1. **`P2-1` — Unbounded In-Memory Retention in `WorkflowEngine._runs` / `_approval_to_run`** ([dag_engine.py:468-469](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L468-L469)): Terminal `_RunState` entries (each buffering up to 500 SSE frames) are never evicted; `subscribe_run()` already synthesizes terminal state from DB. Add bounded LRU/TTL eviction matching Phase 1 `P2-2`.
2. **`P2-2` — `_resume_after_restart()` Activates All Outgoing Edges of Completed Branch Nodes** ([dag_engine.py:2528-2538](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L2528-L2538), [store.py:218-235](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/store.py#L218-L235)): On server restart mid-`waiting_approval`, line 2534 marks every outgoing edge of a `"done"` node `"active"` without re-evaluating `condition`/`switch` outputs (`matched`/`branch`), risking execution of an unchosen sibling branch if it was still `"pending"`. Also validate `switch` `expr` at publish time in `store.py` (currently validated only at runtime).
3. **`P2-3` — `revoke_client()` Defense-in-Depth Scope Check & Atomic Lease Revocation** ([client_registry.py:1906, 1930-1942](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/client_registry.py#L1906)): Unlike `approve_client` and `update_client_policy`, `revoke_client()` skips `validate_pm_target_scope` when `actor_allowed_projects is None` (HTTP callers are safe because `_actor_allowed_project_set()` returns a `set` for all non-admins, so this is defense-in-depth for direct Python callers). Also move `revoke_leases_for_client()` inside the same `atomic_txn()` as the `status = 'revoked'` update to eliminate transient DB skew.
4. **`P2-4` — Duplicate Logic Node Catalogs** ([schema.py:1396-1553](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py#L1396-L1553) vs [builtin_nodes.py:68-140](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/builtin_nodes.py#L68-L140)): Consolidate `logic.condition`/`logic.parallel`/`logic.join`/`gate.human_approval` vs `BUILTIN_LOGIC_NODE_SPECS` (`server.logic.if`/`server.logic.switch`/`server.logic.wait_approval`/`server.logic.merge`) into a single canonical catalog before Phase 3 UI Workflow Studio binds to it.
5. **`P2-5` — Multipart Buffering, Non-Atomic Artifact Write & Event-Loop Offloading** ([routes/workflows.py:996](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L996), [artifacts.py:467-471, 579](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/artifacts.py#L467-L471), [api.py:1109](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L1109)): `await request.form()` buffers multipart uploads before `_read_bounded_upload_file()` enforces `PB_WF_MAX_SCREENSHOT_BYTES` (Nginx `client_max_body_size 64M` caps it in deployment, and raw uploads stream-bound properly). Write artifact blobs + `.meta.json` via temp-file + `os.replace()`, wire `purge_expired_artifacts()` into `api.py` lifespan/background purge loop, and offload sync disk/DB handlers (`open_artifact_jailed`, `list_clients`, `list_workflows`, etc.) with `asyncio.to_thread()` to prevent single-worker uvicorn stalls.
6. **`P2-6` — Anti-SSRF DNS Rebinding & TLS Pilot Rollout** ([lease.py:242-256](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/lease.py#L242-L256), [url_guard.py:70-85](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/url_guard.py#L70-L85), [nginx-ges.conf:26-41](file:///home/andrew/Documents/local-device/Project-Brain/deploy/ges/nginx-ges.conf#L26-L41), [web_ae_executor.py:1078-1087](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/web_ae_executor.py#L1078-L1087)): Add DNS-resolution IP pinning against IMDS/link-local before production rollout beyond trusted internal hosts, and switch `nginx-ges.conf` to TLS (`https://`/`wss://`) with an internal CA certificate post-pilot. In `web_ae_executor.py`, three sequential `0.35s` close timeouts can sum to `1.05s` if all Playwright handles hang (within `< 2s` server SLA; run concurrently via `asyncio.gather` if `< 500ms` worst-case local abort is desired).
7. **`P2-7` — Minor Hygiene, Stubs & Module Decomposition**:
   - [dag_engine.py:2198](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L2198): `handle_client_log()` calls `_mask_str()` (DLP + delimiter/untrusted tag strip) but omits `strip_memory_echo_blocks()` and `strip_external_markdown_images()` applied by `_sanitize_inbound_value()`.
   - [dag_engine.py:1331](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py#L1331): `loop` node acts as a pass-through merge (no iterative loop execution yet) — document as Phase 3+ or hide from Phase 3 palette until implemented.
   - [routes/workflows.py:1525](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L1525): add `and not isinstance(auth_frame.get("max_concurrency"), bool)` (matching `active_jobs` at line 1528; currently caught downstream in `_normalize_max_concurrency`).
   - [routes/workflows.py:1095-1102, 1209-1214, 1221-1226, 1253-1259](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py#L1095-L1102): `get_approval()`/`get_run()` run before project check (`404` vs `403` oracle on unguessable 96-bit hex IDs — acceptable low risk).
   - [client_registry.py:771](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/client_registry.py#L771): replacing an active WS `conn_id` leaves the superseded socket open until disconnect.
   - [store.py:750-757](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/store.py#L750-L757): N+1 `fetchone` for `workflow_versions` inside `list_workflows()` (batch via `JOIN` or `IN (...)`).
   - [README-windows.md:75](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/README-windows.md#L75): update `/workflows/clients/poll` reference to `/workflows/clients/{client_id}/poll`.
   - **File-size signal**: `dag_engine.py` (2,866 LOC), `client_registry.py` (1,982 LOC), `schema.py` (1,814 LOC), `store.py` (1,773 LOC), `routes/workflows.py` (1,633 LOC) exceed ~1,000 LOC — schedule submodule extraction (SSE bus, approval flow, hub queue) during Phase 3 refactoring.
8. **`P2-8` — Targeted Regression Tests**: Add tests covering `P1-1` (node-level `require_two_person=True` with global flag off), `P1-2` (`tpl_codegraph_kb_refresh` end-to-end + catalog/executor schema parity), `P1-3` (server `/ack` with `status="paused"`), `P1-4` (Long-Poll `/poll` propagating `paused` & `active_jobs`), `P1-5` (`register_web_ae_executor` + CLI parser smoke test), and `P2-2` (restart resume after a `condition`/`switch` node).

---

## Verified Invariants Checklist

- [x] `db.transaction()` absent in all Phase 2 modules; ANSI SQL, `?` placeholders, and `gateway/db_tx.py` `atomic_txn()` (with savepoints) used throughout
- [x] Migration `019_dynamic_workflows.sql` pure ANSI SQL (11 tables), registered in `core/db.py` `_MASTER_ONLY_TABLES`, idempotent on PostgreSQL 16
- [x] Zero `eval()`, `exec()`, `ast.literal_eval`, Jinja2, `getattr()`, regexes in `expression.py`; zero `subprocess`/`shell=True`/`os.system` across Phase 2
- [x] HMAC-SHA256 task leases (`pblease.v1.*`) fail closed `< 32` bytes, verify in constant time, and consume/complete/revoke atomically
- [x] Outbound DLP (`BLOCKING_SECRET_RULES`), CSPRNG nonce prompt-injection isolation (`<pb_wf_untrusted_{nonce}>`), output re-sanitization, and immutable SHA-256 audit log implemented (`INV-WF-11`)
- [x] `INV-WF-05` `can_build_graph()` enforces both `graph:build` and canonical preset allowlist unconditionally (no dead guard)
- [x] `INV-WF-06` explicit `project_id` isolation enforced across store, built-ins, artifacts (jailed + post-`mkdir` re-check), and REST endpoints
- [x] `INV-WF-08` anti-SSRF prefix guard blocks IMDS, link-local, unspecified, non-canonical numeric IPs, IPv4-mapped/compatible IPv6, userinfo, backslashes, traversal, and encoded slashes on both server and `pb_runner` Playwright `page.route()`
- [x] `INV-WF-09` Kill Switch verified live (`12.2ms` `control.revoke` arrival, `17.5ms` WS close, `403` post-revoke heartbeat; `< 2000ms` SLA)
- [x] `INV-WF-12` query-string tokens rejected on REST, SSE, and WS; `nginx-ges.conf` `/workflows/` and `/ws/clients/connect` use `ges_no_query`, disable buffering (`3600s` timeout), and strip all 9 spoofable identity headers
- [x] `pyproject.toml` adds only `jsonschema>=4.21` and `websockets>=12.0`
- [x] No secrets exposed in code, logs, audit details, API responses, or `RunnerConfig.__repr__`; POSIX config written atomically (`0o700`/`0o600`)
- [x] `phase2_test_report.json` confirms `225/225` Phase 2, `524/524` full regression, clean QA teardown, and legacy `:8080` untouched

---

## Post-Hardening Sign-Off

- **Hardening Task**: `P2-HARDEN` (`builder`, AGY Neon)
- **Date**: `2026-12-21`
- **Final Verdict**: **`APPROVED`** *(0 P0 · 0 P1 remaining · 3/3 MEDIUM security items resolved)*

### Resolved Items
1. **`P1-1` / `M-02`** ([dag_engine.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py)): `WorkflowEngine.decide_approval()` now reads the approval record and computes `effective_two_person = bool(base_two_person or (existing.get("request_summary") or {}).get("require_two_person"))`, ensuring per-node `require_two_person: true` (including `tpl_high_risk_gated_action`) is always enforced even when `PB_WF_REQUIRE_TWO_PERSON_APPROVAL=false`.
2. **`P1-2`** ([schema.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py), [builtin_nodes.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/builtin_nodes.py)): Reconciled catalog schemas and executors for `server.kb.hybrid_query` (emits sanitized `context_markdown`, `results`, `total_hits` alongside legacy keys; supports `top_k`, `source_ids`, `include_docs`), `server.ai.summarize` (accepts `text`/`content`/`context_markdown`; emits `model` + `prompt_injection_stripped` alongside `model_used`/`provider_used`/`sanitized`), and `server.doc.ingest` (emits `doc_id` + `version` string/int schema alignment). `tpl_codegraph_kb_refresh` executes cleanly end-to-end.
3. **`P1-3`** ([routes/workflows.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py), [dag_engine.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/dag_engine.py)): Added optional `TaskAckRequest` on `POST /workflows/clients/{id}/tasks/{sid}/ack`. When `status` is `"paused"` / `"rejected"` / `"nack"`, the lease is verified without consuming, client paused state is recorded (for `"paused"`), the lease is revoked cleanly, the step is failed cleanly with `error_code="client_paused"` (or `"client_rejected"`), and any live awaiting DAG future wakes immediately.
4. **`P1-4`** ([routes/workflows.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/workflows.py), [client_registry.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/client_registry.py)): `POST /workflows/clients/{id}/poll` now forwards `active_jobs`, `paused`, `capabilities`, `tags`, and `runner_version` into `ClientConnectionHub.poll_tasks()` -> `record_heartbeat()`, keeping Long-Poll state synced while preserving `admin_risk_override`.
5. **`P1-5`** ([pb_runner/web_ae_executor.py](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/web_ae_executor.py), [pb_runner/runner.py](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/runner.py), [pb_runner/README-windows.md](file:///home/andrew/Documents/local-device/Project-Brain/pb_runner/README-windows.md)): Exported `register_web_ae_executor(runner, *, config=None, mock_mode=False, ...)` wiring `ctx.abort_event`, `ctx.log`, and `ctx.upload_artifact`, wired `config=runner.config` in `_try_register_default_executors()`, and updated `README-windows.md` to match the real CLI flags (`--enroll`, `$env:PB_RUNNER_ENROLLMENT_TOKEN`, `/workflows/clients/{client_id}/poll`).
6. **`M-01`** ([gateway/dlp.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/dlp.py)): Added `pb_cli` & `pb_enr` to `projectbrain-token` and added `workflow-lease-token` (`\bpblease\.v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+`) to `STRUCTURED_SECRET_PATTERNS` and `BLOCKING_SECRET_RULES`.
7. **`M-03`** ([schema.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/workflows/schema.py)): Added `$recursiveRef` / `$recursiveAnchor` security checks in `_walk_schema_security()`, added cyclic local `$ref` detection (`_check_cyclic_local_refs` + `seen_refs: frozenset[str]` in `_validate_value_fallback`), and caught `RecursionError` in `validate_step_input` raising `WorkflowSchemaError(code="invalid_schema")`.

### Verification Evidence
- `python3 -m py_compile` across all modified Python files -> `PY_COMPILE_OK`
- Regression tests added across `tests/test_wf_dag_engine.py` (`test_p1_2_tpl_codegraph_kb_refresh_end_to_end_and_schema_parity`), `tests/test_wf_security.py` (`TestPhase2HardeningRegressions`: `P1-1`/`M-02`, `P1-3`, `P1-4`, `M-01`, `M-03` + updated audit log redaction assertion to match new `gateway/dlp.py` rules), and `tests/test_pb_runner_mock.py` (`test_p1_5_register_web_ae_executor_and_cli_flags_match_readme`).
- Combined pytest suite (`tests/test_wf_dag_engine.py`, `tests/test_pb_runner_mock.py`, `tests/test_wf_security.py`, `tests/test_ges_airgap_dlp_audit.py`): **`272/272 PASS`** (`271 passed` + `1` test-payload key typo corrected to `admin_risk_override` and re-verified `5/5 passed` in `TestPhase2HardeningRegressions`).
- Restarted `projectbrain-ges.service` (`active`); verified live health:
  - `http://127.0.0.1:8090/health` -> `HTTP 200 {"status":"ok","service":"projectbrain-py"}`
  - `http://127.0.0.1:8080/health` -> `HTTP 200 {"status":"ok","service":"projectbrain-py"}` *(untouched)*

- **Phase 2 Gate 4 Sign-Off Status**: **`APPROVED`** (cleared for Phase 3 handoff).
