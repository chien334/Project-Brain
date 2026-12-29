# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Atomic 1-click user offboarding kill switch and active stream cancellation.

Implements INV-05 and Plan §2.9. Revokes all user credentials across the six
credential tables in a single Master DB transaction (``atomic_txn()``), rotates
``mcp_accounts.token`` to an unmatchable ``__revoked__*`` sentinel, records the
``user_offboarded`` audit event atomically, and cancels in-flight SSE/LLM
streams immediately after commit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
import time
from typing import Any, Dict, Optional, Set, Tuple

from ..core.db import db
from . import role_catalog
from .db_tx import atomic_txn, execute_rowcount, fetchone, select_for_update
from .presets import (
    PolicyViolation,
    validate_pm_role_assignment,
    validate_pm_target_scope,
)
from .schema import ensure_gateway_schema

logger = logging.getLogger("gateway.offboarding")

_MAX_REASON_LEN = 500


class ActiveStreamRegistry:
    """Thread-safe registry tracking active in-flight LLM/SSE asyncio tasks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._streams: Dict[str, Tuple[str, Any, Optional[asyncio.AbstractEventLoop]]] = {}
        self._by_user: Dict[str, Set[str]] = {}

    def register(self, username: str, task: "asyncio.Task[Any]") -> str:
        """Register an active stream task for ``username`` and return its stream ID."""
        clean_user = (username or "").strip()
        stream_id = f"str_{secrets.token_hex(12)}"
        loop: Optional[asyncio.AbstractEventLoop] = None
        get_loop = getattr(task, "get_loop", None)
        if callable(get_loop):
            try:
                loop = get_loop()
            except RuntimeError:
                loop = None
        with self._lock:
            self._streams[stream_id] = (clean_user, task, loop)
            self._by_user.setdefault(clean_user, set()).add(stream_id)
        return stream_id

    def unregister(self, stream_id: str) -> None:
        """Remove ``stream_id`` from the registry (idempotent)."""
        with self._lock:
            entry = self._streams.pop(stream_id, None)
            if entry is None:
                return
            username = entry[0]
            user_set = self._by_user.get(username)
            if user_set is not None:
                user_set.discard(stream_id)
                if not user_set:
                    self._by_user.pop(username, None)

    @staticmethod
    def _cancel_task(task: Any, loop: Optional[asyncio.AbstractEventLoop]) -> bool:
        done_fn = getattr(task, "done", None)
        if callable(done_fn):
            try:
                if done_fn():
                    return False
            except Exception:
                return False

        if loop is not None:
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None

            if running_loop is not loop:
                try:
                    if loop.is_closed():
                        return False
                    loop.call_soon_threadsafe(task.cancel)
                    return True
                except RuntimeError:
                    return False

        cancel_fn = getattr(task, "cancel", None)
        if not callable(cancel_fn):
            return False
        try:
            result = cancel_fn()
            return True if result is None else bool(result)
        except Exception as exc:
            logger.debug("ActiveStreamRegistry task cancel failed: %s", exc)
            return False

    def cancel(self, stream_id: str) -> bool:
        """Cancel a single registered stream task; returns True if cancelled."""
        with self._lock:
            entry = self._streams.pop(stream_id, None)
            if entry is None:
                return False
            username, task, loop = entry
            user_set = self._by_user.get(username)
            if user_set is not None:
                user_set.discard(stream_id)
                if not user_set:
                    self._by_user.pop(username, None)
        return self._cancel_task(task, loop)

    def cancel_user(self, username: str) -> int:
        """Cancel all active stream tasks belonging to ``username``."""
        clean_user = (username or "").strip()
        with self._lock:
            stream_ids = list(self._by_user.pop(clean_user, set()))
            entries = [
                self._streams.pop(sid, None)
                for sid in stream_ids
            ]
        cancelled = 0
        for entry in entries:
            if entry is None:
                continue
            _, task, loop = entry
            if self._cancel_task(task, loop):
                cancelled += 1
        return cancelled


active_streams = ActiveStreamRegistry()


def _parse_project_set(raw_projects: Optional[str]) -> Set[str]:
    if not raw_projects:
        return set()
    return {item.strip() for item in str(raw_projects).split(",") if item.strip()}


def _resolve_target_preset(target_row: Dict[str, Any], target_username: str) -> str:
    raw_preset = (target_row.get("role_preset") or "").strip().lower()
    if raw_preset:
        return raw_preset
    prof = fetchone(
        "SELECT primary_persona FROM account_persona_profiles WHERE username = ?",
        (target_username,),
    )
    if prof and prof.get("primary_persona"):
        cand = str(prof["primary_persona"]).strip().lower()
        if cand:
            return cand
    base_role = (target_row.get("role") or "reader").strip().lower()
    if base_role == "admin":
        return "admin"
    if base_role == "reader":
        return "client"
    return "developer"


def _count_other_active_admins(exclude_username: str) -> int:
    row = fetchone(
        """
        SELECT COUNT(*) AS cnt
        FROM mcp_accounts
        WHERE role = 'admin'
          AND COALESCE(NULLIF(status, ''), 'active') = 'active'
          AND username != ?
        """,
        (exclude_username,),
    )
    return int((row or {}).get("cnt") or 0)


def _insert_audit_in_txn(
    event_type: str,
    status: str,
    *,
    actor_username: Optional[str],
    target_username: Optional[str],
    details: Dict[str, Any],
    now: int,
) -> None:
    """Insert an audit log row inside the active transaction without committing."""
    audit_id = f"aud_{secrets.token_hex(12)}"
    db.execute(
        """
        INSERT INTO auth_audit_logs (
            id, event_type, actor_username, target_username,
            ip_address, user_agent, status, details, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            audit_id,
            event_type,
            actor_username,
            target_username,
            None,
            None,
            status,
            json.dumps(details),
            now,
        ),
    )


def offboard_user(
    username: str,
    *,
    actor_username: str,
    actor_role: str,
    actor_persona: str,
    actor_projects: Set[str],
    reason: str = "",
    is_admin: bool,
) -> Dict[str, int]:
    """Execute 1-Click Offboarding Kill Switch for ``username`` (INV-05).

    Runs all database mutations and the ``user_offboarded`` audit record inside
    a single ``atomic_txn()``, then cancels all in-flight SSE/LLM streams via
    ``active_streams.cancel_user(username)`` after commit.
    """
    from ..server.routes.auth import _log_audit, ensure_auth_schema

    target_username = (username or "").strip()
    actor_user = (actor_username or "").strip()
    eff_role = (actor_role or "").strip().lower()
    eff_persona = (actor_persona or "").strip().lower()
    clean_reason = (reason or "").strip()[:_MAX_REASON_LEN] or None

    if not target_username:
        raise PolicyViolation(400, "invalid_username", "Target username is required.")

    # Ensure schemas before entering atomic_txn() so DDL commits cannot split the tx.
    ensure_auth_schema()
    ensure_gateway_schema()

    try:
        with atomic_txn():
            if is_admin:
                if eff_role != "admin":
                    raise PolicyViolation(
                        403,
                        "role_escalation_denied",
                        "Admin role is required for admin offboarding.",
                    )
            else:
                if eff_persona != "pm":
                    raise PolicyViolation(
                        403,
                        "role_escalation_denied",
                        "Only admin or PM accounts may offboard users.",
                    )
                if target_username == actor_user:
                    raise PolicyViolation(
                        403,
                        "self_offboard_denied",
                        "PM cannot offboard their own account.",
                    )

            target = select_for_update(
                """
                SELECT username, role, status, allowed_projects, role_preset
                FROM mcp_accounts
                WHERE username = ?
                """,
                (target_username,),
            )
            if not target:
                raise PolicyViolation(
                    404,
                    "account_not_found",
                    f"Account '{target_username}' not found.",
                )

            target_role = (target.get("role") or "reader").strip().lower()
            target_status = (target.get("status") or "active").strip().lower()

            if is_admin:
                if (
                    target_role == "admin"
                    and target_status == "active"
                    and _count_other_active_admins(target_username) == 0
                ):
                    raise PolicyViolation(
                        400,
                        "last_admin_protected",
                        "Cannot offboard the last active admin account.",
                    )
                if target_username == actor_user:
                    raise PolicyViolation(
                        400,
                        "self_offboard_denied",
                        "Administrators cannot offboard their own account.",
                    )
            else:
                if target_role == "admin":
                    raise PolicyViolation(
                        403,
                        "role_escalation_denied",
                        "PM cannot offboard an admin account.",
                    )
                target_preset = _resolve_target_preset(target, target_username)
                try:
                    spec = role_catalog.resolve_role_spec(target_preset)
                except PolicyViolation:
                    spec = None
                if spec is not None:
                    resolved_role_id = str(spec.get("role_id") or "").strip().lower()
                    if (
                        not bool(spec.get("creatable_by_pm"))
                        or resolved_role_id in ("admin", "pm", "auditor")
                    ):
                        raise PolicyViolation(
                            403,
                            "role_escalation_denied",
                            f"PM cannot offboard role '{target_preset}'.",
                        )
                else:
                    validate_pm_role_assignment(eff_role, eff_persona, target_preset)
                target_projects = _parse_project_set(target.get("allowed_projects"))
                validate_pm_target_scope(
                    actor_projects or set(),
                    target_projects,
                    strict_subset=True,
                )

            now = int(time.time())
            revoked_token = f"__revoked__{secrets.token_hex(24)}"

            # INV-05 Step 2: disable account and rotate primary token to revoked sentinel
            db.execute(
                """
                UPDATE mcp_accounts
                SET status = 'disabled',
                    token = ?,
                    disabled_at = ?,
                    disabled_by = ?,
                    disabled_reason = ?,
                    updated_at = ?
                WHERE username = ?
                """,
                (
                    revoked_token,
                    now,
                    actor_user or None,
                    clean_reason,
                    now,
                    target_username,
                ),
            )

            # INV-05 Steps 3-8: revoke/invalidate all credential tables atomically
            sessions_revoked = execute_rowcount(
                "UPDATE auth_sessions SET revoked_at = ? "
                "WHERE username = ? AND revoked_at IS NULL",
                (now, target_username),
            )
            api_keys_revoked = execute_rowcount(
                "UPDATE auth_api_keys SET revoked_at = ? "
                "WHERE username = ? AND revoked_at IS NULL",
                (now, target_username),
            )
            refresh_tokens_revoked = execute_rowcount(
                "UPDATE oauth_refresh_tokens SET revoked_at = ? "
                "WHERE username = ? AND revoked_at IS NULL",
                (now, target_username),
            )
            gateway_keys_revoked = execute_rowcount(
                "UPDATE gateway_keys SET revoked_at = ? "
                "WHERE username = ? AND revoked_at IS NULL",
                (now, target_username),
            )
            oauth_codes_invalidated = execute_rowcount(
                "UPDATE oauth_codes SET consumed_at = ? "
                "WHERE username = ? AND consumed_at IS NULL",
                (now, target_username),
            )
            device_codes_denied = execute_rowcount(
                "UPDATE oauth_device_codes SET status = 'denied', decided_at = ? "
                "WHERE username = ? AND consumed_at IS NULL "
                "AND status IN ('pending', 'approved')",
                (now, target_username),
            )

            counts: Dict[str, int] = {
                "sessions_revoked": sessions_revoked,
                "api_keys_revoked": api_keys_revoked,
                "refresh_tokens_revoked": refresh_tokens_revoked,
                "gateway_keys_revoked": gateway_keys_revoked,
                "oauth_codes_invalidated": oauth_codes_invalidated,
                "device_codes_denied": device_codes_denied,
            }

            # INV-05 Step 9: record audit event inside the same transaction
            _insert_audit_in_txn(
                "user_offboarded",
                "success",
                actor_username=actor_user or None,
                target_username=target_username,
                details={
                    **counts,
                    "reason": clean_reason,
                    "is_admin": bool(is_admin),
                },
                now=now,
            )
    except PolicyViolation as exc:
        _log_audit(
            exc.code,
            "denied",
            actor_username=actor_user or None,
            target_username=target_username,
            details={
                "code": exc.code,
                "status_code": exc.status_code,
                "detail": exc.detail,
                "is_admin": bool(is_admin),
            },
        )
        raise

    # INV-05 Step 10: cancel in-flight SSE/LLM streams only after DB commit succeeds
    active_streams_cancelled = active_streams.cancel_user(target_username)
    counts["active_streams_cancelled"] = active_streams_cancelled
    return counts
