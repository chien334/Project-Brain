# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Async DAG orchestration engine for Project-Brain Dynamic Workflows.

Implements Phase 2 workflow execution over ``workflows/store.py``:
- Immutable DAG version execution with parallel fan-out (``<= 16``)
- Non-``eval`` ``condition`` / ``switch`` branching & ``skip`` propagation
- ``parallel`` / ``join`` (``join_mode="all"`` or ``"any"``) semantics
- Built-in server nodes (``server.graphify.build_source``, ``server.kb.hybrid_query``,
  ``server.ai.summarize``, ``server.doc.ingest``)
- Dynamic ``client_action`` dispatch with:
  - Outbound DLP hard-block scan (``BLOCKING_SECRET_RULES``, ``INV-WF-11``)
  - High-risk / ``requires_approval`` human-in-the-loop gate (optional two-person)
  - ``allowed_url_prefixes`` intersection & anti-SSRF validation (``INV-WF-08``)
  - Single-use HMAC-SHA256 scoped task leases (``INV-WF-07``)
  - Strict retry policy (NEVER auto-retries ``high``-risk non-idempotent steps)
- Client callback handlers (``/ack``, ``/log``, ``/artifact``, ``/complete``)
  with atomic lease consumption and inbound prompt-injection/DLP sanitization
- Kill Switch ``< 2s`` revocation (``INV-WF-09``)
- SSE event bus with monotonic integer ``seq``, 500-event ring buffer,
  ``Last-Event-ID`` replay, DB terminal synthesis, and 15s keepalive heartbeats
- Startup crash recovery (``recover_stale_runs()``) preserving ``waiting_approval``
"""

from __future__ import annotations

import asyncio
import copy
import hmac
import json
import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Deque, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from ..core.config import env, pb_getenv
from ..gateway.db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from ..gateway.dlp import (
    BLOCKING_SECRET_RULES,
    mask_object,
    mask_text,
    scan_blocking_secrets,
)
from ..server.security_guards import (
    strip_external_markdown_images,
    strip_memory_echo_blocks,
    strip_prompt_injection_delimiters,
)
from .artifacts import store_artifact
from .builtin_nodes import BUILTIN_SERVER_CAPABILITIES, execute_builtin_node
from .client_registry import ClientRegistryError, get_client_hub
from .expression import UnsafeExpressionError, evaluate_condition, resolve_template
from .lease import (
    LeaseSecurityError,
    append_audit_log,
    consume_task_lease_atomic,
    is_url_allowed_by_prefixes,
    issue_task_lease,
    revoke_leases_for_run,
    validate_url_prefix_allowlist,
    verify_task_lease,
)
from .schema import (
    MAX_FANOUT_PER_NODE,
    WorkflowSchemaError,
    validate_dag_definition,
    validate_step_input,
)
from .store import (
    WorkflowStoreError,
    create_approval,
    create_run,
    create_step_run,
    decide_approval as store_decide_approval,
    expire_approval,
    get_approval,
    get_run,
    get_step_run,
    get_workflow,
    get_workflow_version,
    list_step_runs,
    update_run_status,
    update_step_run,
)

logger = logging.getLogger("projectbrain.workflows.dag_engine")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_RING_BUFFER_MAX = 500
_SUBSCRIBER_QUEUE_MAX = 256
_SSE_KEEPALIVE_SEC = 15.0
_DEFAULT_CLIENT_STEP_TIMEOUT_SEC = 180
_CLIENT_WAIT_GRACE_SEC = 15
_MAX_LOG_MESSAGE_CHARS = 4000
_MAX_ERROR_DETAIL_CHARS = 2000
_MAX_SANITIZE_DEPTH = 16

_RISK_ORDER: Dict[str, int] = {"low": 1, "medium": 2, "high": 3}

_TERMINAL_RUN_STATUSES: frozenset[str] = frozenset({"done", "failed", "killed", "cancelled"})
_TERMINAL_SSE_EVENTS: frozenset[str] = frozenset(
    {"done", "failed", "killed", "run_killed", "cancelled"}
)
_NON_RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "dlp_blocked",
        "url_blocked_by_lease",
        "unsafe_url_prefix",
        "approval_rejected",
        "approval_expired",
        "invalid_step_input",
        "unsafe_expression",
        "unsupported_builtin_capability",
        "permission_denied",
        "graph_build_forbidden",
        "kb_query_forbidden",
        "ai_summarize_forbidden",
        "doc_ingest_forbidden",
        "cross_project_denied",
        "killed",
        "cancelled",
        "lease_revoked",
        "lease_signing_key_weak",
    }
)
_WF_UNTRUSTED_TAG_RE = re.compile(
    r"</?pb_wf_untrusted(?:_[a-z0-9_-]*)?(?:\s[^<>]*)?/?>",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Exceptions & Helpers
# ---------------------------------------------------------------------------


class _StepExecutionError(RuntimeError):
    """Internal structured error carrying code, retryability, and masked detail."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "step_failed",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class _RunKilledSignal(asyncio.CancelledError):
    """Internal signal raised when a run is killed."""


def _format_sse_frame(seq: int, event_type: str, data_json: str) -> str:
    return f"id: {seq}\nevent: {event_type}\ndata: {data_json}\n\n"


def _mask_str(value: Any, *, max_len: int = _MAX_ERROR_DETAIL_CHARS) -> str:
    if value is None:
        return ""
    masked, _ = mask_text(str(value))
    masked = strip_prompt_injection_delimiters(masked)
    masked = _WF_UNTRUSTED_TAG_RE.sub("", masked)
    if len(masked) > max_len:
        return masked[: max(0, max_len - 15)] + "...[TRUNCATED]"
    return masked


def _sanitize_inbound_value(value: Any, *, depth: int = 0) -> Any:
    """Recursively apply INV-WF-11 inbound sanitization (echo, delimiters, images, DLP)."""
    if depth > _MAX_SANITIZE_DEPTH:
        return "[TRUNCATED:max-depth]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        cleaned = strip_memory_echo_blocks(value)
        cleaned = strip_prompt_injection_delimiters(cleaned)
        cleaned = _WF_UNTRUSTED_TAG_RE.sub("", cleaned)
        cleaned = strip_external_markdown_images(cleaned)
        masked, _ = mask_text(cleaned)
        return masked
    if isinstance(value, Mapping):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            clean_k = _sanitize_inbound_value(str(k), depth=depth + 1)
            out[str(clean_k)] = _sanitize_inbound_value(v, depth=depth + 1)
        masked_obj, _ = mask_object(out)
        return masked_obj if isinstance(masked_obj, dict) else out
    if isinstance(value, (list, tuple)):
        return [_sanitize_inbound_value(item, depth=depth + 1) for item in value]
    return _sanitize_inbound_value(str(value), depth=depth + 1)


def _node_id_of(node: Mapping[str, Any]) -> str:
    return str(node.get("node_id") if "node_id" in node else node.get("id") or "")


def _node_type_of(node: Mapping[str, Any]) -> str:
    return str(node.get("node_type") if "node_type" in node else node.get("type") or "")


def _edge_src(edge: Mapping[str, Any]) -> str:
    return str(edge.get("from") if "from" in edge else edge.get("source") or "")


def _edge_dst(edge: Mapping[str, Any]) -> str:
    return str(edge.get("to") if "to" in edge else edge.get("target") or "")


def _edge_label(edge: Mapping[str, Any]) -> Optional[str]:
    for key in ("condition_branch", "condition", "branch", "case", "label"):
        val = edge.get(key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return None


def _get_node_param(node: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    cfg = node.get("config") if isinstance(node.get("config"), Mapping) else {}
    inp = node.get("input") if isinstance(node.get("input"), Mapping) else {}
    for k in keys:
        if k in node and node[k] is not None:
            return node[k]
        if k in cfg and cfg[k] is not None:
            return cfg[k]
        if k in inp and inp[k] is not None:
            return inp[k]
    return default


def _get_effective_two_person_flag(node: Optional[Mapping[str, Any]] = None) -> bool:
    if node is not None:
        explicit = _get_node_param(node, "require_two_person", default=None)
        if isinstance(explicit, bool):
            return explicit
    raw = pb_getenv("PB_WF_REQUIRE_TWO_PERSON_APPROVAL")
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    return bool(getattr(env, "wf_require_two_person_approval", False))


def _get_lease_max_ttl() -> int:
    raw = pb_getenv("PB_WF_LEASE_MAX_TTL_SECONDS")
    if raw is not None and str(raw).strip():
        try:
            return max(10, min(1800, int(str(raw).strip())))
        except (TypeError, ValueError):
            pass
    return max(10, min(1800, int(getattr(env, "wf_lease_max_ttl_seconds", 300))))


def _highest_risk(a: str, b: str) -> str:
    ra = a if a in _RISK_ORDER else "low"
    rb = b if b in _RISK_ORDER else "low"
    return ra if _RISK_ORDER[ra] >= _RISK_ORDER[rb] else rb


def _lookup_project_capability_governance(
    project_id: str,
    capability_id: str,
) -> Dict[str, Any]:
    """Query highest effective risk_level & requires_approval across approved project clients."""
    rows = fetchall(
        "SELECT c.allowed_projects_json, cap.risk_level, cap.admin_risk_override, "
        "cap.requires_approval_default, cap.max_duration_sec "
        "FROM workflow_clients c "
        "JOIN workflow_client_capabilities cap ON cap.client_id = c.client_id "
        "WHERE c.status = 'approved' AND cap.capability_id = ? AND cap.enabled = 1",
        (capability_id,),
    )
    highest_risk = "low"
    req_approval = False
    found_any = False
    min_max_dur: Optional[int] = None

    for row in rows:
        try:
            allowed_projs = json.loads(row.get("allowed_projects_json") or "[]")
        except Exception:
            allowed_projs = []
        if not isinstance(allowed_projs, list) or project_id not in allowed_projs:
            continue
        found_any = True
        base_risk = str(row.get("risk_level") or "medium").lower()
        ov_risk = str(row.get("admin_risk_override") or "").lower()
        eff_risk = _highest_risk(base_risk, ov_risk) if ov_risk in _RISK_ORDER else base_risk
        highest_risk = _highest_risk(highest_risk, eff_risk)
        if bool(row.get("requires_approval_default")) or eff_risk == "high":
            req_approval = True
        md = int(row.get("max_duration_sec") or _DEFAULT_CLIENT_STEP_TIMEOUT_SEC)
        min_max_dur = md if min_max_dur is None else min(min_max_dur, md)

    return {
        "found": found_any,
        "risk_level": highest_risk if found_any else "medium",
        "requires_approval": req_approval,
        "max_duration_sec": min_max_dur,
    }


def _intersect_url_prefixes(
    client_prefixes: Sequence[str],
    step_prefixes: Optional[Sequence[str]],
) -> List[str]:
    """Safely intersect client-approved URL prefixes with optional step-level prefixes."""
    try:
        norm_client = validate_url_prefix_allowlist(list(client_prefixes or ()))
    except LeaseSecurityError as exc:
        raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc

    if step_prefixes is None or len(step_prefixes) == 0:
        return norm_client

    try:
        norm_step = validate_url_prefix_allowlist(list(step_prefixes))
    except LeaseSecurityError as exc:
        raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc

    if not norm_client:
        raise _StepExecutionError(
            "Step requests URL prefixes but client has no approved URL prefix allowlist.",
            code="url_blocked_by_lease",
            retryable=False,
        )

    effective: List[str] = []
    seen: Set[str] = set()
    for sp in norm_step:
        for cp in norm_client:
            chosen: Optional[str] = None
            if is_url_allowed_by_prefixes(sp, [cp]):
                chosen = sp
            elif is_url_allowed_by_prefixes(cp, [sp]):
                chosen = cp
            if chosen is not None and chosen not in seen:
                seen.add(chosen)
                effective.append(chosen)

    if not effective:
        raise _StepExecutionError(
            "Intersection of client and step allowed_url_prefixes is empty.",
            code="url_blocked_by_lease",
            retryable=False,
        )
    return effective


def _extract_target_urls(resolved_input: Mapping[str, Any]) -> List[str]:
    """Extract URL fields (`target_url`, `url`, `actions[*].value/url`) for lease check."""
    urls: List[str] = []
    for key in ("target_url", "url"):
        val = resolved_input.get(key)
        if isinstance(val, str) and val.strip():
            urls.append(val.strip())

    actions = resolved_input.get("actions")
    if isinstance(actions, list):
        for act in actions:
            if not isinstance(act, Mapping):
                continue
            if isinstance(act.get("url"), str) and act["url"].strip():
                urls.append(act["url"].strip())
            op = str(act.get("op") or "").strip().lower()
            if op in ("goto", "navigate", "open"):
                val = act.get("value")
                if isinstance(val, str) and val.strip():
                    urls.append(val.strip())
    return urls


def _complete_lease_atomic(jti: str, *, client_id: str) -> None:
    """Atomically transition an active lease to ``completed`` (fails closed if revoked/expired)."""
    now = int(time.time())
    with atomic_txn():
        rc = execute_rowcount(
            "UPDATE workflow_task_leases "
            "SET status = 'completed', completed_at = ? "
            "WHERE jti = ? AND client_id = ? AND status IN ('issued', 'consumed') AND exp_at > ?",
            (now, jti, client_id, now),
        )
        if rc != 1:
            row = fetchone(
                "SELECT client_id, status, exp_at FROM workflow_task_leases WHERE jti = ?",
                (jti,),
            )
            if not row:
                raise LeaseSecurityError("Task lease not found.", code="invalid_lease_format")
            if not hmac.compare_digest(str(row.get("client_id") or ""), client_id):
                raise LeaseSecurityError("Task lease does not belong to client.", code="lease_client_mismatch")
            status = str(row.get("status") or "")
            if status == "revoked":
                raise LeaseSecurityError("Task lease has been revoked.", code="lease_revoked")
            if status == "completed":
                raise LeaseSecurityError("Task lease has already been completed.", code="lease_already_consumed")
            if status == "expired" or int(row.get("exp_at") or 0) <= now:
                raise LeaseSecurityError("Task lease has expired.", code="lease_expired")
            raise LeaseSecurityError("Task lease cannot be completed.", code="lease_revoked")


def _revoke_single_lease(jti: str) -> None:
    now = int(time.time())
    with atomic_txn():
        execute_rowcount(
            "UPDATE workflow_task_leases "
            "SET status = 'revoked', revoked_at = ? "
            "WHERE jti = ? AND status IN ('issued', 'consumed')",
            (now, jti),
        )


_RECURRING_FAILURE_WINDOW_SEC = 86400
_RECURRING_FAILURE_THRESHOLD = 3
_EXCLUDED_FAILURE_ERROR_CODES: frozenset[str] = frozenset(
    {"cancelled", "killed", "step_cancelled"}
)


def _check_outbound_dlp(resolved_input: Any) -> List[str]:
    """Scan resolved outbound payload against BLOCKING_SECRET_RULES."""
    hits = scan_blocking_secrets(resolved_input)
    # Keep strictly aligned with BLOCKING_SECRET_RULES exported from gateway.dlp
    return [rule for rule in hits if rule in BLOCKING_SECRET_RULES]


def _maybe_report_recurring_step_failure(
    *,
    project_id: str,
    workflow_id: str,
    node_id: str,
    capability_id: str,
    status: str,
    error_code: Optional[str],
    error_detail: Optional[str],
    workflow_name: str = "",
    run_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Invoke M8 v2 self-learning loop when a step fails >=3 times in 24h.

    Strictly excludes ``cancelled`` / ``killed`` outcomes, deduplicates on
    multiples of ``_RECURRING_FAILURE_THRESHOLD`` (3rd, 6th, ...), and swallows
    errors so consolidation never interrupts workflow execution.
    """
    try:
        if str(status or "").strip().lower() != "failed":
            return None
        clean_err_code = str(error_code or "").strip()
        if not clean_err_code or clean_err_code.lower() in _EXCLUDED_FAILURE_ERROR_CODES:
            return None
        clean_proj = str(project_id or "").strip()
        clean_wf_id = str(workflow_id or "").strip()
        clean_node_id = str(node_id or "").strip()
        if not clean_proj or not clean_node_id:
            return None

        if not clean_wf_id and run_id:
            run_row = fetchone(
                "SELECT workflow_id FROM workflow_runs "
                "WHERE run_id = ? AND project_id = ?",
                (str(run_id).strip(), clean_proj),
            )
            clean_wf_id = str((run_row or {}).get("workflow_id") or "").strip()
        if not clean_wf_id:
            return None

        cutoff = int(time.time()) - _RECURRING_FAILURE_WINDOW_SEC
        rows = fetchall(
            "SELECT s.run_id, s.step_run_id, s.finished_at, s.updated_at "
            "FROM workflow_step_runs s "
            "JOIN workflow_runs r ON r.run_id = s.run_id "
            "WHERE s.project_id = ? "
            "AND r.workflow_id = ? "
            "AND r.project_id = ? "
            "AND s.node_id = ? "
            "AND s.status = 'failed' "
            "AND s.error_code = ? "
            "AND COALESCE(s.finished_at, s.updated_at) >= ? "
            "ORDER BY COALESCE(s.finished_at, s.updated_at) DESC, s.step_run_id DESC",
            (clean_proj, clean_wf_id, clean_proj, clean_node_id, clean_err_code, cutoff),
        )
        failure_count_24h = len(rows or ())
        if (
            failure_count_24h < _RECURRING_FAILURE_THRESHOLD
            or failure_count_24h % _RECURRING_FAILURE_THRESHOLD != 0
        ):
            return None

        recent_run_ids: List[str] = []
        seen_runs: Set[str] = set()
        for row in rows or ():
            rid = str(row.get("run_id") or "").strip()
            if rid and rid not in seen_runs:
                seen_runs.add(rid)
                recent_run_ids.append(rid)
                if len(recent_run_ids) >= 20:
                    break

        wf_name = str(workflow_name or "").strip()
        if not wf_name:
            try:
                wf_row = fetchone(
                    "SELECT name FROM workflow_definitions "
                    "WHERE workflow_id = ? AND project_id = ?",
                    (clean_wf_id, clean_proj),
                )
                wf_name = str((wf_row or {}).get("name") or "").strip()
            except Exception:
                wf_name = ""
        if not wf_name:
            wf_name = clean_wf_id

        from ..graphify_engine.mistake_consolidator import ingest_workflow_mistake_report

        return ingest_workflow_mistake_report(
            project_id=clean_proj,
            workflow_id=clean_wf_id,
            workflow_name=wf_name,
            node_id=clean_node_id,
            capability_id=str(capability_id or "").strip() or "unknown",
            error_code=clean_err_code,
            error_summary=_mask_str(error_detail or "", max_len=_MAX_ERROR_DETAIL_CHARS),
            failure_count_24h=failure_count_24h,
            run_ids=recent_run_ids,
        )
    except Exception as exc:
        logger.warning(
            "M8 v2 workflow failure feedback hook failed gracefully "
            "(project=%s, workflow=%s, node=%s, error_code=%s): %s",
            project_id,
            workflow_id,
            node_id,
            error_code,
            exc,
        )
        return None


# ---------------------------------------------------------------------------
# In-Memory Run State (SSE Ring Buffer + Futures + Approval Events)
# ---------------------------------------------------------------------------


@dataclass
class _ApprovalWaiter:
    approval_id: str
    event: asyncio.Event
    decision: Optional[Dict[str, Any]] = None


@dataclass
class _RunState:
    run_id: str
    project_id: str
    workflow_id: str
    version_id: str
    version_num: int
    loop: asyncio.AbstractEventLoop
    events: Deque[Tuple[int, str, str]] = field(default_factory=lambda: deque(maxlen=_RING_BUFFER_MAX))
    subscribers: List[asyncio.Queue[Optional[Tuple[int, str, str]]]] = field(default_factory=list)
    next_seq: int = 1
    terminal_emitted: bool = False
    killed: bool = False
    task: Optional[asyncio.Task[Any]] = None
    step_run_by_node: Dict[str, str] = field(default_factory=dict)
    step_futures: Dict[str, asyncio.Future[Dict[str, Any]]] = field(default_factory=dict)
    approval_waiters: Dict[str, _ApprovalWaiter] = field(default_factory=dict)
    approved_step_runs: Set[str] = field(default_factory=set)
    active_step_clients: Dict[str, Tuple[str, Optional[str]]] = field(default_factory=dict)
    actor_ctx: Dict[str, Any] = field(default_factory=dict)
    workflow_name: str = ""


# ---------------------------------------------------------------------------
# WorkflowEngine Singleton
# ---------------------------------------------------------------------------


class WorkflowEngine:
    """Async DAG orchestrator with SSE bus, approval gates, client leasing, and kill switch."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._runs: Dict[str, _RunState] = {}
        self._approval_to_run: Dict[str, str] = {}

    def reset(self) -> None:
        """Clear in-memory run state and cancel running tasks (for tests/shutdown)."""
        with self._lock:
            states = list(self._runs.values())
            self._runs.clear()
            self._approval_to_run.clear()
        for st in states:
            if st.task is not None and not st.task.done():
                try:
                    st.loop.call_soon_threadsafe(st.task.cancel)
                except RuntimeError:
                    pass

    # ------------------------------------------------------------------
    # SSE Event Bus
    # ------------------------------------------------------------------

    def _emit_event(self, run_id: str, event_type: str, payload: Mapping[str, Any]) -> Optional[int]:
        """Append event to ring buffer and fan out to live SSE subscribers."""
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                return None
            if state.terminal_emitted and event_type in _TERMINAL_SSE_EVENTS:
                return None
            seq = state.next_seq
            state.next_seq += 1
            enriched = dict(payload)
            enriched.setdefault("run_id", run_id)
            enriched["seq"] = seq
            enriched.setdefault("ts", int(time.time()))
            masked_payload, _ = mask_object(enriched)
            data_json = json.dumps(masked_payload, ensure_ascii=False, default=str)
            frame_tuple = (seq, event_type, data_json)
            state.events.append(frame_tuple)
            is_terminal = event_type in _TERMINAL_SSE_EVENTS
            if is_terminal:
                state.terminal_emitted = True
            subs = list(state.subscribers)
            loop = state.loop

        def _deliver() -> None:
            for q in subs:
                try:
                    q.put_nowait(frame_tuple)
                except asyncio.QueueFull:
                    try:
                        q.get_nowait()
                        q.put_nowait(frame_tuple)
                    except Exception:
                        pass
                if is_terminal:
                    try:
                        q.put_nowait(None)
                    except asyncio.QueueFull:
                        pass

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is loop:
            _deliver()
        elif not loop.is_closed():
            try:
                loop.call_soon_threadsafe(_deliver)
            except RuntimeError:
                pass
        return seq

    async def subscribe_run(
        self,
        run_id: str,
        last_event_id: int = 0,
    ) -> AsyncIterator[str]:
        """Yield SSE frames with monotonic IDs, ``Last-Event-ID`` replay, and 15s keepalives."""
        cursor_seq = max(0, int(last_event_id or 0))
        loop = asyncio.get_running_loop()

        with self._lock:
            state = self._runs.get(run_id)

        if state is None or state.loop is not loop:
            # Restarted or evicted — synthesize snapshot + terminal event from DB.
            try:
                run_row = await asyncio.to_thread(get_run, run_id, None, include_steps=True)
            except WorkflowStoreError:
                return
            synth_seq = cursor_seq
            if cursor_seq == 0:
                for step in run_row.get("steps") or []:
                    synth_seq += 1
                    step_payload = {
                        "run_id": run_id,
                        "step_run_id": step["step_run_id"],
                        "node_id": step["node_id"],
                        "node_type": step["node_type"],
                        "status": step["status"],
                        "assigned_client_id": step.get("assigned_client_id"),
                        "error_code": step.get("error_code"),
                        "seq": synth_seq,
                        "ts": int(step.get("updated_at") or time.time()),
                    }
                    yield _format_sse_frame(
                        synth_seq, "step_update", json.dumps(step_payload, ensure_ascii=False)
                    )
            status = str(run_row.get("status") or "")
            if status in _TERMINAL_RUN_STATUSES:
                synth_seq += 1
                evt_name = "run_killed" if status == "killed" else status
                term_payload = {
                    "run_id": run_id,
                    "status": status,
                    "error_code": run_row.get("error_code"),
                    "error_detail": run_row.get("error_detail"),
                    "output_summary": run_row.get("output_summary"),
                    "seq": synth_seq,
                    "ts": int(run_row.get("finished_at") or run_row.get("updated_at") or time.time()),
                }
                yield _format_sse_frame(
                    synth_seq, evt_name, json.dumps(term_payload, ensure_ascii=False)
                )
            return

        sub_q: asyncio.Queue[Optional[Tuple[int, str, str]]] = asyncio.Queue(
            maxsize=_SUBSCRIBER_QUEUE_MAX
        )
        with self._lock:
            replay = [item for item in state.events if item[0] > cursor_seq]
            already_done = state.terminal_emitted
            if not already_done:
                state.subscribers.append(sub_q)

        last_yielded_seq = cursor_seq
        try:
            for seq, evt_type, data_json in replay:
                last_yielded_seq = seq
                yield _format_sse_frame(seq, evt_type, data_json)
                if evt_type in _TERMINAL_SSE_EVENTS:
                    return

            if already_done:
                if not replay:
                    latest_seq = state.events[-1][0] if state.events else 0
                    if latest_seq > 0 and cursor_seq >= latest_seq:
                        return
                    try:
                        run_row = await asyncio.to_thread(get_run, run_id)
                    except WorkflowStoreError:
                        return
                    status = str(run_row.get("status") or "")
                    if status in _TERMINAL_RUN_STATUSES:
                        synth_seq = max(last_yielded_seq + 1, state.next_seq)
                        evt_name = "run_killed" if status == "killed" else status
                        term_payload = {
                            "run_id": run_id,
                            "status": status,
                            "error_code": run_row.get("error_code"),
                            "error_detail": run_row.get("error_detail"),
                            "output_summary": run_row.get("output_summary"),
                            "seq": synth_seq,
                            "ts": int(run_row.get("finished_at") or time.time()),
                        }
                        yield _format_sse_frame(
                            synth_seq, evt_name, json.dumps(term_payload, ensure_ascii=False)
                        )
                return

            while True:
                try:
                    item = await asyncio.wait_for(sub_q.get(), timeout=_SSE_KEEPALIVE_SEC)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    return
                seq, evt_type, data_json = item
                if seq <= last_yielded_seq:
                    continue
                last_yielded_seq = seq
                yield _format_sse_frame(seq, evt_type, data_json)
                if evt_type in _TERMINAL_SSE_EVENTS:
                    return
        finally:
            with self._lock:
                st = self._runs.get(run_id)
                if st is not None:
                    st.subscribers = [q for q in st.subscribers if q is not sub_q]

    # ------------------------------------------------------------------
    # Triggering & Running Workflows
    # ------------------------------------------------------------------

    async def start_run(
        self,
        workflow_id: str,
        project_id: str,
        *,
        trigger_input: Optional[Dict[str, Any]] = None,
        version: Optional[int] = None,
        trigger_type: str = "manual",
        actor_username: str,
        actor_role: str,
        actor_persona: str = "",
        actor_capabilities: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Load workflow + immutable DAG version, persist run/steps, and launch async DAG task."""
        wf = get_workflow(workflow_id, project_id)
        if wf.get("status") == "archived":
            raise WorkflowStoreError(
                f"Workflow '{workflow_id}' is archived and cannot be executed.",
                code="workflow_archived",
                status_code=409,
            )

        if version is not None:
            ver = get_workflow_version(workflow_id, int(version), project_id)
        else:
            ver = wf.get("version") or get_workflow_version(
                workflow_id,
                int(wf.get("active_version") or wf.get("latest_version") or 1),
                project_id,
            )

        dag = ver.get("dag") or {}
        try:
            validate_dag_definition(dag)
        except WorkflowSchemaError as exc:
            raise WorkflowStoreError(str(exc), code=exc.code, status_code=400) from exc

        raw_input = trigger_input if isinstance(trigger_input, dict) else {}
        masked_trigger_input, _ = mask_object(raw_input)
        if not isinstance(masked_trigger_input, dict):
            masked_trigger_input = {}

        run_row = create_run(
            workflow_id=wf["workflow_id"],
            version_id=ver["version_id"],
            version_num=int(ver["version_num"]),
            project_id=wf["project_id"],
            trigger_type=trigger_type,
            trigger_input=masked_trigger_input,
            triggered_by=actor_username,
            triggered_role=actor_role,
            status="queued",
        )
        run_id = run_row["run_id"]

        step_run_by_node: Dict[str, str] = {}
        created_steps: List[Dict[str, Any]] = []
        for node in dag.get("nodes") or []:
            nid = _node_id_of(node)
            ntype = _node_type_of(node)
            cap_id = node.get("capability_id")
            stored_type = str(cap_id) if cap_id else ntype
            step = create_step_run(
                run_id=run_id,
                project_id=wf["project_id"],
                node_id=nid,
                node_type=stored_type,
                status="pending",
            )
            step_run_by_node[nid] = step["step_run_id"]
            created_steps.append(step)

        actor_ctx: Dict[str, Any] = {
            "project_id": wf["project_id"],
            "workflow_id": wf["workflow_id"],
            "run_id": run_id,
            "actor_username": actor_username,
            "actor_role": actor_role,
            "actor_persona": actor_persona or actor_role,
            "actor_capabilities": list(actor_capabilities) if actor_capabilities is not None else None,
        }

        loop = asyncio.get_running_loop()
        state = _RunState(
            run_id=run_id,
            project_id=wf["project_id"],
            workflow_id=wf["workflow_id"],
            version_id=ver["version_id"],
            version_num=int(ver["version_num"]),
            loop=loop,
            step_run_by_node=step_run_by_node,
            actor_ctx=actor_ctx,
            workflow_name=str(wf.get("name") or ""),
        )
        with self._lock:
            self._runs[run_id] = state

        append_audit_log(
            event_type="run.started",
            outcome="ok",
            project_id=wf["project_id"],
            actor_username=actor_username,
            actor_role=actor_role,
            workflow_id=wf["workflow_id"],
            run_id=run_id,
            details={
                "version_num": ver["version_num"],
                "trigger_type": trigger_type,
                "node_count": len(created_steps),
            },
        )

        self._emit_event(
            run_id,
            "run_queued",
            {
                "run_id": run_id,
                "workflow_id": wf["workflow_id"],
                "version_num": int(ver["version_num"]),
                "status": "queued",
                "step_count": len(created_steps),
            },
        )

        state.task = loop.create_task(
            self._execute_dag_run(
                state,
                dag=copy.deepcopy(dag),
                trigger_input=copy.deepcopy(masked_trigger_input),
            ),
            name=f"wf-run-{run_id}",
        )

        summary = dict(run_row)
        summary["steps"] = created_steps
        summary["step_count"] = len(created_steps)
        return summary

    async def _execute_dag_run(
        self,
        state: _RunState,
        *,
        dag: Dict[str, Any],
        trigger_input: Dict[str, Any],
        initial_context: Optional[Dict[str, Any]] = None,
        initial_node_states: Optional[Dict[str, str]] = None,
        initial_edge_states: Optional[Dict[int, str]] = None,
    ) -> None:
        run_id = state.run_id
        now = int(time.time())
        try:
            update_run_status(run_id, "running", started_at=now)
            self._emit_event(run_id, "run_started", {"status": "running"})

            nodes: Dict[str, Dict[str, Any]] = {
                _node_id_of(n): n for n in (dag.get("nodes") or []) if isinstance(n, dict)
            }
            edges: List[Dict[str, Any]] = [
                e for e in (dag.get("edges") or []) if isinstance(e, dict)
            ]
            incoming: Dict[str, List[int]] = {nid: [] for nid in nodes}
            outgoing: Dict[str, List[int]] = {nid: [] for nid in nodes}
            for idx, edge in enumerate(edges):
                src = _edge_src(edge)
                dst = _edge_dst(edge)
                if src in outgoing and dst in incoming:
                    outgoing[src].append(idx)
                    incoming[dst].append(idx)

            context: Dict[str, Any] = (
                copy.deepcopy(initial_context)
                if initial_context is not None
                else {
                    "trigger": {"input": copy.deepcopy(trigger_input)},
                    "steps": {},
                    "meta": {
                        "run_id": run_id,
                        "project_id": state.project_id,
                        "workflow_id": state.workflow_id,
                        "actor": state.actor_ctx.get("actor_username") or "",
                    },
                }
            )
            node_states: Dict[str, str] = (
                dict(initial_node_states)
                if initial_node_states is not None
                else {nid: "pending" for nid in nodes}
            )
            edge_states: Dict[int, str] = (
                dict(initial_edge_states)
                if initial_edge_states is not None
                else {idx: "pending" for idx in range(len(edges))}
            )

            sem = asyncio.Semaphore(MAX_FANOUT_PER_NODE)
            in_flight: Dict[asyncio.Task[Tuple[str, str, Any, Optional[str], Optional[str]]], str] = {}
            run_error: Optional[Tuple[str, str]] = None

            def _mark_node_skipped(nid: str) -> None:
                node_states[nid] = "skipped"
                step_run_id = state.step_run_by_node[nid]
                update_step_run(step_run_id, status="skipped", finished_at=int(time.time()))
                context["steps"][nid] = {"status": "skipped", "output": None}
                for eidx in outgoing[nid]:
                    if edge_states[eidx] == "pending":
                        edge_states[eidx] = "skipped"
                self._emit_event(
                    run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": nid,
                        "node_type": _node_type_of(nodes[nid]),
                        "status": "skipped",
                    },
                )

            def _resolve_outgoing_edges(nid: str, branch_decision: Any) -> None:
                out_idxs = outgoing[nid]
                if not out_idxs:
                    return
                node = nodes[nid]
                ntype = _node_type_of(node)

                if ntype == "condition":
                    matched = bool(branch_decision.get("matched")) if isinstance(branch_decision, dict) else bool(branch_decision)
                    true_lbl = str(_get_node_param(node, "true_branch", default="true")).strip().lower()
                    false_lbl = str(_get_node_param(node, "false_branch", default="false")).strip().lower()
                    for eidx in out_idxs:
                        lbl = _edge_label(edges[eidx])
                        if lbl is None:
                            edge_states[eidx] = "active"
                        else:
                            norm = lbl.lower()
                            if norm in (true_lbl, "true", "yes", "1"):
                                edge_states[eidx] = "active" if matched else "skipped"
                            elif norm in (false_lbl, "false", "no", "0"):
                                edge_states[eidx] = "skipped" if matched else "active"
                            else:
                                # Allow boolean condition directly on edge label
                                try:
                                    ok = evaluate_condition(lbl, context)
                                    edge_states[eidx] = "active" if ok else "skipped"
                                except UnsafeExpressionError:
                                    edge_states[eidx] = "skipped"
                    return

                if ntype == "switch":
                    matched_val = branch_decision.get("branch") if isinstance(branch_decision, dict) else branch_decision
                    matched_str = "" if matched_val is None else str(matched_val).strip().lower()
                    any_explicit_hit = False
                    default_edges: List[int] = []
                    for eidx in out_idxs:
                        lbl = _edge_label(edges[eidx])
                        if lbl is None:
                            edge_states[eidx] = "active"
                            continue
                        norm = lbl.lower()
                        if norm == "default":
                            default_edges.append(eidx)
                        elif norm == matched_str:
                            edge_states[eidx] = "active"
                            any_explicit_hit = True
                        else:
                            edge_states[eidx] = "skipped"
                    for eidx in default_edges:
                        edge_states[eidx] = "skipped" if any_explicit_hit else "active"
                    return

                # Normal node: activate all outgoing edges (honoring optional edge condition)
                for eidx in out_idxs:
                    lbl = _edge_label(edges[eidx])
                    if lbl is None:
                        edge_states[eidx] = "active"
                    else:
                        norm = lbl.lower()
                        if norm in ("true", "false", "default"):
                            edge_states[eidx] = "active"
                        else:
                            try:
                                edge_states[eidx] = "active" if evaluate_condition(lbl, context) else "skipped"
                            except UnsafeExpressionError:
                                edge_states[eidx] = "skipped"

            def _evaluate_readiness(nid: str) -> str:
                """Return 'wait' | 'run' | 'skip' | 'fail' for a pending node."""
                inc = incoming[nid]
                if not inc:
                    return "run"
                states = [edge_states[eidx] for eidx in inc]
                node = nodes[nid]
                ntype = _node_type_of(node)

                if ntype == "join":
                    join_mode = str(
                        _get_node_param(node, "join_mode", "join_policy", default="all")
                    ).strip().lower()
                    fail_on_err = bool(
                        _get_node_param(node, "fail_on_branch_error", default=True)
                    )
                    if join_mode == "any":
                        if "active" in states:
                            return "run"
                        if all(s == "skipped" for s in states):
                            return "skip"
                        if "pending" not in states and "active" not in states:
                            return "fail"
                        return "wait"
                    # join_mode == "all"
                    if "pending" in states:
                        return "wait"
                    if all(s == "skipped" for s in states):
                        return "skip"
                    if fail_on_err and "failed" in states:
                        return "fail"
                    return "run" if "active" in states else "skip"

                # Normal / sink / action / condition nodes: wait until all incoming resolved
                if "pending" in states:
                    return "wait"
                if all(s == "skipped" for s in states):
                    return "skip"
                if "failed" in states and "active" not in states:
                    return "fail"
                return "run" if "active" in states else "skip"

            while True:
                if state.killed:
                    raise _RunKilledSignal()

                # Propagate skips and schedule ready nodes.
                progressed = True
                while progressed and run_error is None:
                    progressed = False
                    for nid in nodes:
                        if node_states[nid] != "pending":
                            continue
                        readiness = _evaluate_readiness(nid)
                        if readiness == "skip":
                            _mark_node_skipped(nid)
                            progressed = True
                        elif readiness == "fail":
                            node_states[nid] = "failed"
                            run_error = ("upstream_failed", f"Upstream branch failed before '{nid}'.")
                            progressed = True
                        elif readiness == "run":
                            node_states[nid] = "running"
                            upstream_ids = [_edge_src(edges[eidx]) for eidx in incoming[nid] if edge_states[eidx] == "active"]

                            async def _runner(
                                _nid: str = nid,
                                _node: Dict[str, Any] = nodes[nid],
                                _up: List[str] = upstream_ids,
                            ) -> Tuple[str, str, Any, Optional[str], Optional[str]]:
                                async with sem:
                                    return await self._execute_single_node(
                                        state,
                                        node_id=_nid,
                                        node=_node,
                                        context=context,
                                        upstream_node_ids=_up,
                                    )

                            t = asyncio.create_task(_runner(), name=f"wf-step-{run_id}-{nid}")
                            in_flight[t] = nid
                            progressed = True

                if run_error is not None and not in_flight:
                    break
                if not in_flight:
                    break

                done_tasks, _ = await asyncio.wait(
                    list(in_flight.keys()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done_tasks:
                    nid = in_flight.pop(task)
                    if state.killed:
                        raise _RunKilledSignal()
                    try:
                        _, status, output, err_code, err_detail = task.result()
                    except asyncio.CancelledError:
                        if state.killed:
                            raise _RunKilledSignal()
                        status, output, err_code, err_detail = (
                            "failed",
                            None,
                            "step_cancelled",
                            "Step task cancelled.",
                        )
                    except Exception as exc:
                        status, output, err_code, err_detail = (
                            "failed",
                            None,
                            "step_internal_error",
                            _mask_str(f"{type(exc).__name__}: {exc}"),
                        )

                    node_states[nid] = status
                    context["steps"][nid] = {
                        "status": status,
                        "output": copy.deepcopy(output),
                    }
                    if status == "done":
                        _resolve_outgoing_edges(nid, output)
                    else:
                        for eidx in outgoing[nid]:
                            if edge_states[eidx] == "pending":
                                edge_states[eidx] = "failed"
                        if run_error is None:
                            run_error = (err_code or "step_failed", _mask_str(err_detail or "Step failed."))

                if run_error is not None and in_flight:
                    # Cancel remaining in-flight tasks when run enters failed terminal state.
                    for other_task in list(in_flight.keys()):
                        other_task.cancel()
                    await asyncio.gather(*in_flight.keys(), return_exceptions=True)
                    in_flight.clear()
                    break

            if state.killed:
                raise _RunKilledSignal()

            finished_at = int(time.time())
            if run_error is not None:
                err_code, err_detail = run_error
                revoke_leases_for_run(run_id, include_consumed=True)
                update_run_status(
                    run_id,
                    "failed",
                    error_code=err_code,
                    error_detail=err_detail,
                    finished_at=finished_at,
                )
                append_audit_log(
                    event_type="run.failed",
                    outcome="failed",
                    project_id=state.project_id,
                    actor_username=state.actor_ctx.get("actor_username"),
                    actor_role=state.actor_ctx.get("actor_role"),
                    workflow_id=state.workflow_id,
                    run_id=run_id,
                    details={"error_code": err_code, "error_detail": err_detail},
                )
                self._emit_event(
                    run_id,
                    "failed",
                    {
                        "status": "failed",
                        "error_code": err_code,
                        "error_detail": err_detail,
                        "finished_at": finished_at,
                    },
                )
                return

            # Build concise output summary from completed sink/last nodes
            output_summary = self._build_output_summary(nodes, node_states, context)
            update_run_status(
                run_id,
                "done",
                output_summary=output_summary,
                finished_at=finished_at,
            )
            append_audit_log(
                event_type="run.completed",
                outcome="ok",
                project_id=state.project_id,
                actor_username=state.actor_ctx.get("actor_username"),
                actor_role=state.actor_ctx.get("actor_role"),
                workflow_id=state.workflow_id,
                run_id=run_id,
                details={
                    "done_steps": sum(1 for s in node_states.values() if s == "done"),
                    "skipped_steps": sum(1 for s in node_states.values() if s == "skipped"),
                },
            )
            self._emit_event(
                run_id,
                "done",
                {
                    "status": "done",
                    "output_summary": output_summary,
                    "finished_at": finished_at,
                },
            )
        except (asyncio.CancelledError, _RunKilledSignal):
            # kill_run() owns status updates & SSE run_killed emission; just exit cleanly.
            return
        except Exception as exc:
            logger.exception("WorkflowEngine run %s crashed", run_id)
            err_detail = _mask_str(f"{type(exc).__name__}: {exc}")
            try:
                revoke_leases_for_run(run_id, include_consumed=True)
                update_run_status(
                    run_id,
                    "failed",
                    error_code="engine_internal_error",
                    error_detail=err_detail,
                    finished_at=int(time.time()),
                )
            except Exception:
                pass
            self._emit_event(
                run_id,
                "failed",
                {
                    "status": "failed",
                    "error_code": "engine_internal_error",
                    "error_detail": err_detail,
                },
            )

    @staticmethod
    def _build_output_summary(
        nodes: Mapping[str, Dict[str, Any]],
        node_states: Mapping[str, str],
        context: Mapping[str, Any],
    ) -> Dict[str, Any]:
        steps_ctx = context.get("steps") or {}
        summary: Dict[str, Any] = {
            "completed_nodes": [nid for nid, st in node_states.items() if st == "done"],
            "skipped_nodes": [nid for nid, st in node_states.items() if st == "skipped"],
            "outputs": {},
        }
        for nid, node in nodes.items():
            if node_states.get(nid) != "done":
                continue
            step_data = steps_ctx.get(nid) or {}
            out = step_data.get("output")
            if _node_type_of(node) == "sink" or out is not None:
                masked_out, _ = mask_object(out)
                summary["outputs"][nid] = masked_out
        return summary

    # ------------------------------------------------------------------
    # Single-Node Execution
    # ------------------------------------------------------------------

    async def _execute_single_node(
        self,
        state: _RunState,
        *,
        node_id: str,
        node: Dict[str, Any],
        context: Dict[str, Any],
        upstream_node_ids: Sequence[str],
    ) -> Tuple[str, str, Any, Optional[str], Optional[str]]:
        run_id = state.run_id
        step_run_id = state.step_run_by_node[node_id]
        ntype = _node_type_of(node)
        cap_id = str(node.get("capability_id") or "").strip()
        started_at = int(time.time())

        if state.killed:
            raise _RunKilledSignal()

        try:
            # --- 1. Trigger ---
            if ntype == "trigger":
                out = copy.deepcopy((context.get("trigger") or {}).get("input") or {})
                update_step_run(
                    step_run_id,
                    status="done",
                    output=out,
                    started_at=started_at,
                    finished_at=int(time.time()),
                )
                self._emit_event(
                    run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": node_id,
                        "node_type": ntype,
                        "status": "done",
                        "output": out,
                    },
                )
                return node_id, "done", out, None, None

            # --- 2. Condition ---
            if ntype == "condition":
                expr = _get_node_param(node, "expr", "expression", "condition", default="")
                if not isinstance(expr, str) or not expr.strip():
                    raise _StepExecutionError(
                        f"Condition node '{node_id}' is missing expression.",
                        code="invalid_dag",
                        retryable=False,
                    )
                try:
                    matched = evaluate_condition(expr.strip(), context)
                except UnsafeExpressionError as exc:
                    raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc
                true_lbl = str(_get_node_param(node, "true_branch", default="true"))
                false_lbl = str(_get_node_param(node, "false_branch", default="false"))
                out = {"matched": matched, "branch": true_lbl if matched else false_lbl}
                update_step_run(
                    step_run_id,
                    status="done",
                    resolved_input={"expression": expr.strip()},
                    output=out,
                    started_at=started_at,
                    finished_at=int(time.time()),
                )
                self._emit_event(
                    run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": node_id,
                        "node_type": ntype,
                        "status": "done",
                        "output": out,
                    },
                )
                return node_id, "done", out, None, None

            # --- 3. Switch ---
            if ntype == "switch":
                expr = _get_node_param(node, "expr", "expression", default="")
                if not isinstance(expr, str) or not expr.strip():
                    raise _StepExecutionError(
                        f"Switch node '{node_id}' is missing expression.",
                        code="invalid_dag",
                        retryable=False,
                    )
                raw_expr = expr.strip()
                tpl = raw_expr if "{{" in raw_expr else f"{{{{{raw_expr}}}}}"
                try:
                    resolved_val = resolve_template(tpl, context)
                except UnsafeExpressionError as exc:
                    raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc
                cases = _get_node_param(node, "cases", default={})
                branch = _get_node_param(node, "default_branch", default="default")
                if isinstance(cases, Mapping):
                    key_str = "" if resolved_val is None else str(resolved_val)
                    if key_str in cases:
                        branch = str(cases[key_str])
                    elif resolved_val is not None:
                        branch = key_str
                elif resolved_val is not None:
                    branch = str(resolved_val)
                out = {"value": resolved_val, "branch": branch}
                update_step_run(
                    step_run_id,
                    status="done",
                    resolved_input={"expression": raw_expr},
                    output=out,
                    started_at=started_at,
                    finished_at=int(time.time()),
                )
                self._emit_event(
                    run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": node_id,
                        "node_type": ntype,
                        "status": "done",
                        "output": out,
                    },
                )
                return node_id, "done", out, None, None

            # --- 4. Parallel / Join / Loop ---
            if ntype in ("parallel", "join", "loop"):
                merged: Dict[str, Any] = {}
                for up_id in upstream_node_ids:
                    merged[up_id] = copy.deepcopy(
                        ((context.get("steps") or {}).get(up_id) or {}).get("output")
                    )
                out = (
                    {"completed_branches": list(upstream_node_ids), "merged": merged}
                    if ntype == "join"
                    else {"upstream": list(upstream_node_ids), "merged": merged}
                )
                update_step_run(
                    step_run_id,
                    status="done",
                    output=out,
                    started_at=started_at,
                    finished_at=int(time.time()),
                )
                self._emit_event(
                    run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": node_id,
                        "node_type": ntype,
                        "status": "done",
                        "output": out,
                    },
                )
                return node_id, "done", out, None, None

            # --- 5. Explicit Approval Gate ---
            if ntype == "approval":
                raw_in = self._extract_node_input(node)
                try:
                    resolved_in = resolve_template(raw_in, context)
                except UnsafeExpressionError as exc:
                    raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc
                dlp_hits = _check_outbound_dlp(resolved_in)
                if dlp_hits:
                    raise _StepExecutionError(
                        f"Approval summary blocked by DLP rules: {', '.join(dlp_hits)}",
                        code="dlp_blocked",
                        retryable=False,
                    )
                approval_out = await self._await_human_approval(
                    state,
                    node_id=node_id,
                    node=node,
                    step_run_id=step_run_id,
                    capability_id=cap_id or "gate.human_approval",
                    risk_level="high",
                    summary_payload=resolved_in if isinstance(resolved_in, dict) else {"summary": str(resolved_in)},
                )
                update_step_run(
                    step_run_id,
                    status="done",
                    resolved_input=resolved_in if isinstance(resolved_in, dict) else {"value": resolved_in},
                    output=approval_out,
                    started_at=started_at,
                    finished_at=int(time.time()),
                )
                self._emit_event(
                    run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": node_id,
                        "node_type": ntype,
                        "status": "done",
                        "output": approval_out,
                    },
                )
                return node_id, "done", approval_out, None, None

            # --- 6. Built-in Server / AI / KB / Sink ---
            if ntype in ("server_action", "ai_kb", "sink"):
                if ntype == "sink" and (not cap_id or cap_id not in BUILTIN_SERVER_CAPABILITIES):
                    merged = {
                        up_id: copy.deepcopy(((context.get("steps") or {}).get(up_id) or {}).get("output"))
                        for up_id in upstream_node_ids
                    }
                    raw_in = self._extract_node_input(node)
                    resolved_in = resolve_template(raw_in, context) if raw_in else {}
                    out = resolved_in if isinstance(resolved_in, dict) and resolved_in else {"upstream": merged}
                    update_step_run(
                        step_run_id,
                        status="done",
                        output=out,
                        started_at=started_at,
                        finished_at=int(time.time()),
                    )
                    self._emit_event(
                        run_id,
                        "step_update",
                        {
                            "step_run_id": step_run_id,
                            "node_id": node_id,
                            "node_type": ntype,
                            "status": "done",
                            "output": out,
                        },
                    )
                    return node_id, "done", out, None, None

                out = await self._execute_builtin_with_policy(
                    state,
                    node_id=node_id,
                    node=node,
                    step_run_id=step_run_id,
                    capability_id=cap_id,
                    context=context,
                    started_at=started_at,
                )
                return node_id, "done", out, None, None

            # --- 7. Dynamic Client Action ---
            if ntype == "client_action":
                out = await self._execute_client_action(
                    state,
                    node_id=node_id,
                    node=node,
                    step_run_id=step_run_id,
                    capability_id=cap_id,
                    context=context,
                    started_at=started_at,
                )
                return node_id, "done", out, None, None

            raise _StepExecutionError(
                f"Unsupported node_type '{ntype}' on node '{node_id}'.",
                code="invalid_dag",
                retryable=False,
            )
        except (asyncio.CancelledError, _RunKilledSignal):
            raise
        except _StepExecutionError as exc:
            masked_msg = _mask_str(str(exc))
            update_step_run(
                step_run_id,
                status="failed",
                error_code=exc.code,
                error_detail=masked_msg,
                finished_at=int(time.time()),
            )
            self._emit_event(
                run_id,
                "step_update",
                {
                    "step_run_id": step_run_id,
                    "node_id": node_id,
                    "node_type": ntype,
                    "status": "failed",
                    "error_code": exc.code,
                    "error_detail": masked_msg,
                },
            )
            await asyncio.to_thread(
                _maybe_report_recurring_step_failure,
                project_id=state.project_id,
                workflow_id=state.workflow_id,
                workflow_name=state.workflow_name,
                run_id=run_id,
                node_id=node_id,
                capability_id=cap_id or ntype,
                status="failed",
                error_code=exc.code,
                error_detail=masked_msg,
            )
            return node_id, "failed", None, exc.code, masked_msg

    @staticmethod
    def _extract_node_input(node: Mapping[str, Any]) -> Dict[str, Any]:
        inp = node.get("input")
        if isinstance(inp, Mapping):
            return dict(inp)
        cfg = node.get("config")
        if isinstance(cfg, Mapping):
            # Ignore orchestration meta-keys when config doubles as input.
            reserved = {
                "target_client_id",
                "required_tags",
                "tags",
                "allowed_url_prefixes",
                "requires_approval",
                "require_approval",
                "require_two_person",
                "risk_level",
                "retry_policy",
                "timeout_sec",
                "max_duration_sec",
                "join_mode",
                "join_policy",
                "fail_on_branch_error",
                "idempotent",
                "expr",
                "expression",
                "true_branch",
                "false_branch",
                "cases",
                "default_branch",
            }
            return {k: v for k, v in cfg.items() if k not in reserved}
        return {}

    async def _execute_builtin_with_policy(
        self,
        state: _RunState,
        *,
        node_id: str,
        node: Dict[str, Any],
        step_run_id: str,
        capability_id: str,
        context: Dict[str, Any],
        started_at: int,
    ) -> Dict[str, Any]:
        if not capability_id:
            raise _StepExecutionError(
                f"Server node '{node_id}' is missing capability_id.",
                code="unsupported_builtin_capability",
                retryable=False,
            )

        raw_in = self._extract_node_input(node)
        try:
            resolved_in = resolve_template(raw_in, context)
        except UnsafeExpressionError as exc:
            raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc
        if not isinstance(resolved_in, dict):
            resolved_in = {"value": resolved_in}

        # Outbound DLP blocking check (INV-WF-11) before calling server action
        dlp_hits = _check_outbound_dlp(resolved_in)
        if dlp_hits:
            append_audit_log(
                event_type="workflow.dlp_blocked",
                outcome="blocked",
                project_id=state.project_id,
                actor_username=state.actor_ctx.get("actor_username"),
                actor_role=state.actor_ctx.get("actor_role"),
                workflow_id=state.workflow_id,
                run_id=state.run_id,
                step_run_id=step_run_id,
                details={
                    "node_id": node_id,
                    "capability_id": capability_id,
                    "rules": dlp_hits,
                },
            )
            masked_in, _ = mask_object(resolved_in)
            update_step_run(step_run_id, resolved_input=masked_in)
            raise _StepExecutionError(
                f"Outbound payload blocked by DLP rules: {', '.join(dlp_hits)}",
                code="dlp_blocked",
                retryable=False,
            )

        masked_in, _ = mask_object(resolved_in)
        update_step_run(
            step_run_id,
            status="running",
            resolved_input=masked_in,
            started_at=started_at,
        )
        self._emit_event(
            state.run_id,
            "step_update",
            {
                "step_run_id": step_run_id,
                "node_id": node_id,
                "node_type": capability_id,
                "status": "running",
            },
        )

        retry_policy = node.get("retry_policy") if isinstance(node.get("retry_policy"), Mapping) else {}
        max_attempts = max(1, min(3, int(retry_policy.get("max_attempts") or 1)))
        backoff_sec = max(1, min(60, int(retry_policy.get("backoff_sec") or 1)))

        last_err: Optional[_StepExecutionError] = None
        for attempt in range(1, max_attempts + 1):
            if state.killed:
                raise _RunKilledSignal()
            if attempt > 1:
                update_step_run(step_run_id, attempt=attempt, status="running")
            try:
                res = await execute_builtin_node(
                    capability_id,
                    resolved_in,
                    ctx=state.actor_ctx,
                )
                masked_out = _sanitize_inbound_value(res if isinstance(res, dict) else {"value": res})
                if not isinstance(masked_out, dict):
                    masked_out = {"value": masked_out}
                update_step_run(
                    step_run_id,
                    status="done",
                    output=masked_out,
                    finished_at=int(time.time()),
                )
                self._emit_event(
                    state.run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": node_id,
                        "node_type": capability_id,
                        "status": "done",
                        "output": masked_out,
                    },
                )
                return masked_out
            except (asyncio.CancelledError, _RunKilledSignal):
                raise
            except Exception as exc:
                err_code = str(getattr(exc, "code", None) or "builtin_node_error")
                retryable = err_code not in _NON_RETRYABLE_ERROR_CODES and not isinstance(exc, (PermissionError, ValueError))
                last_err = _StepExecutionError(_mask_str(str(exc)), code=err_code, retryable=retryable)
                if not retryable or attempt >= max_attempts:
                    raise last_err from exc
                await asyncio.sleep(backoff_sec)

        assert last_err is not None
        raise last_err

    async def _await_human_approval(
        self,
        state: _RunState,
        *,
        node_id: str,
        node: Dict[str, Any],
        step_run_id: str,
        capability_id: str,
        risk_level: str,
        summary_payload: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Suspend run/step in ``waiting_approval`` until approved or rejected."""
        run_id = state.run_id
        raw_exp_hours = _get_node_param(node, "expires_in_hours", default=None)
        raw_exp_sec = _get_node_param(node, "expires_in_sec", default=None)
        if raw_exp_sec is not None:
            expires_in_sec = int(raw_exp_sec)
        elif raw_exp_hours is not None:
            expires_in_sec = int(raw_exp_hours) * 3600
        else:
            expires_in_sec = 86400

        req_summary: Dict[str, Any] = {
            "node_id": node_id,
            "capability_id": capability_id,
            "risk_level": risk_level,
            "require_two_person": _get_effective_two_person_flag(node),
            **dict(summary_payload or {}),
        }
        if state.workflow_name and not req_summary.get("workflow_name"):
            req_summary["workflow_name"] = state.workflow_name
        masked_summary, _ = mask_object(req_summary)

        approval = create_approval(
            run_id=run_id,
            step_run_id=step_run_id,
            project_id=state.project_id,
            capability_id=capability_id,
            risk_level=risk_level,
            requested_by=str(state.actor_ctx.get("actor_username") or "workflow_system"),
            request_summary=masked_summary,
            expires_in_sec=expires_in_sec,
        )
        approval_id = approval["approval_id"]

        waiter = _ApprovalWaiter(approval_id=approval_id, event=asyncio.Event())
        with self._lock:
            state.approval_waiters[approval_id] = waiter
            self._approval_to_run[approval_id] = run_id

        update_step_run(step_run_id, status="waiting_approval", resolved_input=masked_summary)
        update_run_status(run_id, "waiting_approval")

        self._emit_event(
            run_id,
            "approval_required",
            {
                "approval_id": approval_id,
                "step_run_id": step_run_id,
                "node_id": node_id,
                "capability_id": capability_id,
                "risk_level": risk_level,
                "request_summary": masked_summary,
                "expires_at": approval["expires_at"],
            },
        )
        self._emit_event(
            run_id,
            "step_update",
            {
                "step_run_id": step_run_id,
                "node_id": node_id,
                "node_type": capability_id,
                "status": "waiting_approval",
                "approval_id": approval_id,
            },
        )

        try:
            await asyncio.wait_for(waiter.event.wait(), timeout=max(1, expires_in_sec))
        except asyncio.TimeoutError as exc:
            expire_approval(approval_id, reason="approval_timeout")
            raise _StepExecutionError(
                f"Approval '{approval_id}' timed out.",
                code="approval_expired",
                retryable=False,
            ) from exc
        finally:
            with self._lock:
                state.approval_waiters.pop(approval_id, None)
                self._approval_to_run.pop(approval_id, None)

        if state.killed:
            raise _RunKilledSignal()

        decision_rec = waiter.decision or get_approval(approval_id, project_id=state.project_id)
        decision_status = str(decision_rec.get("status") or "")
        if decision_status == "approved":
            with self._lock:
                state.approved_step_runs.add(step_run_id)
            update_run_status(run_id, "running")
            return {
                "approval_id": approval_id,
                "decision": "approved",
                "decided_by": decision_rec.get("decided_by"),
                "decision_note": decision_rec.get("decision_note") or "",
            }

        note = _mask_str(decision_rec.get("decision_note") or f"Approval {decision_status}")
        err_code = "approval_expired" if decision_status == "expired" else "approval_rejected"
        raise _StepExecutionError(note, code=err_code, retryable=False)

    async def _execute_client_action(
        self,
        state: _RunState,
        *,
        node_id: str,
        node: Dict[str, Any],
        step_run_id: str,
        capability_id: str,
        context: Dict[str, Any],
        started_at: int,
    ) -> Dict[str, Any]:
        if not capability_id:
            raise _StepExecutionError(
                f"Client action node '{node_id}' is missing capability_id.",
                code="invalid_dag",
                retryable=False,
            )

        raw_in = self._extract_node_input(node)
        try:
            resolved_in = resolve_template(raw_in, context)
        except UnsafeExpressionError as exc:
            raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc
        if not isinstance(resolved_in, dict):
            resolved_in = {"value": resolved_in}

        # 1. Outbound DLP hard-block BEFORE approval creation or client dispatch (INV-WF-11)
        dlp_hits = _check_outbound_dlp(resolved_in)
        if dlp_hits:
            append_audit_log(
                event_type="workflow.dlp_blocked",
                outcome="blocked",
                project_id=state.project_id,
                actor_username=state.actor_ctx.get("actor_username"),
                actor_role=state.actor_ctx.get("actor_role"),
                workflow_id=state.workflow_id,
                run_id=state.run_id,
                step_run_id=step_run_id,
                details={
                    "node_id": node_id,
                    "capability_id": capability_id,
                    "rules": dlp_hits,
                },
            )
            masked_in, _ = mask_object(resolved_in)
            update_step_run(step_run_id, resolved_input=masked_in)
            raise _StepExecutionError(
                f"Outbound payload blocked by DLP rules: {', '.join(dlp_hits)}",
                code="dlp_blocked",
                retryable=False,
            )

        masked_in, _ = mask_object(resolved_in)
        update_step_run(step_run_id, resolved_input=masked_in, started_at=started_at)

        # 2. Check node + DB governance risk/approval BEFORE dispatch
        node_risk = str(_get_node_param(node, "risk_level", default="low")).strip().lower()
        node_req_approval = bool(
            _get_node_param(node, "requires_approval", "require_approval", default=False)
        )
        gov = _lookup_project_capability_governance(state.project_id, capability_id)
        eff_risk = _highest_risk(node_risk, str(gov["risk_level"]))
        needs_approval = node_req_approval or eff_risk == "high" or bool(gov["requires_approval"])

        with self._lock:
            already_approved = step_run_id in state.approved_step_runs

        if needs_approval and not already_approved:
            await self._await_human_approval(
                state,
                node_id=node_id,
                node=node,
                step_run_id=step_run_id,
                capability_id=capability_id,
                risk_level=eff_risk,
                summary_payload={
                    "target_url": masked_in.get("target_url") or masked_in.get("url"),
                    "actions": masked_in.get("actions"),
                    "input": masked_in,
                },
            )

        # 3. Retry policy — NEVER auto-retry high-risk non-idempotent steps!
        is_idempotent = bool(_get_node_param(node, "idempotent", default=False))
        retry_policy = node.get("retry_policy") if isinstance(node.get("retry_policy"), Mapping) else {}
        cfg_max_attempts = max(1, min(3, int(retry_policy.get("max_attempts") or 1)))
        backoff_sec = max(1, min(60, int(retry_policy.get("backoff_sec") or 1)))
        effective_max_attempts = 1 if (eff_risk == "high" and not is_idempotent) else cfg_max_attempts

        target_client_id = _get_node_param(node, "target_client_id", default=None)
        required_tags = _get_node_param(node, "required_tags", "tags", default=None)
        step_prefixes = _get_node_param(node, "allowed_url_prefixes", default=None)
        node_timeout = _get_node_param(node, "max_duration_sec", "timeout_sec", default=None)

        hub = get_client_hub()
        last_err: Optional[_StepExecutionError] = None

        for attempt in range(1, effective_max_attempts + 1):
            if state.killed:
                raise _RunKilledSignal()
            if attempt > 1:
                update_step_run(step_run_id, attempt=attempt, status="pending")

            try:
                try:
                    matched_client = hub.select_matching_client(
                        project_id=state.project_id,
                        capability_id=capability_id,
                        target_client_id=str(target_client_id) if target_client_id else None,
                        required_tags=list(required_tags) if isinstance(required_tags, (list, tuple)) else None,
                    )
                except ClientRegistryError as exc:
                    raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc

                if matched_client is None:
                    raise _StepExecutionError(
                        f"No approved online client matches capability '{capability_id}' for project '{state.project_id}'.",
                        code="no_matching_client_online",
                        retryable=True,
                    )

                matched_cap = matched_client.get("matched_capability") or {}
                client_risk = str(matched_cap.get("risk_level") or "medium").lower()
                eff_risk = _highest_risk(eff_risk, client_risk)
                if eff_risk == "high" and not is_idempotent:
                    effective_max_attempts = 1

                # Re-check approval gate if selected client escalated risk via admin override
                with self._lock:
                    already_approved = step_run_id in state.approved_step_runs
                if (eff_risk == "high" or bool(matched_cap.get("requires_approval"))) and not already_approved:
                    await self._await_human_approval(
                        state,
                        node_id=node_id,
                        node=node,
                        step_run_id=step_run_id,
                        capability_id=capability_id,
                        risk_level=eff_risk,
                        summary_payload={
                            "client_id": matched_client["client_id"],
                            "target_url": masked_in.get("target_url") or masked_in.get("url"),
                            "actions": masked_in.get("actions"),
                            "input": masked_in,
                        },
                    )
                    # Re-check client still online after approval pause
                    matched_client = hub.select_matching_client(
                        project_id=state.project_id,
                        capability_id=capability_id,
                        target_client_id=str(target_client_id) if target_client_id else None,
                        required_tags=list(required_tags) if isinstance(required_tags, (list, tuple)) else None,
                    )
                    if matched_client is None:
                        raise _StepExecutionError(
                            f"No approved online client available after approval for '{capability_id}'.",
                            code="no_matching_client_online",
                            retryable=False,
                        )
                    matched_cap = matched_client.get("matched_capability") or {}

                # Validate resolved input against capability JSON Schema
                cap_schema = matched_cap.get("input_schema")
                if isinstance(cap_schema, dict) and cap_schema:
                    try:
                        validate_step_input(cap_schema, resolved_in)
                    except WorkflowSchemaError as exc:
                        raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc

                # Compute safe intersection of client & step allowed_url_prefixes (INV-WF-08)
                effective_prefixes = _intersect_url_prefixes(
                    matched_client.get("allowed_url_prefixes") or [],
                    step_prefixes if isinstance(step_prefixes, (list, tuple)) else None,
                )

                # Anti-SSRF target URL check BEFORE minting lease or dispatching
                target_urls = _extract_target_urls(resolved_in)
                for url in target_urls:
                    if not is_url_allowed_by_prefixes(url, effective_prefixes):
                        append_audit_log(
                            event_type="lease.url_blocked",
                            outcome="blocked",
                            project_id=state.project_id,
                            actor_username=state.actor_ctx.get("actor_username"),
                            actor_role=state.actor_ctx.get("actor_role"),
                            client_id=matched_client["client_id"],
                            workflow_id=state.workflow_id,
                            run_id=state.run_id,
                            step_run_id=step_run_id,
                            details={
                                "capability_id": capability_id,
                                "blocked_url": _mask_str(url, max_len=512),
                                "allowed_url_prefixes": effective_prefixes,
                            },
                        )
                        raise _StepExecutionError(
                            "Target URL is outside allowed_url_prefixes for this client/step.",
                            code="url_blocked_by_lease",
                            retryable=False,
                        )

                cap_max_dur = int(matched_cap.get("max_duration_sec") or _DEFAULT_CLIENT_STEP_TIMEOUT_SEC)
                desired_dur = int(node_timeout) if node_timeout is not None else cap_max_dur
                max_dur = max(1, min(desired_dur, cap_max_dur, _get_lease_max_ttl()))

                client_id = str(matched_client["client_id"])
                try:
                    lease_token, lease_row = issue_task_lease(
                        run_id=state.run_id,
                        step_run_id=step_run_id,
                        client_id=client_id,
                        project_id=state.project_id,
                        capability_id=capability_id,
                        risk_level=eff_risk,
                        allowed_url_prefixes=effective_prefixes,
                        max_duration_sec=max_dur,
                    )
                except LeaseSecurityError as exc:
                    raise _StepExecutionError(str(exc), code=exc.code, retryable=False) from exc

                jti = lease_row["jti"]
                fut: asyncio.Future[Dict[str, Any]] = state.loop.create_future()
                with self._lock:
                    state.step_futures[step_run_id] = fut
                    state.active_step_clients[step_run_id] = (client_id, jti)

                update_step_run(
                    step_run_id,
                    status="leased",
                    assigned_client_id=client_id,
                    attempt=attempt,
                )
                self._emit_event(
                    state.run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": node_id,
                        "node_type": capability_id,
                        "status": "leased",
                        "assigned_client_id": client_id,
                        "attempt": attempt,
                        "jti": jti,
                    },
                )
                append_audit_log(
                    event_type="task.leased",
                    outcome="ok",
                    project_id=state.project_id,
                    actor_username=state.actor_ctx.get("actor_username"),
                    actor_role=state.actor_ctx.get("actor_role"),
                    client_id=client_id,
                    workflow_id=state.workflow_id,
                    run_id=state.run_id,
                    step_run_id=step_run_id,
                    lease_jti=jti,
                    payload_for_hash=masked_in,
                    details={
                        "capability_id": capability_id,
                        "risk_level": eff_risk,
                        "allowed_url_prefixes": effective_prefixes,
                        "max_duration_sec": max_dur,
                        "attempt": attempt,
                    },
                )

                task_payload: Dict[str, Any] = {
                    "run_id": state.run_id,
                    "step_run_id": step_run_id,
                    "workflow_id": state.workflow_id,
                    "project_id": state.project_id,
                    "capability_id": capability_id,
                    "risk_level": eff_risk,
                    "lease_token": lease_token,
                    "jti": jti,
                    "allowed_url_prefixes": effective_prefixes,
                    "max_duration_sec": max_dur,
                    "input": resolved_in,
                    "issued_at": lease_row["issued_at"],
                    "exp_at": lease_row["exp_at"],
                }

                enqueued = await hub.enqueue_task(client_id, task_payload)
                if not enqueued:
                    _revoke_single_lease(jti)
                    raise _StepExecutionError(
                        f"Failed to enqueue task to client '{client_id}'.",
                        code="client_dispatch_failed",
                        retryable=True,
                    )

                try:
                    result = await asyncio.wait_for(
                        fut,
                        timeout=max_dur + _CLIENT_WAIT_GRACE_SEC,
                    )
                except asyncio.TimeoutError as exc:
                    _revoke_single_lease(jti)
                    raise _StepExecutionError(
                        f"Client '{client_id}' timed out after {max_dur + _CLIENT_WAIT_GRACE_SEC}s.",
                        code="client_step_timeout",
                        retryable=True,
                    ) from exc
                finally:
                    with self._lock:
                        state.step_futures.pop(step_run_id, None)
                        state.active_step_clients.pop(step_run_id, None)

                if state.killed:
                    raise _RunKilledSignal()

                if result.get("status") == "done":
                    clean_out = result.get("output")
                    if not isinstance(clean_out, dict):
                        clean_out = {"value": clean_out} if clean_out is not None else {}
                    update_step_run(
                        step_run_id,
                        status="done",
                        output=clean_out,
                        finished_at=int(time.time()),
                    )
                    self._emit_event(
                        state.run_id,
                        "step_update",
                        {
                            "step_run_id": step_run_id,
                            "node_id": node_id,
                            "node_type": capability_id,
                            "status": "done",
                            "assigned_client_id": client_id,
                            "output": clean_out,
                        },
                    )
                    return clean_out

                err_code = str(result.get("error_code") or "client_step_failed")
                err_detail = _mask_str(result.get("error") or "Client reported failure.")
                retryable = err_code not in _NON_RETRYABLE_ERROR_CODES
                raise _StepExecutionError(err_detail, code=err_code, retryable=retryable)

            except (asyncio.CancelledError, _RunKilledSignal):
                raise
            except _StepExecutionError as exc:
                last_err = exc
                if (
                    not exc.retryable
                    or attempt >= effective_max_attempts
                    or (eff_risk == "high" and not is_idempotent)
                ):
                    raise
                await asyncio.sleep(backoff_sec)

        assert last_err is not None
        raise last_err

    # ------------------------------------------------------------------
    # Client Callback Handlers
    # ------------------------------------------------------------------

    def _verify_step_lease(
        self,
        *,
        client_id: str,
        step_run_id: str,
        lease_token: str,
    ) -> Dict[str, Any]:
        lease = verify_task_lease(lease_token, expected_client_id=client_id)
        if not hmac.compare_digest(str(lease.get("step_run_id") or ""), str(step_run_id)):
            raise LeaseSecurityError(
                "Task lease step_run_id does not match requested step.",
                code="lease_step_mismatch",
                status_code=403,
            )
        return lease

    async def handle_client_ack(
        self,
        client_id: str,
        step_run_id: str,
        lease_token: str,
        *,
        status: str = "accepted",
        reason: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Verify and atomically consume a single-use task lease (or handle paused nack)."""
        lease = self._verify_step_lease(
            client_id=client_id,
            step_run_id=step_run_id,
            lease_token=lease_token,
        )
        norm_status = str(status or "accepted").strip().lower()
        if norm_status in ("paused", "rejected", "nack"):
            jti = str(lease["jti"])
            run_id = str(lease["run_id"])
            project_id = str(lease["project_id"])
            now = int(time.time())
            is_paused = norm_status == "paused"
            err_code = "client_paused" if is_paused else "client_rejected"
            default_msg = (
                "Client runner is paused and declined execution."
                if is_paused
                else "Client runner declined task execution."
            )
            clean_reason = _mask_str(reason or default_msg, max_len=_MAX_ERROR_DETAIL_CHARS)

            if is_paused:
                hub = get_client_hub()
                cur_active_jobs = 0
                try:
                    cur_client = hub._clients.get(client_id)
                    if cur_client is not None:
                        cur_active_jobs = int(cur_client.active_jobs)
                except Exception:
                    cur_active_jobs = 0
                hub.record_heartbeat(
                    client_id,
                    active_jobs=cur_active_jobs,
                    paused=True,
                    client_ip=client_ip,
                )

            _revoke_single_lease(jti)
            step_row = update_step_run(
                step_run_id,
                status="failed",
                assigned_client_id=client_id,
                error_code=err_code,
                error_detail=clean_reason,
                finished_at=now,
            )

            woke_future = False
            with self._lock:
                state = self._runs.get(run_id)
                if state is not None and not state.killed:
                    fut = state.step_futures.get(step_run_id)
                    if fut is not None and not fut.done():
                        result_payload = {
                            "status": "failed",
                            "output": {},
                            "error": clean_reason,
                            "error_code": err_code,
                        }
                        try:
                            running_loop = asyncio.get_running_loop()
                        except RuntimeError:
                            running_loop = None
                        if running_loop is state.loop:
                            fut.set_result(result_payload)
                        elif not state.loop.is_closed():
                            state.loop.call_soon_threadsafe(
                                lambda f=fut, p=result_payload: (not f.done()) and f.set_result(p)
                            )
                        woke_future = True

            if not woke_future:
                self._emit_event(
                    run_id,
                    "step_update",
                    {
                        "step_run_id": step_run_id,
                        "node_id": step_row["node_id"],
                        "node_type": step_row["node_type"],
                        "status": "failed",
                        "assigned_client_id": client_id,
                        "error_code": err_code,
                        "error_detail": clean_reason,
                        "jti": jti,
                    },
                )
                await asyncio.to_thread(
                    _maybe_report_recurring_step_failure,
                    project_id=project_id,
                    workflow_id="",
                    run_id=run_id,
                    node_id=str(step_row.get("node_id") or ""),
                    capability_id=str(step_row.get("node_type") or ""),
                    status="failed",
                    error_code=err_code,
                    error_detail=clean_reason,
                )

            append_audit_log(
                event_type="task.paused_nack" if is_paused else "task.rejected_nack",
                outcome="denied",
                project_id=project_id,
                client_id=client_id,
                run_id=run_id,
                step_run_id=step_run_id,
                lease_jti=jti,
                details={"status": norm_status, "error_code": err_code, "reason": clean_reason},
            )
            return {
                "ok": True,
                "run_id": run_id,
                "step_run_id": step_run_id,
                "status": "paused" if is_paused else "rejected",
                "error_code": err_code,
                "jti": jti,
            }

        # Single-use DB CAS: exactly 1 caller succeeds; concurrent replays raise 403.
        consumed = consume_task_lease_atomic(lease["jti"], client_id=client_id)
        run_id = str(consumed.get("run_id") or lease["run_id"])
        now = int(time.time())

        step_row = update_step_run(
            step_run_id,
            status="running",
            assigned_client_id=client_id,
            started_at=now,
        )
        self._emit_event(
            run_id,
            "step_update",
            {
                "step_run_id": step_run_id,
                "node_id": step_row["node_id"],
                "node_type": step_row["node_type"],
                "status": "running",
                "assigned_client_id": client_id,
                "jti": consumed["jti"],
            },
        )
        append_audit_log(
            event_type="task.acked",
            outcome="ok",
            project_id=str(consumed.get("project_id") or lease["project_id"]),
            client_id=client_id,
            run_id=run_id,
            step_run_id=step_run_id,
            lease_jti=consumed["jti"],
        )
        return {
            "ok": True,
            "run_id": run_id,
            "step_run_id": step_run_id,
            "status": "running",
            "jti": consumed["jti"],
        }

    async def handle_client_log(
        self,
        client_id: str,
        step_run_id: str,
        lease_token: str,
        message: str,
        level: str = "info",
    ) -> Dict[str, Any]:
        """Verify active lease, DLP-mask log message, persist tail, and emit SSE ``step_log``."""
        lease = self._verify_step_lease(
            client_id=client_id,
            step_run_id=step_run_id,
            lease_token=lease_token,
        )
        run_id = str(lease["run_id"])
        clean_level = str(level or "info").strip().lower()
        if clean_level not in ("debug", "info", "warn", "warning", "error"):
            clean_level = "info"
        clean_msg = _mask_str(message, max_len=_MAX_LOG_MESSAGE_CHARS)
        now = int(time.time())
        log_entry = {
            "ts": now,
            "level": clean_level,
            "message": clean_msg,
            "client_id": client_id,
        }
        step_row = update_step_run(step_run_id, append_log=log_entry)
        self._emit_event(
            run_id,
            "step_log",
            {
                "step_run_id": step_run_id,
                "node_id": step_row["node_id"],
                "level": clean_level,
                "message": clean_msg,
                "client_id": client_id,
                "ts": now,
            },
        )
        return {
            "ok": True,
            "run_id": run_id,
            "step_run_id": step_run_id,
            "level": clean_level,
            "message": clean_msg,
        }

    async def handle_client_artifact(
        self,
        client_id: str,
        step_run_id: str,
        lease_token: str,
        filename: str,
        data: bytes,
        content_type: str,
    ) -> Dict[str, Any]:
        """Verify active lease, jail & validate artifact via ``store_artifact``, emit SSE."""
        lease = self._verify_step_lease(
            client_id=client_id,
            step_run_id=step_run_id,
            lease_token=lease_token,
        )
        run_id = str(lease["run_id"])
        project_id = str(lease["project_id"])
        meta = store_artifact(
            project_id=project_id,
            run_id=run_id,
            step_run_id=step_run_id,
            filename=filename,
            data=data,
            content_type=content_type,
        )
        step_row = update_step_run(step_run_id, append_artifact=meta)
        self._emit_event(
            run_id,
            "artifact_uploaded",
            {
                "step_run_id": step_run_id,
                "node_id": step_row["node_id"],
                "client_id": client_id,
                "artifact": meta,
                "artifact_id": meta["artifact_id"],
            },
        )
        append_audit_log(
            event_type="task.artifact_uploaded",
            outcome="ok",
            project_id=project_id,
            client_id=client_id,
            run_id=run_id,
            step_run_id=step_run_id,
            lease_jti=lease["jti"],
            payload_for_hash=data,
            details={
                "artifact_id": meta["artifact_id"],
                "filename": meta["filename"],
                "content_type": meta["content_type"],
                "size_bytes": meta["size_bytes"],
            },
        )
        return meta

    async def handle_client_complete(
        self,
        client_id: str,
        step_run_id: str,
        lease_token: str,
        status: str,
        output: Any = None,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Verify lease, sanitize inbound payload (INV-WF-11), close lease, wake DAG Future."""
        lease = self._verify_step_lease(
            client_id=client_id,
            step_run_id=step_run_id,
            lease_token=lease_token,
        )
        jti = str(lease["jti"])
        run_id = str(lease["run_id"])
        project_id = str(lease["project_id"])

        # Atomically finalize lease so concurrent kill or duplicate complete fails closed.
        _complete_lease_atomic(jti, client_id=client_id)

        raw_status = str(status or "").strip().lower()
        norm_status = "done" if raw_status in ("done", "ok", "succeeded", "completed", "success") else "failed"

        sanitized_out = _sanitize_inbound_value(output) if output is not None else {}
        if not isinstance(sanitized_out, dict):
            sanitized_out = {"value": sanitized_out}
        sanitized_err = _mask_str(error) if error is not None else None
        err_code = None if norm_status == "done" else "client_step_failed"
        if isinstance(sanitized_out.get("error_code"), str) and norm_status != "done":
            err_code = sanitized_out["error_code"][:128]

        now = int(time.time())
        step_row = update_step_run(
            step_run_id,
            status=norm_status,
            output=sanitized_out if norm_status == "done" else None,
            error_code=err_code,
            error_detail=sanitized_err,
            finished_at=now,
        )

        # Wake awaiting DAG Future immediately if still waiting.
        woke_future = False
        with self._lock:
            state = self._runs.get(run_id)
            if state is not None and not state.killed:
                fut = state.step_futures.get(step_run_id)
                if fut is not None and not fut.done():
                    result_payload = {
                        "status": norm_status,
                        "output": sanitized_out,
                        "error": sanitized_err,
                        "error_code": err_code,
                    }
                    try:
                        running_loop = asyncio.get_running_loop()
                    except RuntimeError:
                        running_loop = None
                    if running_loop is state.loop:
                        fut.set_result(result_payload)
                    elif not state.loop.is_closed():
                        state.loop.call_soon_threadsafe(
                            lambda f=fut, p=result_payload: (not f.done()) and f.set_result(p)
                        )
                    woke_future = True

        if not woke_future:
            self._emit_event(
                run_id,
                "step_update",
                {
                    "step_run_id": step_run_id,
                    "node_id": step_row["node_id"],
                    "node_type": step_row["node_type"],
                    "status": norm_status,
                    "assigned_client_id": client_id,
                    "output": sanitized_out if norm_status == "done" else None,
                    "error_code": err_code,
                    "error_detail": sanitized_err,
                },
            )
            if norm_status == "failed":
                await asyncio.to_thread(
                    _maybe_report_recurring_step_failure,
                    project_id=project_id,
                    workflow_id="",
                    run_id=run_id,
                    node_id=str(step_row.get("node_id") or ""),
                    capability_id=str(step_row.get("node_type") or ""),
                    status=norm_status,
                    error_code=err_code,
                    error_detail=sanitized_err,
                )

        append_audit_log(
            event_type="task.completed" if norm_status == "done" else "task.failed",
            outcome="ok" if norm_status == "done" else "failed",
            project_id=project_id,
            client_id=client_id,
            run_id=run_id,
            step_run_id=step_run_id,
            lease_jti=jti,
            payload_for_hash=sanitized_out,
            details={"status": norm_status, "error_code": err_code},
        )
        return {
            "ok": True,
            "run_id": run_id,
            "step_run_id": step_run_id,
            "status": norm_status,
            "output": sanitized_out,
            "error": sanitized_err,
        }

    # ------------------------------------------------------------------
    # Approval Decision Notification & Restart-Safe Resume
    # ------------------------------------------------------------------

    async def notify_approval_decided(
        self,
        approval_id: str,
        approval_record: Mapping[str, Any],
    ) -> bool:
        """Wake a suspended DAG approval waiter (or re-hydrate run after server restart)."""
        run_id = str(approval_record.get("run_id") or "")
        step_run_id = str(approval_record.get("step_run_id") or "")
        decision_status = str(approval_record.get("status") or "")

        woke = False
        with self._lock:
            mapped_run_id = run_id or self._approval_to_run.get(approval_id, "")
            state = self._runs.get(mapped_run_id) if mapped_run_id else None
            if state is not None:
                waiter = state.approval_waiters.get(approval_id)
                if waiter is not None:
                    waiter.decision = dict(approval_record)
                    try:
                        running_loop = asyncio.get_running_loop()
                    except RuntimeError:
                        running_loop = None
                    if running_loop is state.loop:
                        waiter.event.set()
                    elif not state.loop.is_closed():
                        state.loop.call_soon_threadsafe(waiter.event.set)
                    woke = True

        if mapped_run_id:
            self._emit_event(
                mapped_run_id,
                "approval_decided",
                {
                    "approval_id": approval_id,
                    "step_run_id": step_run_id,
                    "status": decision_status,
                    "decided_by": approval_record.get("decided_by"),
                    "decision_note": approval_record.get("decision_note") or "",
                },
            )

        if not woke and mapped_run_id:
            # Handle approval decided after server restart (no live asyncio waiter).
            await self._resume_after_restart(approval_record)
        return woke

    async def decide_approval(
        self,
        approval_id: str,
        *,
        decision: str,
        decided_by: str,
        decided_role: str = "admin",
        comment: str = "",
        project_id: Optional[str] = None,
        require_two_person: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Persist approval decision and wake/resume the suspended workflow run."""
        existing = get_approval(approval_id, project_id=project_id)
        req_summary = existing.get("request_summary") or {}
        base_two_person = (
            _get_effective_two_person_flag()
            if require_two_person is None
            else bool(require_two_person)
        )
        eff_two_person = bool(base_two_person or req_summary.get("require_two_person"))
        record = store_decide_approval(
            approval_id,
            decision=decision,
            decided_by=decided_by,
            decided_role=decided_role,
            comment=comment,
            project_id=project_id,
            require_two_person=eff_two_person,
        )
        await self.notify_approval_decided(approval_id, record)
        return record

    async def _resume_after_restart(self, approval_record: Mapping[str, Any]) -> None:
        run_id = str(approval_record.get("run_id") or "")
        step_run_id = str(approval_record.get("step_run_id") or "")
        status = str(approval_record.get("status") or "")
        try:
            run_row = get_run(run_id, include_steps=True)
        except WorkflowStoreError:
            return
        if run_row.get("status") != "waiting_approval":
            return

        if status != "approved":
            note = _mask_str(approval_record.get("decision_note") or f"Approval {status}")
            err_code = "approval_expired" if status == "expired" else "approval_rejected"
            updated_step = update_step_run(
                step_run_id,
                status="failed",
                error_code=err_code,
                error_detail=note,
                finished_at=int(time.time()),
            )
            update_run_status(
                run_id,
                "failed",
                error_code=err_code,
                error_detail=note,
                finished_at=int(time.time()),
            )
            await asyncio.to_thread(
                _maybe_report_recurring_step_failure,
                project_id=str(run_row.get("project_id") or ""),
                workflow_id=str(run_row.get("workflow_id") or ""),
                run_id=run_id,
                node_id=str(updated_step.get("node_id") or ""),
                capability_id=str(updated_step.get("node_type") or ""),
                status="failed",
                error_code=err_code,
                error_detail=note,
            )
            return

        # Re-hydrate remaining DAG from immutable version row.
        ver = get_workflow_version(
            run_row["workflow_id"],
            int(run_row["version_num"]),
            run_row["project_id"],
        )
        dag = ver.get("dag") or {}
        steps = run_row.get("steps") or []
        step_run_by_node = {s["node_id"]: s["step_run_id"] for s in steps}
        node_states: Dict[str, str] = {}
        context_steps: Dict[str, Any] = {}
        approved_step_ids: Set[str] = {step_run_id}

        nodes_by_id = {_node_id_of(n): n for n in (dag.get("nodes") or []) if isinstance(n, dict)}
        for s in steps:
            nid = s["node_id"]
            st = s["status"]
            if s["step_run_id"] == step_run_id and _node_type_of(nodes_by_id.get(nid, {})) == "approval":
                out = {
                    "approval_id": approval_record["approval_id"],
                    "decision": "approved",
                    "decided_by": approval_record.get("decided_by"),
                    "decision_note": approval_record.get("decision_note") or "",
                }
                update_step_run(step_run_id, status="done", output=out, finished_at=int(time.time()))
                node_states[nid] = "done"
                context_steps[nid] = {"status": "done", "output": out}
            elif st in ("done", "skipped"):
                node_states[nid] = st
                context_steps[nid] = {"status": st, "output": s.get("output")}
            else:
                node_states[nid] = "pending"

        edges = [e for e in (dag.get("edges") or []) if isinstance(e, dict)]
        edge_states: Dict[int, str] = {}
        for idx, edge in enumerate(edges):
            src = _edge_src(edge)
            src_st = node_states.get(src, "pending")
            if src_st == "done":
                edge_states[idx] = "active"
            elif src_st == "skipped":
                edge_states[idx] = "skipped"
            else:
                edge_states[idx] = "pending"

        initial_context = {
            "trigger": {"input": copy.deepcopy(run_row.get("trigger_input") or {})},
            "steps": context_steps,
            "meta": {
                "run_id": run_id,
                "project_id": run_row["project_id"],
                "workflow_id": run_row["workflow_id"],
                "actor": run_row.get("triggered_by") or "",
            },
        }
        wf_name = ""
        try:
            wf_meta = fetchone(
                "SELECT name FROM workflow_definitions WHERE workflow_id = ? AND project_id = ?",
                (run_row["workflow_id"], run_row["project_id"]),
            )
            wf_name = str((wf_meta or {}).get("name") or "")
        except Exception:
            wf_name = ""
        loop = asyncio.get_running_loop()
        state = _RunState(
            run_id=run_id,
            project_id=run_row["project_id"],
            workflow_id=run_row["workflow_id"],
            version_id=run_row["version_id"],
            version_num=int(run_row["version_num"]),
            loop=loop,
            step_run_by_node=step_run_by_node,
            approved_step_runs=approved_step_ids,
            actor_ctx={
                "project_id": run_row["project_id"],
                "workflow_id": run_row["workflow_id"],
                "run_id": run_id,
                "actor_username": run_row.get("triggered_by") or "workflow_system",
                "actor_role": run_row.get("triggered_role") or "reader",
                "actor_persona": run_row.get("triggered_role") or "reader",
            },
            workflow_name=wf_name,
        )
        with self._lock:
            self._runs[run_id] = state

        state.task = loop.create_task(
            self._execute_dag_run(
                state,
                dag=copy.deepcopy(dag),
                trigger_input=copy.deepcopy(run_row.get("trigger_input") or {}),
                initial_context=initial_context,
                initial_node_states=node_states,
                initial_edge_states=edge_states,
            ),
            name=f"wf-resume-{run_id}",
        )

    # ------------------------------------------------------------------
    # Kill Switch (< 2s, INV-WF-09)
    # ------------------------------------------------------------------

    async def kill_run(
        self,
        run_id: str,
        project_id: str,
        *,
        actor_username: str,
        actor_role: str,
        reason: str = "killed_by_operator",
    ) -> Dict[str, Any]:
        """Immediately revoke leases, send ``control.kill``, cancel task, and mark killed."""
        run_row = get_run(run_id, project_id=project_id, include_steps=True)
        clean_reason = _mask_str(reason or "killed_by_operator", max_len=512)
        now = int(time.time())

        # 1. Mark state killed & collect active clients/futures/waiters
        targets: Dict[Tuple[str, str], Optional[str]] = {}
        task_to_cancel: Optional[asyncio.Task[Any]] = None
        with self._lock:
            state = self._runs.get(run_id)
            if state is not None:
                state.killed = True
                task_to_cancel = state.task
                for s_id, (c_id, jti) in list(state.active_step_clients.items()):
                    targets[(c_id, s_id)] = jti
                for fut in list(state.step_futures.values()):
                    if not fut.done():
                        try:
                            state.loop.call_soon_threadsafe(fut.cancel)
                        except RuntimeError:
                            pass
                for waiter in list(state.approval_waiters.values()):
                    waiter.decision = {"status": "expired", "decision_note": clean_reason}
                    try:
                        state.loop.call_soon_threadsafe(waiter.event.set)
                    except RuntimeError:
                        pass

        # Include DB-persisted leased/running steps so restarts/races still receive control.kill
        for step in run_row.get("steps") or []:
            if step.get("status") in ("leased", "running") and step.get("assigned_client_id"):
                key = (str(step["assigned_client_id"]), str(step["step_run_id"]))
                targets.setdefault(key, None)

        # 2. Revoke all issued & consumed leases for this run atomically
        revoked_leases = revoke_leases_for_run(run_id, include_consumed=True)

        # 3. Push immediate control.kill signals concurrently (< 1s budget)
        hub = get_client_hub()
        kill_signals_sent = 0
        if targets:
            coros = [
                hub.send_kill_signal(
                    c_id,
                    run_id=run_id,
                    step_run_id=s_id,
                    jti=jti,
                    reason=clean_reason,
                )
                for (c_id, s_id), jti in targets.items()
            ]
            try:
                results = await asyncio.wait_for(
                    asyncio.gather(*coros, return_exceptions=True),
                    timeout=1.0,
                )
                kill_signals_sent = sum(1 for r in results if r is True)
            except asyncio.TimeoutError:
                logger.warning("kill_run(%s): some control.kill signals timed out", run_id)

        # 4. Cancel background DAG task cleanly
        if task_to_cancel is not None and not task_to_cancel.done():
            task_to_cancel.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(task_to_cancel, return_exceptions=True), timeout=0.5)
            except asyncio.TimeoutError:
                pass

        # 5. Expire any pending approvals for this run
        pending_approvals = fetchall(
            "SELECT approval_id FROM workflow_approvals WHERE run_id = ? AND status = 'pending'",
            (run_id,),
        )
        for apr in pending_approvals:
            expire_approval(str(apr["approval_id"]), reason=clean_reason)

        # 6. Mark non-terminal steps & run as killed
        for step in run_row.get("steps") or []:
            if step.get("status") not in ("done", "failed", "skipped", "cancelled", "killed"):
                update_step_run(
                    step["step_run_id"],
                    status="killed",
                    error_code="killed",
                    error_detail=clean_reason,
                    finished_at=now,
                )
                self._emit_event(
                    run_id,
                    "step_update",
                    {
                        "step_run_id": step["step_run_id"],
                        "node_id": step["node_id"],
                        "node_type": step["node_type"],
                        "status": "killed",
                        "error_code": "killed",
                    },
                )

        updated_run = update_run_status(
            run_id,
            "killed",
            error_code="killed",
            error_detail=clean_reason,
            kill_requested_at=now,
            kill_requested_by=actor_username,
            finished_at=now,
        )
        updated_run["steps"] = list_step_runs(run_id)
        updated_run["revoked_leases"] = revoked_leases
        updated_run["kill_signals_sent"] = kill_signals_sent

        # 7. Emit terminal SSE run_killed & audit
        self._emit_event(
            run_id,
            "run_killed",
            {
                "status": "killed",
                "killed_by": actor_username,
                "reason": clean_reason,
                "revoked_leases": revoked_leases,
                "kill_signals_sent": kill_signals_sent,
                "finished_at": now,
            },
        )
        append_audit_log(
            event_type="run.killed",
            outcome="ok",
            project_id=project_id,
            actor_username=actor_username,
            actor_role=actor_role,
            workflow_id=run_row["workflow_id"],
            run_id=run_id,
            details={
                "reason": clean_reason,
                "revoked_leases": revoked_leases,
                "kill_signals_sent": kill_signals_sent,
            },
        )
        return updated_run

    # ------------------------------------------------------------------
    # Startup Crash Recovery
    # ------------------------------------------------------------------

    def recover_stale_runs(self) -> int:
        """Fail leftover active runs from a crashed server while preserving ``waiting_approval``."""
        now = int(time.time())
        active_rows = fetchall(
            "SELECT run_id, project_id, workflow_id, status FROM workflow_runs "
            "WHERE status IN ('queued', 'running', 'waiting_approval')"
        )
        if not active_rows:
            return 0

        recovered = 0
        for row in active_rows:
            run_id = str(row["run_id"])
            project_id = str(row["project_id"])
            workflow_id = str(row["workflow_id"])
            status = str(row["status"])

            # Never disturb actively running in-process runs if called after startup.
            with self._lock:
                st = self._runs.get(run_id)
                if st is not None and st.task is not None and not st.task.done():
                    continue

            if status == "waiting_approval":
                # Preserve waiting_approval runs unless their pending approval has expired.
                pending_aprs = fetchall(
                    "SELECT approval_id, step_run_id, expires_at FROM workflow_approvals "
                    "WHERE run_id = ? AND status = 'pending'",
                    (run_id,),
                )
                expired_any = False
                still_valid = False
                for apr in pending_aprs:
                    if int(apr.get("expires_at") or 0) <= now:
                        expire_approval(str(apr["approval_id"]), reason="approval_expired")
                        expired_any = True
                    else:
                        still_valid = True
                if still_valid:
                    continue
                if expired_any:
                    revoke_leases_for_run(run_id, include_consumed=True)
                    steps = list_step_runs(run_id)
                    for step in steps:
                        if step.get("status") in ("pending", "waiting_approval", "leased", "running"):
                            update_step_run(
                                step["step_run_id"],
                                status="failed",
                                error_code="approval_expired",
                                error_detail="Pending approval expired while server was offline.",
                                finished_at=now,
                            )
                    update_run_status(
                        run_id,
                        "failed",
                        error_code="approval_expired",
                        error_detail="Pending approval expired while server was offline.",
                        finished_at=now,
                    )
                    recovered += 1
                continue

            # queued / running (including any leased/running steps) -> fail cleanly.
            revoked = revoke_leases_for_run(run_id, include_consumed=True)
            steps = list_step_runs(run_id)
            for step in steps:
                if step.get("status") in ("pending", "leased", "running"):
                    update_step_run(
                        step["step_run_id"],
                        status="failed",
                        error_code="interrupted_by_server_restart",
                        error_detail="Interrupted by server restart.",
                        finished_at=now,
                    )
            update_run_status(
                run_id,
                "failed",
                error_code="interrupted_by_server_restart",
                error_detail="Interrupted by server restart.",
                finished_at=now,
            )
            append_audit_log(
                event_type="run.recovered_stale",
                outcome="failed",
                project_id=project_id,
                workflow_id=workflow_id,
                run_id=run_id,
                details={
                    "previous_status": status,
                    "revoked_leases": revoked,
                    "error_code": "interrupted_by_server_restart",
                },
            )
            recovered += 1

        return recovered


# ---------------------------------------------------------------------------
# Singleton Accessors
# ---------------------------------------------------------------------------

_ENGINE_LOCK = threading.Lock()
_WORKFLOW_ENGINE: Optional[WorkflowEngine] = None


def get_workflow_engine() -> WorkflowEngine:
    """Return the process-wide ``WorkflowEngine`` singleton."""
    global _WORKFLOW_ENGINE
    if _WORKFLOW_ENGINE is None:
        with _ENGINE_LOCK:
            if _WORKFLOW_ENGINE is None:
                _WORKFLOW_ENGINE = WorkflowEngine()
    return _WORKFLOW_ENGINE


def recover_stale_runs() -> int:
    """Convenience module-level wrapper for server startup recovery."""
    return get_workflow_engine().recover_stale_runs()


__all__ = [
    "WorkflowEngine",
    "get_workflow_engine",
    "recover_stale_runs",
]
