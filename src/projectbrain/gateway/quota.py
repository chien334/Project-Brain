# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Sliding-window RPM/TPM quotas and atomic daily token accounting.

Implements INV-04 and INV-09 / Plan §2.8:
- In-memory, thread-safe 60-second sliding windows for per-request RPM and
  token-per-minute (TPM) limits, keyed by ``(username, project_id)``.
- Daily user and project-aggregate token ceilings backed by the Master DB
  ``gateway_usage_daily`` table (UTC day bucket ``YYYY-MM-DD``).
- Dual-dialect (SQLite 3 / PostgreSQL 16) atomic upsert through
  :mod:`projectbrain.gateway.db_tx`.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, Optional, Tuple

from .db_tx import atomic_txn, execute_rowcount, fetchone
from .schema import ensure_gateway_schema

__all__ = [
    "QuotaExceeded",
    "check_rpm",
    "preflight",
    "project_tokens_today",
    "reconcile_tpm",
    "record_usage",
    "reserve_tpm",
    "reset_limiters",
    "tokens_used_today",
    "utc_today",
]

_WINDOW_SECONDS = 60.0

_BLOCKED_STATUSES = frozenset(
    {
        "blocked",
        "secret_blocked",
        "dlp_blocked",
        "rate_limited",
        "quota_exceeded",
        "project_quota_exceeded",
        "queue_full",
        "rejected",
        "denied",
        "forbidden",
    }
)
_ERROR_STATUSES = frozenset(
    {
        "error",
        "failed",
        "failure",
        "timeout",
        "upstream_timeout",
        "upstream_error",
        "queue_timeout",
    }
)


class QuotaExceeded(Exception):
    """Raised when an RPM, TPM, daily-token, or project-aggregate quota is hit."""

    def __init__(self, code: str, retry_after: int = 1, message: Optional[str] = None) -> None:
        self.code: str = str(code)
        self.retry_after: int = max(1, int(retry_after))
        super().__init__(
            message
            or f"Quota exceeded: {self.code} (retry after {self.retry_after}s)"
        )


_limiter_lock = threading.Lock()
_rpm_windows: Dict[Tuple[str, ...], Deque[float]] = {}
_tpm_windows: Dict[Tuple[str, ...], Deque[Tuple[float, int]]] = {}


def reset_limiters() -> None:
    """Clear all in-memory RPM/TPM sliding windows (intended for tests)."""
    with _limiter_lock:
        _rpm_windows.clear()
        _tpm_windows.clear()


def _coerce_key(key: Any) -> Tuple[str, ...]:
    if isinstance(key, (tuple, list)):
        return tuple("" if part is None else str(part) for part in key)
    return ("" if key is None else str(key),)


def _clean_text(value: Any) -> str:
    return "" if value is None else str(value)


def utc_today() -> str:
    """Return the current UTC day bucket as ``YYYY-MM-DD``."""
    return datetime.now(timezone.utc).date().isoformat()


def _seconds_until_utc_midnight() -> int:
    now = datetime.now(timezone.utc)
    tomorrow = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return max(1, int(math.ceil((tomorrow - now).total_seconds())))


def tokens_used_today(username: str, project_id: str) -> int:
    """Sum ``total_tokens`` for ``username`` in ``project_id`` on the UTC day."""
    ensure_gateway_schema()
    row = fetchone(
        "SELECT COALESCE(SUM(total_tokens), 0) AS total "
        "FROM gateway_usage_daily "
        "WHERE usage_date = ? AND username = ? AND project_id = ?",
        (utc_today(), _clean_text(username), _clean_text(project_id)),
    )
    return int((row or {}).get("total") or 0)


def project_tokens_today(project_id: str) -> int:
    """Sum ``total_tokens`` across all users in ``project_id`` on the UTC day."""
    ensure_gateway_schema()
    row = fetchone(
        "SELECT COALESCE(SUM(total_tokens), 0) AS total "
        "FROM gateway_usage_daily "
        "WHERE usage_date = ? AND project_id = ?",
        (utc_today(), _clean_text(project_id)),
    )
    return int((row or {}).get("total") or 0)


# ---------------------------------------------------------------------------
# Sliding-window helpers (caller must hold _limiter_lock)
# ---------------------------------------------------------------------------


def _prune_rpm_locked(dq: Optional[Deque[float]], now: float) -> None:
    if not dq:
        return
    cutoff = now - _WINDOW_SECONDS
    while dq and dq[0] <= cutoff:
        dq.popleft()


def _prune_tpm_locked(
    dq: Optional[Deque[Tuple[float, int]]], now: float
) -> None:
    if not dq:
        return
    cutoff = now - _WINDOW_SECONDS
    while dq and dq[0][0] <= cutoff:
        dq.popleft()


def _rpm_retry_after_locked(
    dq: Optional[Deque[float]], limit: Optional[int], now: float
) -> Optional[int]:
    """Return retry-after seconds if RPM limit is hit, else ``None``."""
    _prune_rpm_locked(dq, now)
    if limit is None:
        return None
    limit = int(limit)
    if limit <= 0:
        if dq:
            return max(1, int(math.ceil(dq[0] + _WINDOW_SECONDS - now)))
        return max(1, int(math.ceil(_WINDOW_SECONDS)))
    if dq and len(dq) >= limit:
        return max(1, int(math.ceil(dq[0] + _WINDOW_SECONDS - now)))
    return None


def _tpm_retry_after_locked(
    dq: Optional[Deque[Tuple[float, int]]],
    estimated: int,
    limit: Optional[int],
    now: float,
) -> Optional[int]:
    """Return retry-after seconds if TPM limit is hit, else ``None``."""
    _prune_tpm_locked(dq, now)
    if limit is None:
        return None
    limit = int(limit)
    current = sum(tokens for _, tokens in dq) if dq else 0
    if current + estimated <= limit:
        return None
    needed = current + estimated - limit
    if needed <= 0:
        return None
    freed = 0
    for ts, tokens in dq or ():
        freed += tokens
        if freed >= needed:
            return max(1, int(math.ceil(ts + _WINDOW_SECONDS - now)))
    return max(1, int(math.ceil(_WINDOW_SECONDS)))


def _maybe_cleanup_locked(now: float) -> None:
    """Bound memory for idle tracker maps."""
    if len(_rpm_windows) <= 10_000 and len(_tpm_windows) <= 10_000:
        return
    cutoff = now - _WINDOW_SECONDS
    if len(_rpm_windows) > 10_000:
        stale = [
            k
            for k, dq in _rpm_windows.items()
            if not dq or dq[-1] <= cutoff
        ]
        for k in stale:
            _rpm_windows.pop(k, None)
    if len(_tpm_windows) > 10_000:
        stale_tpm = [
            k
            for k, dq in _tpm_windows.items()
            if not dq or dq[-1][0] <= cutoff
        ]
        for k in stale_tpm:
            _tpm_windows.pop(k, None)


def check_rpm(key: Tuple[str, str], limit: Optional[int]) -> None:
    """Enforce a 60-second sliding-window request-per-minute limit."""
    if limit is None:
        return
    normalized = _coerce_key(key)
    now = time.monotonic()
    with _limiter_lock:
        dq = _rpm_windows.get(normalized)
        retry_after = _rpm_retry_after_locked(dq, limit, now)
        if retry_after is not None:
            if dq is not None and not dq:
                _rpm_windows.pop(normalized, None)
            raise QuotaExceeded("rpm_limit", retry_after)
        if dq is None:
            dq = deque()
            _rpm_windows[normalized] = dq
        dq.append(now)
        _maybe_cleanup_locked(now)


def reserve_tpm(key: Tuple[str, str], estimated: int, limit: Optional[int]) -> None:
    """Reserve estimated tokens against a 60-second rolling TPM window."""
    est = max(0, int(estimated or 0))
    if limit is None:
        return
    normalized = _coerce_key(key)
    now = time.monotonic()
    with _limiter_lock:
        dq = _tpm_windows.get(normalized)
        retry_after = _tpm_retry_after_locked(dq, est, limit, now)
        if retry_after is not None:
            if dq is not None and not dq:
                _tpm_windows.pop(normalized, None)
            raise QuotaExceeded("tpm_limit", retry_after)
        if est > 0:
            if dq is None:
                dq = deque()
                _tpm_windows[normalized] = dq
            dq.append((now, est))
        elif dq is not None and not dq:
            _tpm_windows.pop(normalized, None)
        _maybe_cleanup_locked(now)


def reconcile_tpm(key: Tuple[str, str], estimated: int, actual: int) -> None:
    """Reconcile a TPM reservation with the actual ``total_tokens`` used."""
    est = max(0, int(estimated or 0))
    act = max(0, int(actual or 0))
    normalized = _coerce_key(key)
    now = time.monotonic()
    with _limiter_lock:
        dq = _tpm_windows.get(normalized)
        if dq is not None:
            _prune_tpm_locked(dq, now)
            if not dq:
                dq = None
                _tpm_windows.pop(normalized, None)
        if dq is None:
            if act > 0:
                dq = deque([(now, act)])
                _tpm_windows[normalized] = dq
        else:
            match_idx = -1
            for idx in range(len(dq) - 1, -1, -1):
                if dq[idx][1] == est:
                    match_idx = idx
                    break
            if match_idx >= 0:
                ts, _ = dq[match_idx]
                if act == 0:
                    del dq[match_idx]
                else:
                    dq[match_idx] = (ts, act)
            elif act > 0:
                dq.append((now, act))
            if not dq:
                _tpm_windows.pop(normalized, None)
        _maybe_cleanup_locked(now)


def _effective_limit(
    user_policy: Dict[str, Any],
    project_policy: Dict[str, Any],
    user_key: str,
    project_key: str,
) -> Optional[int]:
    value = user_policy.get(user_key)
    if value is not None and not isinstance(value, bool):
        return int(value)
    cap = project_policy.get(project_key)
    if cap is not None and not isinstance(cap, bool):
        return int(cap)
    return None


def preflight(
    username: str,
    project_id: str,
    user_policy: Dict[str, Any],
    project_policy: Dict[str, Any],
    estimated_prompt_tokens: int,
) -> None:
    """Enforce RPM, TPM, user daily, and project-aggregate token ceilings.

    Raises :class:`QuotaExceeded` with ``.code`` one of ``rpm_limit``,
    ``tpm_limit``, ``daily_token_limit`` or ``project_quota_exceeded``.
    """
    up = user_policy or {}
    pp = project_policy or {}
    est = max(0, int(estimated_prompt_tokens or 0))

    rpm_limit = _effective_limit(up, pp, "rpm_limit", "max_rpm_limit")
    tpm_limit = _effective_limit(up, pp, "tpm_limit", "max_tpm_limit")
    daily_limit = _effective_limit(
        up, pp, "daily_token_limit", "max_daily_token_limit"
    )
    project_daily_limit = pp.get("project_daily_token_limit")
    if project_daily_limit is not None and not isinstance(project_daily_limit, bool):
        project_daily_limit = int(project_daily_limit)
    else:
        project_daily_limit = None

    # Daily per-user and aggregate project caps run first so denied requests
    # do not consume the RPM/TPM windows.
    if daily_limit is not None:
        used = tokens_used_today(username, project_id)
        if used + est > daily_limit:
            raise QuotaExceeded(
                "daily_token_limit", _seconds_until_utc_midnight()
            )
    if project_daily_limit is not None:
        project_used = project_tokens_today(project_id)
        if project_used + est > project_daily_limit:
            raise QuotaExceeded(
                "project_quota_exceeded", _seconds_until_utc_midnight()
            )

    if rpm_limit is None and tpm_limit is None:
        return

    normalized = _coerce_key((username, project_id))
    now = time.monotonic()
    with _limiter_lock:
        rpm_dq = _rpm_windows.get(normalized)
        tpm_dq = _tpm_windows.get(normalized)

        rpm_retry = (
            _rpm_retry_after_locked(rpm_dq, rpm_limit, now)
            if rpm_limit is not None
            else None
        )
        if rpm_retry is not None:
            if rpm_dq is not None and not rpm_dq:
                _rpm_windows.pop(normalized, None)
            raise QuotaExceeded("rpm_limit", rpm_retry)

        tpm_retry = (
            _tpm_retry_after_locked(tpm_dq, est, tpm_limit, now)
            if tpm_limit is not None
            else None
        )
        if tpm_retry is not None:
            if tpm_dq is not None and not tpm_dq:
                _tpm_windows.pop(normalized, None)
            raise QuotaExceeded("tpm_limit", tpm_retry)

        if rpm_limit is not None:
            if rpm_dq is None:
                rpm_dq = deque()
                _rpm_windows[normalized] = rpm_dq
            rpm_dq.append(now)
        if tpm_limit is not None and est > 0:
            if tpm_dq is None:
                tpm_dq = deque()
                _tpm_windows[normalized] = tpm_dq
            tpm_dq.append((now, est))
        _maybe_cleanup_locked(now)


def record_usage(
    usage_date: str,
    username: str,
    project_id: str,
    model_alias: str,
    *,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    status: str,
) -> None:
    """Atomically upsert daily token counters for one usage bucket."""
    ensure_gateway_schema()
    p_tokens = max(0, int(prompt_tokens or 0))
    c_tokens = max(0, int(completion_tokens or 0))
    t_tokens = max(0, int(total_tokens or 0))
    status_norm = str(status or "").strip().lower()
    blocked = 1 if status_norm in _BLOCKED_STATUSES else 0
    error = 1 if status_norm in _ERROR_STATUSES else 0
    now = int(time.time())

    params: Tuple[Any, ...] = (
        _clean_text(usage_date),
        _clean_text(username),
        _clean_text(project_id),
        _clean_text(model_alias),
        1,
        blocked,
        error,
        p_tokens,
        c_tokens,
        t_tokens,
        now,
    )
    with atomic_txn():
        execute_rowcount(
            "INSERT INTO gateway_usage_daily ("
            "usage_date, username, project_id, model_alias, "
            "request_count, blocked_count, error_count, "
            "prompt_tokens, completion_tokens, total_tokens, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(usage_date, username, project_id, model_alias) "
            "DO UPDATE SET "
            "request_count = gateway_usage_daily.request_count + EXCLUDED.request_count, "
            "blocked_count = gateway_usage_daily.blocked_count + EXCLUDED.blocked_count, "
            "error_count = gateway_usage_daily.error_count + EXCLUDED.error_count, "
            "prompt_tokens = gateway_usage_daily.prompt_tokens + EXCLUDED.prompt_tokens, "
            "completion_tokens = gateway_usage_daily.completion_tokens + EXCLUDED.completion_tokens, "
            "total_tokens = gateway_usage_daily.total_tokens + EXCLUDED.total_tokens, "
            "updated_at = EXCLUDED.updated_at",
            params,
        )
