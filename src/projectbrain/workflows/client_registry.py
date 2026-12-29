# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Client runner registry, approval governance, live WebSocket/Long-Poll hub & Kill Switch.

Implements Phase 2 client runner management for Project-Brain Dynamic Workflows:
- Single-use enrollment token consumption and ``pb_cli_*`` bearer token minting
  (stores only SHA-256 hash + 10-char prefix; plaintext returned once on register).
- Strict Draft 2020-12 capability descriptor validation (rejects remote ``$ref``,
  invalid schemas, and ``server.*`` spoofing).
- Admin/PM governance (``approve_client``, ``update_client_policy``, ``revoke_client``)
  with ``validate_pm_target_scope(..., strict_subset=True)`` and anti-SSRF URL prefix
  allowlist validation (``INV-WF-05``, ``INV-WF-06``, ``INV-WF-08``).
- Kill Switch ``< 2s`` revocation (``INV-WF-09``): updates DB to ``revoked``,
  revokes active/consumed task leases, pushes immediate ``control.revoke`` and
  ``control.kill`` over active WS and closes cleanly within ``< 200ms``, clears
  queued Long-Poll tasks, and appends immutable audit records (``INV-WF-11``).
- Live outbound hub (``ClientConnectionHub`` / ``get_client_hub()``) supporting
  WebSocket dispatch with automatic bounded HTTP Long-Poll queue fallback,
  heartbeat/pause tracking, load-aware client selection, and merged Workflow Studio
  capability catalog.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from ..core.config import env, pb_getenv
from ..gateway.db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from ..gateway.presets import PolicyViolation, validate_pm_target_scope
from .lease import (
    LeaseSecurityError,
    append_audit_log,
    check_client_ip_allowed,
    consume_enrollment_token,
    mint_client_token,
    revoke_leases_for_client,
    validate_url_prefix_allowlist,
    verify_client_token,
)
from .schema import (
    VALID_RISK_LEVELS,
    WorkflowSchemaError,
    get_builtin_node_catalog,
    validate_capability_descriptor,
)

logger = logging.getLogger("projectbrain.workflows.client_registry")

# ---------------------------------------------------------------------------
# Public Constants
# ---------------------------------------------------------------------------

CLIENT_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{3,64}$")
PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
TAG_RE = re.compile(r"^[a-zA-Z0-9._-]{1,32}$")

VALID_CLIENT_STATUSES: frozenset[str] = frozenset(
    {"pending_approval", "approved", "disabled", "revoked"}
)
VALID_CONNECTION_STATES: frozenset[str] = frozenset({"online", "offline", "paused"})
VALID_TRANSPORTS: frozenset[str] = frozenset({"ws", "long_poll"})
VALID_OS_NAMES: frozenset[str] = frozenset({"windows", "linux", "macos"})
_OS_ALIASES: Dict[str, str] = {
    "win": "windows",
    "win32": "windows",
    "windows": "windows",
    "linux": "linux",
    "darwin": "macos",
    "mac": "macos",
    "macos": "macos",
    "osx": "macos",
}
_RISK_ORDER: Dict[str, int] = {"low": 1, "medium": 2, "high": 3}

HEARTBEAT_ONLINE_WINDOW_SEC: int = 60
DEFAULT_MAX_CONCURRENCY: int = 4
MAX_CONCURRENCY_LIMIT: int = 64
MAX_LONG_POLL_QUEUE_SIZE: int = 128
MAX_CAPABILITIES_PER_CLIENT: int = 128
MAX_TAGS_PER_CLIENT: int = 32
_DEFAULT_ALLOWED_CLIENT_CIDRS: str = "192.168.80.0/24,127.0.0.1/32"

_CLIENT_SELECT_COLS = (
    "client_id, display_name, hostname, os_name, runner_version, "
    "token_hash, token_prefix, status, connection_state, transport, "
    "allowed_projects_json, allowed_url_prefixes_json, owner_username, "
    "approved_by, approved_at, revoked_by, revoked_at, revoked_reason, "
    "last_ip, last_heartbeat_at, created_at, updated_at"
)

_CAP_SELECT_COLS = (
    "id, client_id, capability_id, version, display_name, category, "
    "platform_tags_json, risk_level, admin_risk_override, "
    "requires_approval_default, max_duration_sec, input_schema_json, "
    "output_schema_json, enabled, updated_at"
)


# ---------------------------------------------------------------------------
# Exception
# ---------------------------------------------------------------------------


class ClientRegistryError(ValueError):
    """Structured error for client registration, governance, auth, and routing."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "client_registry_error",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = int(status_code)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get_allowed_client_cidrs() -> str:
    raw = pb_getenv("PB_WF_ALLOWED_CLIENT_CIDRS")
    if raw is not None and str(raw).strip():
        return str(raw).strip()
    return str(getattr(env, "wf_allowed_client_cidrs", _DEFAULT_ALLOWED_CLIENT_CIDRS) or _DEFAULT_ALLOWED_CLIENT_CIDRS)


def _validate_client_id(client_id: Any) -> str:
    if not isinstance(client_id, str) or not CLIENT_ID_RE.fullmatch(client_id):
        raise ClientRegistryError(
            "Invalid client_id; must match ^[a-zA-Z0-9._-]{3,64}$.",
            code="invalid_client_id",
            status_code=400,
        )
    return client_id


def _normalize_os_name(os_name: Any) -> str:
    if os_name is None or (isinstance(os_name, str) and not os_name.strip()):
        return "windows"
    if not isinstance(os_name, str):
        raise ClientRegistryError("os_name must be a string.", code="invalid_os_name", status_code=400)
    mapped = _OS_ALIASES.get(os_name.strip().lower())
    if mapped not in VALID_OS_NAMES:
        raise ClientRegistryError(
            f"Unsupported os_name {os_name!r}; expected one of {sorted(VALID_OS_NAMES)}.",
            code="invalid_os_name",
            status_code=400,
        )
    return mapped


def _normalize_transport(transport: Any) -> str:
    if transport is None or (isinstance(transport, str) and not transport.strip()):
        return "ws"
    if not isinstance(transport, str):
        raise ClientRegistryError("transport must be a string.", code="invalid_transport", status_code=400)
    cleaned = transport.strip().lower()
    if cleaned not in VALID_TRANSPORTS:
        raise ClientRegistryError(
            f"Unsupported transport {transport!r}; expected 'ws' or 'long_poll'.",
            code="invalid_transport",
            status_code=400,
        )
    return cleaned


def _normalize_max_concurrency(value: Any) -> int:
    if value is None:
        return DEFAULT_MAX_CONCURRENCY
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= MAX_CONCURRENCY_LIMIT):
        raise ClientRegistryError(
            f"max_concurrency must be an integer between 1 and {MAX_CONCURRENCY_LIMIT}.",
            code="invalid_max_concurrency",
            status_code=400,
        )
    return value


def _normalize_tags(tags: Sequence[str] | None) -> List[str]:
    if tags is None:
        return []
    if isinstance(tags, (str, bytes)) or not isinstance(tags, Sequence):
        raise ClientRegistryError("tags must be a list of strings.", code="invalid_tags", status_code=400)
    if len(tags) > MAX_TAGS_PER_CLIENT:
        raise ClientRegistryError(
            f"At most {MAX_TAGS_PER_CLIENT} client tags are permitted.",
            code="invalid_tags",
            status_code=400,
        )
    out: List[str] = []
    seen: Set[str] = set()
    for item in tags:
        if not isinstance(item, str) or not TAG_RE.fullmatch(item.strip()):
            raise ClientRegistryError(
                f"Invalid tag {item!r}; must match {TAG_RE.pattern}.",
                code="invalid_tags",
                status_code=400,
            )
        norm = item.strip().lower()
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _normalize_project_list(projects: Sequence[str], *, require_non_empty: bool = True) -> List[str]:
    if isinstance(projects, (str, bytes)) or not isinstance(projects, Sequence):
        raise ClientRegistryError(
            "allowed_projects must be a list of explicit project IDs.",
            code="invalid_allowed_projects",
            status_code=400,
        )
    cleaned: List[str] = []
    seen: Set[str] = set()
    for proj in projects:
        if not isinstance(proj, str):
            raise ClientRegistryError(
                "Each project_id in allowed_projects must be a string.",
                code="invalid_allowed_projects",
                status_code=400,
            )
        p = proj.strip()
        if not p or p in ("*", "__none__"):
            raise ClientRegistryError(
                "allowed_projects must contain explicit project IDs without '*' or '__none__'.",
                code="invalid_allowed_projects",
                status_code=400,
            )
        if p not in seen:
            seen.add(p)
            cleaned.append(p)
    if require_non_empty and not cleaned:
        raise ClientRegistryError(
            "allowed_projects must contain at least one explicit project_id.",
            code="invalid_allowed_projects",
            status_code=400,
        )
    return cleaned


def _parse_json_list(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return list(raw)
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _parse_json_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _effective_risk_level(risk_level: str, admin_risk_override: Optional[str]) -> str:
    base = risk_level if risk_level in _RISK_ORDER else "medium"
    if admin_risk_override and admin_risk_override in _RISK_ORDER:
        # Admin/PM override cannot be downgraded by client re-registration.
        if _RISK_ORDER[admin_risk_override] >= _RISK_ORDER[base]:
            return admin_risk_override
        return base
    return base


def _validate_capabilities_batch(capabilities: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    if isinstance(capabilities, (str, bytes, Mapping)) or not isinstance(capabilities, Sequence):
        raise ClientRegistryError(
            "capabilities must be a list of capability descriptors.",
            code="invalid_capability",
            status_code=400,
        )
    if len(capabilities) > MAX_CAPABILITIES_PER_CLIENT:
        raise ClientRegistryError(
            f"At most {MAX_CAPABILITIES_PER_CLIENT} capabilities per client are permitted.",
            code="invalid_capability",
            status_code=400,
        )
    validated: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for raw_cap in capabilities:
        if not isinstance(raw_cap, Mapping):
            raise ClientRegistryError(
                "Each capability descriptor must be an object.",
                code="invalid_capability",
                status_code=400,
            )
        try:
            norm = validate_capability_descriptor(dict(raw_cap), allow_server_prefix=False)
        except WorkflowSchemaError as exc:
            raise ClientRegistryError(str(exc), code=exc.code, status_code=400) from exc
        cap_id = norm["capability_id"]
        if cap_id in seen_ids:
            raise ClientRegistryError(
                f"Duplicate capability_id '{cap_id}' in registration payload.",
                code="duplicate_capability",
                status_code=400,
            )
        seen_ids.add(cap_id)
        validated.append(norm)
    return validated


def _upsert_capabilities_in_txn(
    client_id: str,
    validated_caps: Sequence[Dict[str, Any]],
    now: int,
    *,
    disable_missing: bool = False,
) -> None:
    """Upsert validated capabilities inside an active ``atomic_txn()``."""
    incoming_ids: Set[str] = set()
    for cap in validated_caps:
        cap_id = cap["capability_id"]
        incoming_ids.add(cap_id)
        pk = f"{client_id}::{cap_id}"
        existing = fetchone(
            "SELECT id, admin_risk_override, enabled, requires_approval_default "
            "FROM workflow_client_capabilities WHERE id = ?",
            (pk,),
        )
        admin_override = existing.get("admin_risk_override") if existing else None
        eff_risk = _effective_risk_level(cap["risk_level"], admin_override)
        req_approval = 1 if (eff_risk == "high" or cap["requires_approval"]) else 0
        enabled_val = int(existing["enabled"]) if existing and existing.get("enabled") is not None else 1

        tags_json = json.dumps(cap.get("platform_tags", []), separators=(",", ":"))
        in_schema_json = json.dumps(cap["input_schema"], separators=(",", ":"))
        out_schema_json = json.dumps(cap["output_schema"], separators=(",", ":"))

        if existing:
            execute_rowcount(
                "UPDATE workflow_client_capabilities "
                "SET version = ?, display_name = ?, category = ?, platform_tags_json = ?, "
                "risk_level = ?, requires_approval_default = ?, max_duration_sec = ?, "
                "input_schema_json = ?, output_schema_json = ?, enabled = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    cap["version"],
                    cap["display_name"],
                    cap["category"],
                    tags_json,
                    cap["risk_level"],
                    req_approval,
                    int(cap["max_duration_sec"]),
                    in_schema_json,
                    out_schema_json,
                    enabled_val,
                    now,
                    pk,
                ),
            )
        else:
            execute_rowcount(
                "INSERT INTO workflow_client_capabilities ("
                "id, client_id, capability_id, version, display_name, category, "
                "platform_tags_json, risk_level, admin_risk_override, "
                "requires_approval_default, max_duration_sec, input_schema_json, "
                "output_schema_json, enabled, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pk,
                    client_id,
                    cap_id,
                    cap["version"],
                    cap["display_name"],
                    cap["category"],
                    tags_json,
                    cap["risk_level"],
                    None,
                    req_approval,
                    int(cap["max_duration_sec"]),
                    in_schema_json,
                    out_schema_json,
                    1,
                    now,
                ),
            )

    if disable_missing:
        existing_rows = fetchall(
            "SELECT id, capability_id FROM workflow_client_capabilities WHERE client_id = ? AND enabled = 1",
            (client_id,),
        )
        for erow in existing_rows:
            if erow["capability_id"] not in incoming_ids:
                execute_rowcount(
                    "UPDATE workflow_client_capabilities SET enabled = 0, updated_at = ? WHERE id = ?",
                    (now, erow["id"]),
                )


def _format_capability_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    admin_override = row.get("admin_risk_override")
    base_risk = str(row.get("risk_level") or "medium")
    eff_risk = _effective_risk_level(base_risk, admin_override)
    req_approval = bool(row.get("requires_approval_default")) or eff_risk == "high"
    return {
        "id": row["id"],
        "client_id": row["client_id"],
        "capability_id": row["capability_id"],
        "version": row.get("version") or "1.0.0",
        "title": row["display_name"],
        "display_name": row["display_name"],
        "category": row.get("category") or "custom",
        "node_type": "client_action",
        "platform_tags": _parse_json_list(row.get("platform_tags_json")),
        "risk_level": eff_risk,
        "declared_risk_level": base_risk,
        "admin_risk_override": admin_override,
        "requires_approval": req_approval,
        "requires_approval_default": req_approval,
        "max_duration_sec": int(row.get("max_duration_sec") or 180),
        "input_schema": _parse_json_dict(row.get("input_schema_json")),
        "output_schema": _parse_json_dict(row.get("output_schema_json")),
        "enabled": bool(row.get("enabled", 1)),
        "updated_at": row.get("updated_at"),
    }


def _fetch_client_capabilities(client_id: str) -> List[Dict[str, Any]]:
    rows = fetchall(
        f"SELECT {_CAP_SELECT_COLS} FROM workflow_client_capabilities "
        "WHERE client_id = ? ORDER BY capability_id ASC",
        (client_id,),
    )
    return [_format_capability_row(r) for r in rows]


async def _invoke_maybe_async(
    fn: Callable[..., Any],
    *args: Any,
    timeout: float = 0.15,
) -> bool:
    """Invoke a sync or async WS callback within ``timeout`` seconds."""
    try:
        res = fn(*args)
        if inspect.isawaitable(res):
            await asyncio.wait_for(res, timeout=timeout)
        return True
    except Exception as exc:
        logger.debug("WS callback invocation failed: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Live Outbound Connection Hub
# ---------------------------------------------------------------------------


@dataclass
class _ClientLiveState:
    client_id: str
    conn_id: Optional[str] = None
    send_fn: Optional[Callable[[Dict[str, Any]], Any]] = None
    close_fn: Optional[Callable[[], Any]] = None
    active_jobs: int = 0
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    paused: bool = False
    tags: List[str] = field(default_factory=list)
    last_heartbeat_at: Optional[int] = None
    task_queue: Deque[Dict[str, Any]] = field(default_factory=deque)
    control_queue: Deque[Dict[str, Any]] = field(default_factory=deque)
    waiters: List[Tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(default_factory=list)


class ClientConnectionHub:
    """Singleton in-process hub for live WebSocket & HTTP Long-Poll client runners."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._clients: Dict[str, _ClientLiveState] = {}

    def reset(self) -> None:
        """Clear all in-memory connection and queue state (used in tests/shutdown)."""
        with self._lock:
            for st in self._clients.values():
                self._notify_waiters_locked(st)
            self._clients.clear()

    def _get_or_create_state_locked(self, client_id: str) -> _ClientLiveState:
        st = self._clients.get(client_id)
        if st is None:
            st = _ClientLiveState(client_id=client_id)
            self._clients[client_id] = st
        return st

    @staticmethod
    def _notify_waiters_locked(state: _ClientLiveState) -> None:
        alive: List[Tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        for loop, ev in state.waiters:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(ev.set)
                alive.append((loop, ev))
            except RuntimeError:
                pass
        state.waiters = alive

    def _compute_live_snapshot(self, row: Mapping[str, Any], now: Optional[int] = None) -> Dict[str, Any]:
        ts_now = int(time.time()) if now is None else now
        client_id = str(row["client_id"])
        db_status = str(row.get("status") or "pending_approval")
        db_conn = str(row.get("connection_state") or "offline")
        db_hb = row.get("last_heartbeat_at")

        with self._lock:
            st = self._clients.get(client_id)
            has_ws = bool(st and st.send_fn is not None)
            active_jobs = st.active_jobs if st else 0
            max_conc = st.max_concurrency if st else DEFAULT_MAX_CONCURRENCY
            live_paused = st.paused if st else (db_conn == "paused")
            live_hb = st.last_heartbeat_at if (st and st.last_heartbeat_at is not None) else db_hb
            tags = list(st.tags) if st else []
            queued_tasks = len(st.task_queue) if st else 0

        if db_hb is not None and (live_hb is None or int(db_hb) > int(live_hb)):
            live_hb = int(db_hb)

        recent_hb = live_hb is not None and (ts_now - int(live_hb)) <= HEARTBEAT_ONLINE_WINDOW_SEC
        is_paused = (db_conn == "paused") or live_paused

        if db_status != "approved":
            eff_conn = "offline"
            is_online = False
        elif is_paused and (has_ws or recent_hb or db_conn == "paused"):
            eff_conn = "paused"
            is_online = False
        elif has_ws or (db_conn == "online" and recent_hb):
            eff_conn = "online"
            is_online = True
        else:
            eff_conn = "offline"
            is_online = False

        return {
            "has_ws": has_ws,
            "online": is_online,
            "connection_state": eff_conn,
            "paused": is_paused if db_status == "approved" else False,
            "active_jobs": active_jobs,
            "max_concurrency": max_conc,
            "tags": tags,
            "last_heartbeat_at": live_hb,
            "queued_tasks": queued_tasks,
        }

    def sanitize_client_row(
        self,
        row: Mapping[str, Any],
        *,
        capabilities: Optional[List[Dict[str, Any]]] = None,
        now: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Return a sanitized client dictionary (never exposes ``token_hash``)."""
        live = self._compute_live_snapshot(row, now=now)
        out: Dict[str, Any] = {
            "client_id": row["client_id"],
            "display_name": row["display_name"],
            "hostname": row.get("hostname") or "",
            "os_name": row.get("os_name") or "windows",
            "runner_version": row.get("runner_version") or "",
            "token_prefix": row.get("token_prefix") or "",
            "status": row.get("status") or "pending_approval",
            "connection_state": live["connection_state"],
            "online": live["online"],
            "paused": live["paused"],
            "transport": row.get("transport") or "ws",
            "allowed_projects": _parse_json_list(row.get("allowed_projects_json")),
            "allowed_url_prefixes": _parse_json_list(row.get("allowed_url_prefixes_json")),
            "owner_username": row.get("owner_username"),
            "approved_by": row.get("approved_by"),
            "approved_at": row.get("approved_at"),
            "revoked_by": row.get("revoked_by"),
            "revoked_at": row.get("revoked_at"),
            "revoked_reason": row.get("revoked_reason"),
            "last_ip": row.get("last_ip"),
            "last_heartbeat_at": live["last_heartbeat_at"],
            "active_jobs": live["active_jobs"],
            "max_concurrency": live["max_concurrency"],
            "tags": live["tags"],
            "has_ws": live["has_ws"],
            "queued_tasks": live["queued_tasks"],
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }
        if capabilities is not None:
            out["capabilities"] = capabilities
        return out

    def set_client_hints(
        self,
        client_id: str,
        *,
        max_concurrency: Optional[int] = None,
        tags: Optional[Sequence[str]] = None,
    ) -> None:
        with self._lock:
            st = self._get_or_create_state_locked(client_id)
            if max_concurrency is not None:
                st.max_concurrency = _normalize_max_concurrency(max_concurrency)
            if tags is not None:
                st.tags = _normalize_tags(tags)

    def authenticate_client(
        self,
        client_id: str,
        raw_token: str,
        client_ip: str,
    ) -> Dict[str, Any]:
        """Verify client IP CIDR, SHA-256 bearer token, and ``approved`` status."""
        clean_id = _validate_client_id(client_id)
        cidrs_csv = _get_allowed_client_cidrs()
        if not check_client_ip_allowed(client_ip, cidrs_csv):
            append_audit_log(
                event_type="client.auth_denied",
                outcome="denied",
                client_id=clean_id,
                details={"reason": "client_ip_denied"},
                ip_address=client_ip if isinstance(client_ip, str) else None,
            )
            raise ClientRegistryError(
                "Client IP address is not in PB_WF_ALLOWED_CLIENT_CIDRS.",
                code="client_ip_denied",
                status_code=403,
            )

        with atomic_txn():
            row = fetchone(
                f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
                (clean_id,),
            )

        if not row or not verify_client_token(raw_token, str(row.get("token_hash") or "")):
            append_audit_log(
                event_type="client.auth_denied",
                outcome="denied",
                client_id=clean_id,
                details={"reason": "invalid_client_token"},
                ip_address=client_ip,
            )
            raise ClientRegistryError(
                "Invalid client credentials.",
                code="invalid_client_token",
                status_code=403,
            )

        status = str(row.get("status") or "")
        if status != "approved":
            err_code = {
                "pending_approval": "client_pending_approval",
                "revoked": "client_revoked",
                "disabled": "client_disabled",
            }.get(status, "client_not_approved")
            projects = _parse_json_list(row.get("allowed_projects_json"))
            append_audit_log(
                event_type="client.auth_denied",
                outcome="denied",
                project_id=projects[0] if projects else None,
                client_id=clean_id,
                details={"reason": err_code, "status": status},
                ip_address=client_ip,
            )
            raise ClientRegistryError(
                f"Client '{clean_id}' is not approved (status={status}).",
                code=err_code,
                status_code=403,
            )

        now = int(time.time())
        if row.get("last_ip") != client_ip:
            with atomic_txn():
                execute_rowcount(
                    "UPDATE workflow_clients SET last_ip = ?, updated_at = ? WHERE client_id = ?",
                    (client_ip, now, clean_id),
                )
            row = dict(row)
            row["last_ip"] = client_ip
            row["updated_at"] = now

        return self.sanitize_client_row(row, capabilities=_fetch_client_capabilities(clean_id), now=now)

    def register_ws(
        self,
        client_id: str,
        send_fn: Callable[[Dict[str, Any]], Any],
        close_fn: Optional[Callable[[], Any]] = None,
        *,
        capabilities: Optional[Sequence[Mapping[str, Any]]] = None,
        client_ip: Optional[str] = None,
        runner_version: Optional[str] = None,
        max_concurrency: Optional[int] = None,
        tags: Optional[Sequence[str]] = None,
    ) -> str:
        """Attach an active WebSocket connection and mark the client online."""
        clean_id = _validate_client_id(client_id)
        if not callable(send_fn):
            raise ClientRegistryError("send_fn must be callable.", code="invalid_ws_callback", status_code=400)
        if close_fn is not None and not callable(close_fn):
            raise ClientRegistryError("close_fn must be callable.", code="invalid_ws_callback", status_code=400)

        validated_caps = _validate_capabilities_batch(capabilities) if capabilities is not None else None
        norm_max_conc = _normalize_max_concurrency(max_concurrency) if max_concurrency is not None else None
        norm_tags = _normalize_tags(tags) if tags is not None else None
        now = int(time.time())

        with atomic_txn():
            row = fetchone(
                "SELECT client_id, status FROM workflow_clients WHERE client_id = ?",
                (clean_id,),
            )
            if not row:
                raise ClientRegistryError(
                    f"Client '{clean_id}' not found.",
                    code="client_not_found",
                    status_code=404,
                )
            if row.get("status") != "approved":
                raise ClientRegistryError(
                    f"Client '{clean_id}' is not approved (status={row.get('status')}).",
                    code="client_not_approved",
                    status_code=403,
                )

            set_parts = [
                "connection_state = 'online'",
                "transport = 'ws'",
                "last_heartbeat_at = ?",
                "updated_at = ?",
            ]
            params: List[Any] = [now, now]
            if client_ip is not None:
                set_parts.append("last_ip = ?")
                params.append(client_ip)
            if runner_version is not None:
                set_parts.append("runner_version = ?")
                params.append(str(runner_version)[:64])
            params.append(clean_id)
            execute_rowcount(
                f"UPDATE workflow_clients SET {', '.join(set_parts)} WHERE client_id = ?",
                tuple(params),
            )
            if validated_caps is not None:
                _upsert_capabilities_in_txn(clean_id, validated_caps, now, disable_missing=True)

        conn_id = f"ws_{secrets.token_hex(8)}"
        with self._lock:
            st = self._get_or_create_state_locked(clean_id)
            st.conn_id = conn_id
            st.send_fn = send_fn
            st.close_fn = close_fn
            st.paused = False
            st.last_heartbeat_at = now
            if norm_max_conc is not None:
                st.max_concurrency = norm_max_conc
            if norm_tags is not None:
                st.tags = norm_tags
        return conn_id

    def unregister_ws(self, client_id: str, *, conn_id: Optional[str] = None) -> None:
        """Detach an active WebSocket connection and mark the client offline."""
        clean_id = _validate_client_id(client_id)
        detached = False
        with self._lock:
            st = self._clients.get(clean_id)
            if st is not None:
                if conn_id is not None and st.conn_id != conn_id:
                    return
                st.conn_id = None
                st.send_fn = None
                st.close_fn = None
                detached = True

        if detached:
            now = int(time.time())
            with atomic_txn():
                execute_rowcount(
                    "UPDATE workflow_clients SET connection_state = 'offline', updated_at = ? "
                    "WHERE client_id = ?",
                    (now, clean_id),
                )

    def record_heartbeat(
        self,
        client_id: str,
        *,
        active_jobs: int = 0,
        paused: bool = False,
        transport: Optional[str] = None,
        client_ip: Optional[str] = None,
        capabilities: Optional[Sequence[Mapping[str, Any]]] = None,
        runner_version: Optional[str] = None,
        tags: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Record client heartbeat, active job count, pause state, and optional metadata."""
        clean_id = _validate_client_id(client_id)
        if isinstance(active_jobs, bool) or not isinstance(active_jobs, int) or active_jobs < 0:
            raise ClientRegistryError(
                "active_jobs must be a non-negative integer.",
                code="invalid_heartbeat",
                status_code=400,
            )
        is_paused = bool(paused)
        norm_transport = _normalize_transport(transport) if transport is not None else None
        validated_caps = _validate_capabilities_batch(capabilities) if capabilities is not None else None
        norm_tags = _normalize_tags(tags) if tags is not None else None
        clean_version = str(runner_version).strip()[:64] if runner_version is not None else None
        new_conn_state = "paused" if is_paused else "online"
        now = int(time.time())

        with atomic_txn():
            row = fetchone(
                f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
                (clean_id,),
            )
            if not row:
                raise ClientRegistryError(
                    f"Client '{clean_id}' not found.",
                    code="client_not_found",
                    status_code=404,
                )
            if row.get("status") != "approved":
                raise ClientRegistryError(
                    f"Client '{clean_id}' is not approved (status={row.get('status')}).",
                    code="client_revoked" if row.get("status") == "revoked" else "client_not_approved",
                    status_code=403,
                )

            set_parts = [
                "last_heartbeat_at = ?",
                "connection_state = ?",
                "updated_at = ?",
            ]
            params: List[Any] = [now, new_conn_state, now]
            if norm_transport is not None:
                set_parts.append("transport = ?")
                params.append(norm_transport)
            if client_ip is not None:
                set_parts.append("last_ip = ?")
                params.append(client_ip)
            if clean_version is not None:
                set_parts.append("runner_version = ?")
                params.append(clean_version)
            params.append(clean_id)
            execute_rowcount(
                f"UPDATE workflow_clients SET {', '.join(set_parts)} WHERE client_id = ?",
                tuple(params),
            )
            if validated_caps is not None:
                _upsert_capabilities_in_txn(clean_id, validated_caps, now, disable_missing=True)
            updated = fetchone(
                f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
                (clean_id,),
            )

        with self._lock:
            st = self._get_or_create_state_locked(clean_id)
            st.active_jobs = active_jobs
            st.paused = is_paused
            st.last_heartbeat_at = now
            if norm_tags is not None:
                st.tags = norm_tags

        return self.sanitize_client_row(updated or row, now=now)

    async def enqueue_task(self, client_id: str, payload: Mapping[str, Any]) -> bool:
        """Dispatch a task immediately over WS or enqueue into bounded Long-Poll queue."""
        clean_id = _validate_client_id(client_id)
        with atomic_txn():
            row = fetchone(
                "SELECT client_id, status FROM workflow_clients WHERE client_id = ?",
                (clean_id,),
            )
        if not row or row.get("status") != "approved":
            return False

        message = dict(payload)
        message["type"] = "task.dispatch"

        send_fn: Optional[Callable[[Dict[str, Any]], Any]] = None
        conn_id: Optional[str] = None
        with self._lock:
            st = self._clients.get(clean_id)
            if st is not None and st.send_fn is not None:
                send_fn = st.send_fn
                conn_id = st.conn_id

        if send_fn is not None:
            delivered = await _invoke_maybe_async(send_fn, message, timeout=1.0)
            if delivered:
                return True
            # Broken WS — detach and seamlessly fall back to Long-Poll queue.
            self.unregister_ws(clean_id, conn_id=conn_id)

        with self._lock:
            st = self._get_or_create_state_locked(clean_id)
            if len(st.task_queue) >= MAX_LONG_POLL_QUEUE_SIZE:
                return False
            st.task_queue.append(message)
            self._notify_waiters_locked(st)
        return True

    async def poll_tasks(
        self,
        client_id: str,
        timeout_sec: float = 15.0,
        *,
        max_items: int = 10,
        active_jobs: Optional[int] = None,
        paused: Optional[bool] = None,
        capabilities: Optional[Sequence[Mapping[str, Any]]] = None,
        tags: Optional[Sequence[str]] = None,
        runner_version: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """HTTP Long-Poll fallback returning priority control signals and queued tasks."""
        clean_id = _validate_client_id(client_id)

        with atomic_txn():
            row = fetchone(
                "SELECT client_id, status, connection_state FROM workflow_clients WHERE client_id = ?",
                (clean_id,),
            )
        if not row:
            raise ClientRegistryError(
                f"Client '{clean_id}' not found.",
                code="client_not_found",
                status_code=404,
            )

        status = str(row.get("status") or "")
        if status == "revoked":
            with self._lock:
                st = self._clients.get(clean_id)
                if st and st.control_queue:
                    drained = list(st.control_queue)
                    st.control_queue.clear()
                    return drained
            raise ClientRegistryError(
                f"Client '{clean_id}' has been revoked.",
                code="client_revoked",
                status_code=403,
            )
        if status != "approved":
            raise ClientRegistryError(
                f"Client '{clean_id}' is not approved (status={status}).",
                code="client_not_approved",
                status_code=403,
            )

        with self._lock:
            st = self._get_or_create_state_locked(clean_id)
            eff_paused = (
                bool(paused)
                if paused is not None
                else (st.paused or (row.get("connection_state") == "paused"))
            )
            eff_active_jobs = st.active_jobs if active_jobs is None else active_jobs

        self.record_heartbeat(
            clean_id,
            active_jobs=eff_active_jobs,
            paused=eff_paused,
            transport="long_poll",
            client_ip=client_ip,
            capabilities=capabilities,
            runner_version=runner_version,
            tags=tags,
        )

        limit = max(1, min(int(max_items), MAX_LONG_POLL_QUEUE_SIZE))

        def _drain_locked(state: _ClientLiveState) -> List[Dict[str, Any]]:
            items: List[Dict[str, Any]] = []
            while state.control_queue and len(items) < limit:
                items.append(state.control_queue.popleft())
            if not state.paused:
                while state.task_queue and len(items) < limit:
                    items.append(state.task_queue.popleft())
            return items

        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        waiter = (loop, event)

        with self._lock:
            st = self._get_or_create_state_locked(clean_id)
            immediate = _drain_locked(st)
            if immediate:
                return immediate
            st.waiters.append(waiter)

        wait_budget = max(0.0, min(float(timeout_sec), 60.0))
        try:
            if wait_budget > 0.0:
                await asyncio.wait_for(event.wait(), timeout=wait_budget)
        except asyncio.TimeoutError:
            return []
        finally:
            with self._lock:
                st = self._clients.get(clean_id)
                if st is not None:
                    st.waiters = [w for w in st.waiters if w is not waiter]

        with self._lock:
            st = self._clients.get(clean_id)
            if st is None:
                return []
            return _drain_locked(st)

    async def send_kill_signal(
        self,
        client_id: str,
        *,
        run_id: str,
        step_run_id: Optional[str] = None,
        jti: Optional[str] = None,
        reason: str = "killed",
    ) -> bool:
        """Push ``control.kill`` immediately via active WS (< 100ms) or wake Long-Poll."""
        clean_id = _validate_client_id(client_id)
        msg: Dict[str, Any] = {
            "type": "control.kill",
            "client_id": clean_id,
            "run_id": str(run_id),
            "reason": str(reason or "killed"),
            "ts": int(time.time()),
        }
        if step_run_id is not None:
            msg["step_run_id"] = str(step_run_id)
        if jti is not None:
            msg["jti"] = str(jti)

        send_fn: Optional[Callable[[Dict[str, Any]], Any]] = None
        with self._lock:
            st = self._clients.get(clean_id)
            if st is not None and st.send_fn is not None:
                send_fn = st.send_fn

        if send_fn is not None:
            sent = await _invoke_maybe_async(send_fn, msg, timeout=0.09)
            if sent:
                return True

        with atomic_txn():
            exists = fetchone(
                "SELECT client_id FROM workflow_clients WHERE client_id = ?",
                (clean_id,),
            )
        if not exists and clean_id not in self._clients:
            return False

        with self._lock:
            st = self._get_or_create_state_locked(clean_id)
            if len(st.control_queue) < MAX_LONG_POLL_QUEUE_SIZE:
                st.control_queue.append(msg)
            self._notify_waiters_locked(st)
        return True

    async def disconnect_and_revoke(
        self,
        client_id: str,
        *,
        reason: str = "",
    ) -> bool:
        """Kill Switch transport teardown: notify WS + close (< 200ms) & clear Long-Poll queue."""
        clean_id = _validate_client_id(client_id)
        now = int(time.time())
        clean_reason = str(reason or "client_revoked")
        revoke_msg: Dict[str, Any] = {
            "type": "control.revoke",
            "client_id": clean_id,
            "reason": clean_reason,
            "ts": now,
        }
        kill_msg: Dict[str, Any] = {
            "type": "control.kill",
            "client_id": clean_id,
            "run_id": "*",
            "reason": clean_reason,
            "ts": now,
        }

        send_fn: Optional[Callable[[Dict[str, Any]], Any]] = None
        close_fn: Optional[Callable[[], Any]] = None
        with self._lock:
            st = self._clients.get(clean_id)
            if st is not None:
                send_fn = st.send_fn
                close_fn = st.close_fn
                st.conn_id = None
                st.send_fn = None
                st.close_fn = None
                st.paused = False
                st.active_jobs = 0
                # Always clear queued Long-Poll tasks so revoked clients receive zero tasks.
                st.task_queue.clear()
                st.control_queue.clear()
                if st.waiters:
                    # Wake any active in-flight Long-Poll waiter immediately with revoke+kill.
                    st.control_queue.append(revoke_msg)
                    st.control_queue.append(kill_msg)
                    self._notify_waiters_locked(st)

        ws_notified = False
        deadline = time.monotonic() + 0.18  # strict < 200ms budget
        if send_fn is not None:
            rem = max(0.02, deadline - time.monotonic())
            ok1 = await _invoke_maybe_async(send_fn, revoke_msg, timeout=min(0.06, rem))
            rem = max(0.02, deadline - time.monotonic())
            ok2 = await _invoke_maybe_async(send_fn, kill_msg, timeout=min(0.06, rem))
            ws_notified = bool(ok1 or ok2)
        if close_fn is not None:
            rem = max(0.02, deadline - time.monotonic())
            await _invoke_maybe_async(close_fn, timeout=min(0.06, rem))

        return ws_notified

    def select_matching_client(
        self,
        *,
        project_id: str,
        capability_id: str,
        target_client_id: Optional[str] = None,
        required_tags: Optional[Sequence[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Select the least-loaded eligible online approved client for a capability."""
        if not isinstance(project_id, str) or not project_id.strip():
            return None
        if not isinstance(capability_id, str) or not capability_id.strip():
            return None
        clean_proj = project_id.strip()
        clean_cap = capability_id.strip()
        req_tags: Set[str] = {
            str(t).strip().lower() for t in (required_tags or ()) if isinstance(t, str) and t.strip()
        }
        now = int(time.time())

        if target_client_id is not None:
            clean_target = _validate_client_id(target_client_id)
            sql = (
                "SELECT c.client_id, c.display_name, c.hostname, c.os_name, c.runner_version, "
                "c.token_hash, c.token_prefix, c.status, c.connection_state, c.transport, "
                "c.allowed_projects_json, c.allowed_url_prefixes_json, c.owner_username, "
                "c.approved_by, c.approved_at, c.revoked_by, c.revoked_at, c.revoked_reason, "
                "c.last_ip, c.last_heartbeat_at, c.created_at, c.updated_at, "
                "cap.id AS cap_pk, cap.version AS cap_version, cap.display_name AS cap_display_name, "
                "cap.category AS cap_category, cap.platform_tags_json AS cap_tags_json, "
                "cap.risk_level AS cap_risk_level, cap.admin_risk_override AS cap_admin_risk_override, "
                "cap.requires_approval_default AS cap_req_approval, "
                "cap.max_duration_sec AS cap_max_duration_sec, "
                "cap.input_schema_json AS cap_input_schema_json, "
                "cap.output_schema_json AS cap_output_schema_json, "
                "cap.enabled AS cap_enabled, cap.updated_at AS cap_updated_at "
                "FROM workflow_clients c "
                "JOIN workflow_client_capabilities cap ON cap.client_id = c.client_id "
                "WHERE c.status = 'approved' AND c.client_id = ? "
                "AND cap.capability_id = ? AND cap.enabled = 1"
            )
            params: Tuple[Any, ...] = (clean_target, clean_cap)
        else:
            sql = (
                "SELECT c.client_id, c.display_name, c.hostname, c.os_name, c.runner_version, "
                "c.token_hash, c.token_prefix, c.status, c.connection_state, c.transport, "
                "c.allowed_projects_json, c.allowed_url_prefixes_json, c.owner_username, "
                "c.approved_by, c.approved_at, c.revoked_by, c.revoked_at, c.revoked_reason, "
                "c.last_ip, c.last_heartbeat_at, c.created_at, c.updated_at, "
                "cap.id AS cap_pk, cap.version AS cap_version, cap.display_name AS cap_display_name, "
                "cap.category AS cap_category, cap.platform_tags_json AS cap_tags_json, "
                "cap.risk_level AS cap_risk_level, cap.admin_risk_override AS cap_admin_risk_override, "
                "cap.requires_approval_default AS cap_req_approval, "
                "cap.max_duration_sec AS cap_max_duration_sec, "
                "cap.input_schema_json AS cap_input_schema_json, "
                "cap.output_schema_json AS cap_output_schema_json, "
                "cap.enabled AS cap_enabled, cap.updated_at AS cap_updated_at "
                "FROM workflow_clients c "
                "JOIN workflow_client_capabilities cap ON cap.client_id = c.client_id "
                "WHERE c.status = 'approved' AND cap.capability_id = ? AND cap.enabled = 1"
            )
            params = (clean_cap,)

        rows = fetchall(sql, params)
        candidates: List[Tuple[Tuple[int, int, int, str], Dict[str, Any]]] = []
        for row in rows:
            allowed_projects = _parse_json_list(row.get("allowed_projects_json"))
            if clean_proj not in allowed_projects:
                continue

            live = self._compute_live_snapshot(row, now=now)
            if live["paused"] or not live["online"]:
                continue
            if live["active_jobs"] >= live["max_concurrency"]:
                continue

            cap_tags = {
                str(t).strip().lower()
                for t in _parse_json_list(row.get("cap_tags_json"))
                if isinstance(t, str) and t.strip()
            }
            available_tags = cap_tags | set(live["tags"]) | {str(row.get("os_name") or "").lower()}
            if req_tags and not req_tags.issubset(available_tags):
                continue

            cap_view = _format_capability_row(
                {
                    "id": row["cap_pk"],
                    "client_id": row["client_id"],
                    "capability_id": clean_cap,
                    "version": row["cap_version"],
                    "display_name": row["cap_display_name"],
                    "category": row["cap_category"],
                    "platform_tags_json": row["cap_tags_json"],
                    "risk_level": row["cap_risk_level"],
                    "admin_risk_override": row["cap_admin_risk_override"],
                    "requires_approval_default": row["cap_req_approval"],
                    "max_duration_sec": row["cap_max_duration_sec"],
                    "input_schema_json": row["cap_input_schema_json"],
                    "output_schema_json": row["cap_output_schema_json"],
                    "enabled": row["cap_enabled"],
                    "updated_at": row["cap_updated_at"],
                }
            )
            sanitized = self.sanitize_client_row(row, now=now)
            sanitized["matched_capability"] = cap_view
            sort_key = (
                int(live["active_jobs"]),
                0 if live["has_ws"] else 1,
                -int(live["last_heartbeat_at"] or 0),
                str(row["client_id"]),
            )
            candidates.append((sort_key, sanitized))

        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    def list_clients(
        self,
        project_id: Optional[str] = None,
        *,
        include_capabilities: bool = True,
    ) -> List[Dict[str, Any]]:
        """List registered clients, optionally scoped to ``project_id``."""
        now = int(time.time())
        rows = fetchall(
            f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients "
            "ORDER BY created_at DESC, client_id ASC"
        )
        cap_by_client: Dict[str, List[Dict[str, Any]]] = {}
        if include_capabilities and rows:
            cap_rows = fetchall(
                f"SELECT {_CAP_SELECT_COLS} FROM workflow_client_capabilities "
                "ORDER BY client_id ASC, capability_id ASC"
            )
            for crow in cap_rows:
                cap_by_client.setdefault(str(crow["client_id"]), []).append(_format_capability_row(crow))

        clean_proj = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
        results: List[Dict[str, Any]] = []
        for row in rows:
            allowed_projects = _parse_json_list(row.get("allowed_projects_json"))
            if clean_proj is not None and clean_proj not in allowed_projects:
                continue
            caps = cap_by_client.get(str(row["client_id"]), []) if include_capabilities else None
            results.append(self.sanitize_client_row(row, capabilities=caps, now=now))
        return results

    def list_effective_capabilities(self, project_id: str) -> List[Dict[str, Any]]:
        """Return merged built-in catalog + approved project-scoped client capabilities."""
        if not isinstance(project_id, str) or not project_id.strip():
            raise ClientRegistryError(
                "project_id is required to list effective capabilities.",
                code="invalid_project_id",
                status_code=400,
            )
        clean_proj = project_id.strip()
        now = int(time.time())

        merged: List[Dict[str, Any]] = []
        for builtin in get_builtin_node_catalog():
            entry = copy.deepcopy(builtin)
            risk = str(entry.get("risk_level") or "low")
            entry.update(
                {
                    "source": "builtin",
                    "availability": "online",
                    "status_badge": "online",
                    "risk_badge": risk,
                    "online_client_count": 0,
                    "paused_client_count": 0,
                    "offline_client_count": 0,
                    "clients": [],
                }
            )
            merged.append(entry)

        approved_clients = [
            c
            for c in self.list_clients(project_id=clean_proj, include_capabilities=True)
            if c.get("status") == "approved"
        ]

        grouped: Dict[str, Dict[str, Any]] = {}
        for client in approved_clients:
            conn_state = str(client.get("connection_state") or "offline")
            client_summary = {
                "client_id": client["client_id"],
                "display_name": client["display_name"],
                "os_name": client["os_name"],
                "connection_state": conn_state,
                "online": bool(client["online"]),
                "paused": bool(client["paused"]),
                "active_jobs": int(client["active_jobs"]),
                "max_concurrency": int(client["max_concurrency"]),
                "allowed_url_prefixes": list(client.get("allowed_url_prefixes") or []),
            }
            for cap in client.get("capabilities") or []:
                if not cap.get("enabled", True):
                    continue
                cap_id = cap["capability_id"]
                existing = grouped.get(cap_id)
                if existing is None:
                    existing = {
                        "capability_id": cap_id,
                        "version": cap["version"],
                        "title": cap["display_name"],
                        "display_name": cap["display_name"],
                        "category": cap["category"],
                        "node_type": "client_action",
                        "platform_tags": list(cap.get("platform_tags") or []),
                        "risk_level": cap["risk_level"],
                        "risk_badge": cap["risk_level"],
                        "requires_approval": bool(cap["requires_approval"]),
                        "requires_approval_default": bool(cap["requires_approval_default"]),
                        "max_duration_sec": int(cap["max_duration_sec"]),
                        "input_schema": copy.deepcopy(cap["input_schema"]),
                        "output_schema": copy.deepcopy(cap["output_schema"]),
                        "builtin": False,
                        "source": "client",
                        "availability": "offline",
                        "status_badge": "offline",
                        "online_client_count": 0,
                        "paused_client_count": 0,
                        "offline_client_count": 0,
                        "clients": [],
                        "updated_at": cap.get("updated_at") or now,
                    }
                    grouped[cap_id] = existing
                else:
                    # Highest risk level across bound clients wins (fail-safe governance).
                    if _RISK_ORDER.get(cap["risk_level"], 2) > _RISK_ORDER.get(existing["risk_level"], 2):
                        existing["risk_level"] = cap["risk_level"]
                        existing["risk_badge"] = cap["risk_level"]
                    if cap["requires_approval"]:
                        existing["requires_approval"] = True
                        existing["requires_approval_default"] = True
                    for tag in cap.get("platform_tags") or []:
                        if tag not in existing["platform_tags"]:
                            existing["platform_tags"].append(tag)

                existing["clients"].append(client_summary)
                if conn_state == "online":
                    existing["online_client_count"] += 1
                elif conn_state == "paused":
                    existing["paused_client_count"] += 1
                else:
                    existing["offline_client_count"] += 1

        for cap_id in sorted(grouped.keys()):
            item = grouped[cap_id]
            if item["online_client_count"] > 0:
                avail = "online"
            elif item["paused_client_count"] > 0:
                avail = "paused"
            else:
                avail = "offline"
            item["availability"] = avail
            item["status_badge"] = avail
            merged.append(item)

        return merged


_HUB_LOCK = threading.Lock()
_CLIENT_HUB: Optional[ClientConnectionHub] = None


def get_client_hub() -> ClientConnectionHub:
    """Return the process-wide ``ClientConnectionHub`` singleton."""
    global _CLIENT_HUB
    if _CLIENT_HUB is None:
        with _HUB_LOCK:
            if _CLIENT_HUB is None:
                _CLIENT_HUB = ClientConnectionHub()
    return _CLIENT_HUB


# ---------------------------------------------------------------------------
# Registration & Admin/PM Governance Functions
# ---------------------------------------------------------------------------


def get_client(client_id: str, *, include_capabilities: bool = True) -> Dict[str, Any]:
    """Fetch a single sanitized client record (raises 404 if missing)."""
    clean_id = _validate_client_id(client_id)
    row = fetchone(
        f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
        (clean_id,),
    )
    if not row:
        raise ClientRegistryError(
            f"Client '{clean_id}' not found.",
            code="client_not_found",
            status_code=404,
        )
    caps = _fetch_client_capabilities(clean_id) if include_capabilities else None
    return get_client_hub().sanitize_client_row(row, capabilities=caps)


def list_clients(
    project_id: Optional[str] = None,
    *,
    include_capabilities: bool = True,
) -> List[Dict[str, Any]]:
    """Convenience wrapper around ``get_client_hub().list_clients()``."""
    return get_client_hub().list_clients(project_id=project_id, include_capabilities=include_capabilities)


def list_effective_capabilities(project_id: str) -> List[Dict[str, Any]]:
    """Convenience wrapper around ``get_client_hub().list_effective_capabilities()``."""
    return get_client_hub().list_effective_capabilities(project_id)


def register_client(
    *,
    client_id: str,
    enrollment_token: str,
    display_name: Optional[str] = None,
    hostname: str = "",
    os_name: str = "windows",
    runner_version: str = "",
    transport: str = "ws",
    capabilities: Sequence[Mapping[str, Any]] = (),
    client_ip: Optional[str] = None,
    tags: Optional[Sequence[str]] = None,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    owner_username: Optional[str] = None,
) -> Dict[str, Any]:
    """Enroll a new client runner via single-use enrollment token (returns token ONCE)."""
    clean_id = _validate_client_id(client_id)
    if client_ip is not None:
        if not check_client_ip_allowed(client_ip, _get_allowed_client_cidrs()):
            append_audit_log(
                event_type="client.register_denied",
                outcome="denied",
                client_id=clean_id,
                details={"reason": "client_ip_denied"},
                ip_address=client_ip,
            )
            raise ClientRegistryError(
                "Client IP address is not in PB_WF_ALLOWED_CLIENT_CIDRS.",
                code="client_ip_denied",
                status_code=403,
            )

    clean_display = (display_name.strip() if isinstance(display_name, str) and display_name.strip() else clean_id)[:128]
    clean_host = (hostname.strip() if isinstance(hostname, str) else "")[:128]
    norm_os = _normalize_os_name(os_name)
    clean_ver = (runner_version.strip() if isinstance(runner_version, str) else "")[:64]
    norm_transport = _normalize_transport(transport)
    norm_max_conc = _normalize_max_concurrency(max_concurrency)
    norm_tags = _normalize_tags(tags)
    validated_caps = _validate_capabilities_batch(capabilities)

    now = int(time.time())
    with atomic_txn():
        existing = fetchone(
            "SELECT client_id FROM workflow_clients WHERE client_id = ?",
            (clean_id,),
        )
        if existing:
            raise ClientRegistryError(
                f"Client '{clean_id}' is already registered.",
                code="client_already_exists",
                status_code=409,
            )

        try:
            enrolled = consume_enrollment_token(enrollment_token, clean_id)
        except LeaseSecurityError as exc:
            raise ClientRegistryError(str(exc), code=exc.code, status_code=exc.status_code) from exc

        enrolled_project = str(enrolled.get("project_id") or "").strip()
        if not enrolled_project:
            raise ClientRegistryError(
                "Enrollment token is missing project_id scope.",
                code="invalid_enrollment_token",
                status_code=403,
            )

        raw_token, token_hash, token_prefix = mint_client_token()
        eff_owner = owner_username or enrolled.get("created_by")
        allowed_projects_json = json.dumps([enrolled_project], separators=(",", ":"))
        allowed_prefixes_json = "[]"

        execute_rowcount(
            "INSERT INTO workflow_clients ("
            "client_id, display_name, hostname, os_name, runner_version, "
            "token_hash, token_prefix, status, connection_state, transport, "
            "allowed_projects_json, allowed_url_prefixes_json, owner_username, "
            "approved_by, approved_at, revoked_by, revoked_at, revoked_reason, "
            "last_ip, last_heartbeat_at, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_id,
                clean_display,
                clean_host,
                norm_os,
                clean_ver,
                token_hash,
                token_prefix,
                "pending_approval",
                "offline",
                norm_transport,
                allowed_projects_json,
                allowed_prefixes_json,
                eff_owner,
                None,
                None,
                None,
                None,
                None,
                client_ip,
                None,
                now,
                now,
            ),
        )
        if validated_caps:
            _upsert_capabilities_in_txn(clean_id, validated_caps, now, disable_missing=False)

        row = fetchone(
            f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
            (clean_id,),
        )
        caps = _fetch_client_capabilities(clean_id)

    hub = get_client_hub()
    hub.set_client_hints(clean_id, max_concurrency=norm_max_conc, tags=norm_tags)

    append_audit_log(
        event_type="client.registered",
        outcome="ok",
        project_id=enrolled_project,
        actor_username=eff_owner,
        client_id=clean_id,
        details={
            "display_name": clean_display,
            "os_name": norm_os,
            "transport": norm_transport,
            "capability_ids": [c["capability_id"] for c in validated_caps],
            "token_prefix": token_prefix,
        },
        ip_address=client_ip,
    )

    return {
        "client": hub.sanitize_client_row(row or {}, capabilities=caps, now=now),
        "client_token": raw_token,
    }


def approve_client(
    client_id: str,
    *,
    allowed_projects: Sequence[str],
    allowed_url_prefixes: Sequence[str] = (),
    actor_username: str,
    actor_role: str,
    actor_allowed_projects: Sequence[str] | Set[str] | None = None,
    ip_address: Optional[str] = None,
) -> Dict[str, Any]:
    """Approve a pending/disabled client runner with explicit project and URL prefix scopes."""
    clean_id = _validate_client_id(client_id)
    clean_actor = str(actor_username or "").strip()
    clean_role = str(actor_role or "").strip().lower()
    if not clean_actor:
        raise ClientRegistryError("actor_username is required.", code="invalid_actor", status_code=400)

    clean_projects = _normalize_project_list(allowed_projects, require_non_empty=True)

    with atomic_txn():
        row = fetchone(
            f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
            (clean_id,),
        )
        if not row:
            raise ClientRegistryError(
                f"Client '{clean_id}' not found.",
                code="client_not_found",
                status_code=404,
            )
        if row.get("status") == "revoked":
            raise ClientRegistryError(
                f"Client '{clean_id}' is revoked and cannot be re-approved.",
                code="client_revoked",
                status_code=409,
            )

        existing_projects = _parse_json_list(row.get("allowed_projects_json"))
        if clean_role != "admin":
            actor_proj_set = set(actor_allowed_projects or ())
            try:
                validate_pm_target_scope(actor_proj_set, set(clean_projects), strict_subset=True)
                if existing_projects:
                    validate_pm_target_scope(actor_proj_set, set(existing_projects), strict_subset=True)
            except PolicyViolation as exc:
                append_audit_log(
                    event_type="client.approve_denied",
                    outcome="denied",
                    project_id=clean_projects[0],
                    actor_username=clean_actor,
                    actor_role=clean_role,
                    client_id=clean_id,
                    details={"reason": exc.code, "requested_projects": clean_projects},
                    ip_address=ip_address,
                )
                raise ClientRegistryError(
                    exc.detail,
                    code=exc.code,
                    status_code=exc.status_code,
                ) from exc

        try:
            norm_prefixes = validate_url_prefix_allowlist(list(allowed_url_prefixes))
        except LeaseSecurityError as exc:
            raise ClientRegistryError(str(exc), code=exc.code, status_code=exc.status_code) from exc

        now = int(time.time())
        execute_rowcount(
            "UPDATE workflow_clients "
            "SET status = 'approved', approved_by = ?, approved_at = ?, "
            "allowed_projects_json = ?, allowed_url_prefixes_json = ?, updated_at = ? "
            "WHERE client_id = ?",
            (
                clean_actor,
                now,
                json.dumps(clean_projects, separators=(",", ":")),
                json.dumps(norm_prefixes, separators=(",", ":")),
                now,
                clean_id,
            ),
        )
        updated = fetchone(
            f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
            (clean_id,),
        )
        caps = _fetch_client_capabilities(clean_id)

    append_audit_log(
        event_type="client.approved",
        outcome="ok",
        project_id=clean_projects[0],
        actor_username=clean_actor,
        actor_role=clean_role,
        client_id=clean_id,
        details={
            "allowed_projects": clean_projects,
            "allowed_url_prefixes": norm_prefixes,
        },
        ip_address=ip_address,
    )
    return get_client_hub().sanitize_client_row(updated or {}, capabilities=caps, now=now)


def update_client_policy(
    client_id: str,
    *,
    allowed_projects: Optional[Sequence[str]] = None,
    allowed_url_prefixes: Optional[Sequence[str]] = None,
    capability_overrides: Optional[Mapping[str, Mapping[str, Any]]] = None,
    status: Optional[str] = None,
    actor_username: str,
    actor_role: str,
    actor_allowed_projects: Sequence[str] | Set[str] | None = None,
    ip_address: Optional[str] = None,
) -> Dict[str, Any]:
    """Update project/URL scopes, disabled toggle, or Admin/PM capability risk overrides."""
    clean_id = _validate_client_id(client_id)
    clean_actor = str(actor_username or "").strip()
    clean_role = str(actor_role or "").strip().lower()
    if not clean_actor:
        raise ClientRegistryError("actor_username is required.", code="invalid_actor", status_code=400)

    clean_new_projects = (
        _normalize_project_list(allowed_projects, require_non_empty=True)
        if allowed_projects is not None
        else None
    )
    norm_new_prefixes: Optional[List[str]] = None
    if allowed_url_prefixes is not None:
        try:
            norm_new_prefixes = validate_url_prefix_allowlist(list(allowed_url_prefixes))
        except LeaseSecurityError as exc:
            raise ClientRegistryError(str(exc), code=exc.code, status_code=exc.status_code) from exc

    if status is not None:
        clean_status = str(status).strip().lower()
        if clean_status not in ("approved", "disabled"):
            raise ClientRegistryError(
                "update_client_policy only accepts status 'approved' or 'disabled'; use revoke_client for revocation.",
                code="invalid_client_status",
                status_code=400,
            )
    else:
        clean_status = None

    with atomic_txn():
        row = fetchone(
            f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
            (clean_id,),
        )
        if not row:
            raise ClientRegistryError(
                f"Client '{clean_id}' not found.",
                code="client_not_found",
                status_code=404,
            )
        if row.get("status") == "revoked":
            raise ClientRegistryError(
                f"Client '{clean_id}' is revoked and cannot be modified.",
                code="client_revoked",
                status_code=409,
            )

        existing_projects = _parse_json_list(row.get("allowed_projects_json"))
        if clean_role != "admin":
            actor_proj_set = set(actor_allowed_projects or ())
            try:
                if existing_projects:
                    validate_pm_target_scope(actor_proj_set, set(existing_projects), strict_subset=True)
                if clean_new_projects is not None:
                    validate_pm_target_scope(actor_proj_set, set(clean_new_projects), strict_subset=True)
            except PolicyViolation as exc:
                append_audit_log(
                    event_type="client.policy_update_denied",
                    outcome="denied",
                    project_id=(clean_new_projects or existing_projects or [None])[0],
                    actor_username=clean_actor,
                    actor_role=clean_role,
                    client_id=clean_id,
                    details={"reason": exc.code},
                    ip_address=ip_address,
                )
                raise ClientRegistryError(
                    exc.detail,
                    code=exc.code,
                    status_code=exc.status_code,
                ) from exc

        now = int(time.time())
        set_parts: List[str] = ["updated_at = ?"]
        params: List[Any] = [now]
        if clean_new_projects is not None:
            set_parts.append("allowed_projects_json = ?")
            params.append(json.dumps(clean_new_projects, separators=(",", ":")))
        if norm_new_prefixes is not None:
            set_parts.append("allowed_url_prefixes_json = ?")
            params.append(json.dumps(norm_new_prefixes, separators=(",", ":")))
        if clean_status is not None:
            set_parts.append("status = ?")
            params.append(clean_status)
            if clean_status == "disabled":
                set_parts.append("connection_state = 'offline'")

        params.append(clean_id)
        execute_rowcount(
            f"UPDATE workflow_clients SET {', '.join(set_parts)} WHERE client_id = ?",
            tuple(params),
        )

        if capability_overrides:
            for cap_id, override in capability_overrides.items():
                if not isinstance(override, Mapping):
                    raise ClientRegistryError(
                        f"Capability override for '{cap_id}' must be an object.",
                        code="invalid_capability_override",
                        status_code=400,
                    )
                pk = f"{clean_id}::{cap_id}"
                cap_row = fetchone(
                    "SELECT id, risk_level, admin_risk_override, requires_approval_default, enabled "
                    "FROM workflow_client_capabilities WHERE id = ?",
                    (pk,),
                )
                if not cap_row:
                    raise ClientRegistryError(
                        f"Capability '{cap_id}' not found on client '{clean_id}'.",
                        code="capability_not_found",
                        status_code=404,
                    )

                new_override = cap_row.get("admin_risk_override")
                if "admin_risk_override" in override:
                    raw_ov = override["admin_risk_override"]
                    if raw_ov is None or raw_ov == "":
                        new_override = None
                    elif isinstance(raw_ov, str) and raw_ov in VALID_RISK_LEVELS:
                        new_override = raw_ov
                    else:
                        raise ClientRegistryError(
                            f"Invalid admin_risk_override {raw_ov!r}; expected {sorted(VALID_RISK_LEVELS)}.",
                            code="invalid_capability_override",
                            status_code=400,
                        )

                new_enabled = int(cap_row.get("enabled", 1))
                if "enabled" in override:
                    if not isinstance(override["enabled"], bool):
                        raise ClientRegistryError(
                            "Capability override 'enabled' must be boolean.",
                            code="invalid_capability_override",
                            status_code=400,
                        )
                    new_enabled = 1 if override["enabled"] else 0

                eff_risk = _effective_risk_level(str(cap_row.get("risk_level") or "medium"), new_override)
                new_req_approval = int(cap_row.get("requires_approval_default", 0))
                if "requires_approval_default" in override:
                    if not isinstance(override["requires_approval_default"], bool):
                        raise ClientRegistryError(
                            "Capability override 'requires_approval_default' must be boolean.",
                            code="invalid_capability_override",
                            status_code=400,
                        )
                    new_req_approval = 1 if override["requires_approval_default"] else 0
                if eff_risk == "high":
                    new_req_approval = 1

                execute_rowcount(
                    "UPDATE workflow_client_capabilities "
                    "SET admin_risk_override = ?, requires_approval_default = ?, "
                    "enabled = ?, updated_at = ? WHERE id = ?",
                    (new_override, new_req_approval, new_enabled, now, pk),
                )

        updated = fetchone(
            f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
            (clean_id,),
        )
        caps = _fetch_client_capabilities(clean_id)

    eff_projects = clean_new_projects if clean_new_projects is not None else existing_projects
    append_audit_log(
        event_type="client.policy_updated",
        outcome="ok",
        project_id=eff_projects[0] if eff_projects else None,
        actor_username=clean_actor,
        actor_role=clean_role,
        client_id=clean_id,
        details={
            "allowed_projects": eff_projects,
            "allowed_url_prefixes": norm_new_prefixes,
            "status": clean_status,
            "overridden_capabilities": sorted(capability_overrides.keys()) if capability_overrides else [],
        },
        ip_address=ip_address,
    )
    return get_client_hub().sanitize_client_row(updated or {}, capabilities=caps, now=now)


async def revoke_client(
    client_id: str,
    *,
    actor_username: str,
    actor_role: str,
    reason: str = "",
    actor_allowed_projects: Sequence[str] | Set[str] | None = None,
    ip_address: Optional[str] = None,
) -> Dict[str, Any]:
    """Kill Switch (< 2s, INV-WF-09): revoke client, kill leases, close WS, clear queues."""
    clean_id = _validate_client_id(client_id)
    clean_actor = str(actor_username or "").strip()
    clean_role = str(actor_role or "").strip().lower()
    clean_reason = str(reason or "").strip()[:512]
    if not clean_actor:
        raise ClientRegistryError("actor_username is required.", code="invalid_actor", status_code=400)

    now = int(time.time())
    with atomic_txn():
        row = fetchone(
            f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
            (clean_id,),
        )
        if not row:
            raise ClientRegistryError(
                f"Client '{clean_id}' not found.",
                code="client_not_found",
                status_code=404,
            )
        existing_projects = _parse_json_list(row.get("allowed_projects_json"))
        if clean_role != "admin" and actor_allowed_projects is not None and existing_projects:
            try:
                validate_pm_target_scope(
                    set(actor_allowed_projects),
                    set(existing_projects),
                    strict_subset=True,
                )
            except PolicyViolation as exc:
                append_audit_log(
                    event_type="client.revoke_denied",
                    outcome="denied",
                    project_id=existing_projects[0],
                    actor_username=clean_actor,
                    actor_role=clean_role,
                    client_id=clean_id,
                    details={"reason": exc.code},
                    ip_address=ip_address,
                )
                raise ClientRegistryError(
                    exc.detail,
                    code=exc.code,
                    status_code=exc.status_code,
                ) from exc

        execute_rowcount(
            "UPDATE workflow_clients "
            "SET status = 'revoked', connection_state = 'offline', "
            "revoked_by = ?, revoked_at = ?, revoked_reason = ?, updated_at = ? "
            "WHERE client_id = ?",
            (clean_actor, now, clean_reason, now, clean_id),
        )
        updated = fetchone(
            f"SELECT {_CLIENT_SELECT_COLS} FROM workflow_clients WHERE client_id = ?",
            (clean_id,),
        )

    revoked_leases = revoke_leases_for_client(clean_id, include_consumed=True)
    hub = get_client_hub()
    ws_notified = await hub.disconnect_and_revoke(clean_id, reason=clean_reason)

    append_audit_log(
        event_type="client.revoked",
        outcome="ok",
        project_id=existing_projects[0] if existing_projects else None,
        actor_username=clean_actor,
        actor_role=clean_role,
        client_id=clean_id,
        details={
            "reason": clean_reason,
            "revoked_leases": revoked_leases,
            "ws_notified": ws_notified,
        },
        ip_address=ip_address,
    )

    result = hub.sanitize_client_row(updated or {}, capabilities=_fetch_client_capabilities(clean_id), now=now)
    result["revoked_leases"] = revoked_leases
    result["ws_notified"] = ws_notified
    return result


__all__ = [
    "CLIENT_ID_RE",
    "DEFAULT_MAX_CONCURRENCY",
    "HEARTBEAT_ONLINE_WINDOW_SEC",
    "MAX_LONG_POLL_QUEUE_SIZE",
    "ClientConnectionHub",
    "ClientRegistryError",
    "approve_client",
    "get_client",
    "get_client_hub",
    "list_clients",
    "list_effective_capabilities",
    "register_client",
    "revoke_client",
    "update_client_policy",
]
