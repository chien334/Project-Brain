"""Per-upstream fair concurrency queue, registry, and health probes (INV-09).

Implements plan Section 2.7: round-robin per-user fairness with disconnect
cancellation, a Master DB-backed ``UpstreamRegistry`` with masked API keys,
and an internal-only async health probe using ``httpx.AsyncClient`` with
redirects and environment proxy trust disabled.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

import httpx

from ..server.security_guards import decrypt_secret
from .db_tx import fetchall
from .validators import revalidate_upstream_before_connect

logger = logging.getLogger("gateway.upstream_pool")


class QueueFullError(Exception):
    """Raised when an upstream wait queue has reached ``max_queue_size``."""


class UserQueueFullError(QueueFullError):
    """Raised when a user's queued waiters reach ``max_queued_per_user``."""

    def __init__(
        self,
        message: str = "User concurrency queue limit exceeded.",
        *,
        queued: int = 0,
        limit: int = 0,
        retry_after: int = 5,
    ) -> None:
        super().__init__(message)
        self.code = "user_queue_limit_exceeded"
        self.queued = max(0, int(queued))
        self.limit = max(0, int(limit))
        self.retry_after = max(1, int(retry_after))


class SpamBurstError(QueueFullError):
    """Raised when a user violates ``min_request_interval_ms`` cooldown."""

    def __init__(
        self,
        message: str = "Request cooldown interval exceeded.",
        *,
        min_interval_ms: int = 0,
        retry_after: int = 1,
    ) -> None:
        super().__init__(message)
        self.code = "request_cooldown_exceeded"
        self.min_interval_ms = max(0, int(min_interval_ms))
        self.retry_after = max(1, int(retry_after))


class QueueTimeoutError(Exception):
    """Raised when a waiter exceeds ``queue_timeout_seconds``."""


@dataclass
class UpstreamProbe:
    healthy: bool
    models: List[str]
    error: Optional[str]
    latency_ms: int


@dataclass
class QueueTicket:
    """Proof of an acquired upstream concurrency slot."""

    user_key: str
    ticket_id: str = field(default_factory=lambda: f"qt_{secrets.token_hex(12)}")
    acquired_at: float = field(default_factory=time.monotonic)
    waited_ms: int = 0
    released: bool = False


@dataclass
class _Waiter:
    user_key: str
    future: "asyncio.Future[QueueTicket]"
    cancel_event: Optional[asyncio.Event]
    enqueued_at: float
    user_max_concurrent: int = 2
    queued: bool = True
    granted: bool = False
    ticket: Optional[QueueTicket] = None


class FairConcurrencyQueue:
    """Bounded per-upstream concurrency queue with per-user round-robin fairness.

    The queue is intentionally single-event-loop safe (Option A runs uvicorn
    with ``--workers 1``). Waiters are grouped into per-user FIFO buckets and
    served round-robin so one user cannot starve teammates.
    """

    def __init__(
        self,
        max_concurrent: int,
        max_queue_size: int,
        queue_timeout_seconds: float,
        *,
        max_concurrent_per_user: int = 2,
        max_queued_per_user: int = 5,
        min_request_interval_ms: int = 0,
    ) -> None:
        self._max_concurrent = max(1, int(max_concurrent))
        self._max_queue_size = max(0, int(max_queue_size))
        self._queue_timeout_seconds = max(0.0, float(queue_timeout_seconds))
        self._max_concurrent_per_user = max(1, int(max_concurrent_per_user))
        self._max_queued_per_user = max(0, int(max_queued_per_user))
        self._min_request_interval_ms = max(0, int(min_request_interval_ms))
        self._active_tickets: Set[str] = set()
        self._active_by_user: Dict[str, int] = {}
        self._last_req_ms: Dict[str, float] = {}
        self._spam_rejected_total: int = 0
        self._buckets: Dict[str, Deque[_Waiter]] = {}
        self._ring: Deque[str] = deque()
        self._queued_waiters = 0
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    @property
    def max_queue_size(self) -> int:
        return self._max_queue_size

    @property
    def queue_timeout_seconds(self) -> float:
        return self._queue_timeout_seconds

    @property
    def max_concurrent_per_user(self) -> int:
        return self._max_concurrent_per_user

    @property
    def max_queued_per_user(self) -> int:
        return self._max_queued_per_user

    @property
    def min_request_interval_ms(self) -> int:
        return self._min_request_interval_ms

    def configure(
        self,
        *,
        max_concurrent: Optional[int] = None,
        max_queue_size: Optional[int] = None,
        queue_timeout_seconds: Optional[float] = None,
        max_concurrent_per_user: Optional[int] = None,
        max_queued_per_user: Optional[int] = None,
        min_request_interval_ms: Optional[int] = None,
    ) -> None:
        """Dynamically update queue limits without dropping in-flight tickets."""
        prev_max = self._max_concurrent
        if max_concurrent is not None:
            self._max_concurrent = max(1, int(max_concurrent))
        if max_queue_size is not None:
            self._max_queue_size = max(0, int(max_queue_size))
        if queue_timeout_seconds is not None:
            self._queue_timeout_seconds = max(0.0, float(queue_timeout_seconds))
        if max_concurrent_per_user is not None:
            self._max_concurrent_per_user = max(1, int(max_concurrent_per_user))
        if max_queued_per_user is not None:
            self._max_queued_per_user = max(0, int(max_queued_per_user))
        if min_request_interval_ms is not None:
            self._min_request_interval_ms = max(0, int(min_request_interval_ms))

        if self._max_concurrent > prev_max and self._queued_waiters > 0:
            loop = self._loop
            if loop is not None and not loop.is_closed():
                try:
                    running = asyncio.get_running_loop()
                except RuntimeError:
                    running = None
                if running is loop:
                    self._drain_grants()
                else:
                    with contextlib.suppress(RuntimeError):
                        loop.call_soon_threadsafe(self._drain_grants)

    @staticmethod
    def _new_ticket(user_key: str, *, waited_ms: int = 0) -> QueueTicket:
        return QueueTicket(
            user_key=user_key,
            acquired_at=time.monotonic(),
            waited_ms=max(0, int(waited_ms)),
        )

    def _record_accepted_request(self, user_key: str, now_ms: float) -> None:
        if len(self._last_req_ms) >= 10000 and user_key not in self._last_req_ms:
            oldest_key = min(self._last_req_ms, key=self._last_req_ms.__getitem__)
            self._last_req_ms.pop(oldest_key, None)
        self._last_req_ms[user_key] = now_ms

    def _active_queued_count(self, user_key: str) -> int:
        bucket = self._buckets.get(user_key)
        if not bucket:
            return 0
        return sum(1 for w in bucket if not w.granted and not w.future.done())

    def _has_eligible_waiter(self) -> bool:
        for user_key in self._ring:
            bucket = self._buckets.get(user_key)
            if not bucket:
                continue
            user_active = self._active_by_user.get(user_key, 0)
            for waiter in bucket:
                if waiter.granted or waiter.future.done():
                    continue
                if user_active < min(waiter.user_max_concurrent, self._max_concurrent):
                    return True
                break
        return False

    def _mark_ticket_active(self, ticket: QueueTicket) -> None:
        self._active_tickets.add(ticket.ticket_id)
        self._active_by_user[ticket.user_key] = (
            self._active_by_user.get(ticket.user_key, 0) + 1
        )

    def _enqueue(self, waiter: _Waiter) -> None:
        bucket = self._buckets.get(waiter.user_key)
        if bucket is None:
            bucket = deque()
            self._buckets[waiter.user_key] = bucket
            self._ring.append(waiter.user_key)
        bucket.append(waiter)
        waiter.queued = True
        self._queued_waiters += 1

    def _remove_queued_waiter(self, waiter: _Waiter) -> None:
        if not waiter.queued:
            return
        waiter.queued = False
        self._queued_waiters = max(0, self._queued_waiters - 1)
        bucket = self._buckets.get(waiter.user_key)
        if bucket is None:
            return
        with contextlib.suppress(ValueError):
            bucket.remove(waiter)
        if not bucket:
            self._buckets.pop(waiter.user_key, None)
            with contextlib.suppress(ValueError):
                self._ring.remove(waiter.user_key)

    def _dequeue_next(self) -> Optional[_Waiter]:
        total = len(self._ring)
        for _ in range(total):
            if not self._ring:
                return None
            user_key = self._ring[0]
            bucket = self._buckets.get(user_key)
            while bucket and (bucket[0].granted or bucket[0].future.done()):
                stale = bucket.popleft()
                if stale.queued:
                    stale.queued = False
                    self._queued_waiters = max(0, self._queued_waiters - 1)
            if not bucket:
                self._ring.popleft()
                self._buckets.pop(user_key, None)
                continue

            head = bucket[0]
            user_active = self._active_by_user.get(user_key, 0)
            if user_active >= min(head.user_max_concurrent, self._max_concurrent):
                # User is already at their per-user concurrency cap; check other users.
                self._ring.rotate(-1)
                continue

            waiter = bucket.popleft()
            if bucket:
                # Rotate this user to the back of the round-robin ring.
                self._ring.rotate(-1)
            else:
                self._ring.popleft()
                self._buckets.pop(user_key, None)

            waiter.queued = False
            self._queued_waiters = max(0, self._queued_waiters - 1)
            return waiter
        return None

    def _drain_grants(self) -> None:
        while (
            len(self._active_tickets) < self._max_concurrent
            and self._queued_waiters > 0
        ):
            waiter = self._dequeue_next()
            if waiter is None:
                break
            waited_ms = max(0, int((time.monotonic() - waiter.enqueued_at) * 1000))
            ticket = self._new_ticket(waiter.user_key, waited_ms=waited_ms)
            self._mark_ticket_active(ticket)
            waiter.granted = True
            waiter.ticket = ticket
            if not waiter.future.done():
                waiter.future.set_result(ticket)
            else:
                self._release_ticket(ticket)

    def _abort_waiter(self, waiter: _Waiter) -> None:
        if waiter.granted:
            if waiter.ticket is not None:
                self._release_ticket(waiter.ticket)
            return
        self._remove_queued_waiter(waiter)

    async def _wait_for_turn(
        self,
        waiter: _Waiter,
        loop: asyncio.AbstractEventLoop,
    ) -> QueueTicket:
        future = waiter.future
        cancel_event = waiter.cancel_event
        timeout = self._queue_timeout_seconds

        if future.done():
            if future.cancelled():
                raise QueueTimeoutError("Timed out waiting for upstream concurrency slot.")
            return future.result()

        if cancel_event is None:
            try:
                return await asyncio.wait_for(future, timeout=timeout)
            except asyncio.TimeoutError as exc:
                if waiter.granted and future.done() and not future.cancelled():
                    return future.result()
                raise QueueTimeoutError(
                    "Timed out waiting for upstream concurrency slot."
                ) from exc
            except asyncio.CancelledError:
                raise

        if cancel_event.is_set():
            raise asyncio.CancelledError()

        cancel_task = loop.create_task(cancel_event.wait())
        try:
            done, _pending = await asyncio.wait(
                {future, cancel_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if not cancel_task.done():
                cancel_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await cancel_task

        if not done:
            if waiter.granted and future.done() and not future.cancelled():
                if cancel_event.is_set():
                    raise asyncio.CancelledError()
                return future.result()
            raise QueueTimeoutError("Timed out waiting for upstream concurrency slot.")

        if future in done:
            if future.cancelled():
                raise asyncio.CancelledError()
            ticket = future.result()
            if cancel_event.is_set():
                # Cancellation won the race; abort handler returns the slot.
                raise asyncio.CancelledError()
            return ticket

        # cancel_task completed: the cancel event was set.
        raise asyncio.CancelledError()

    async def acquire(
        self,
        user_key: str,
        cancel_event: Optional[asyncio.Event] = None,
        *,
        max_concurrent_per_user: Optional[int] = None,
        max_queued_per_user: Optional[int] = None,
        min_request_interval_ms: Optional[int] = None,
    ) -> QueueTicket:
        """Acquire a slot or wait fairly.

        Raises ``SpamBurstError`` (cooldown), ``UserQueueFullError`` (per-user queue cap),
        ``QueueFullError`` (global queue full), or ``QueueTimeoutError``.

        If ``cancel_event`` is set before or while queued, the waiter is removed
        immediately and ``asyncio.CancelledError`` is raised.
        """
        key = str(user_key) if user_key is not None else "anonymous"
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError()

        eff_max_concurrent_per_user = (
            max(1, int(max_concurrent_per_user))
            if max_concurrent_per_user is not None
            else self._max_concurrent_per_user
        )
        eff_max_concurrent_per_user = min(
            eff_max_concurrent_per_user, self._max_concurrent
        )
        eff_max_queued_per_user = (
            max(0, int(max_queued_per_user))
            if max_queued_per_user is not None
            else self._max_queued_per_user
        )
        eff_min_interval_ms = (
            max(0, int(min_request_interval_ms))
            if min_request_interval_ms is not None
            else self._min_request_interval_ms
        )

        now_ms = time.monotonic() * 1000.0
        if eff_min_interval_ms > 0:
            last_ms = self._last_req_ms.get(key)
            if last_ms is not None:
                elapsed_ms = now_ms - last_ms
                if elapsed_ms < eff_min_interval_ms:
                    self._spam_rejected_total += 1
                    remaining_ms = eff_min_interval_ms - elapsed_ms
                    retry_after = max(1, math.ceil(remaining_ms / 1000.0))
                    raise SpamBurstError(
                        f"Request cooldown exceeded; minimum interval is {eff_min_interval_ms}ms.",
                        min_interval_ms=eff_min_interval_ms,
                        retry_after=retry_after,
                    )

        loop = asyncio.get_running_loop()
        self._loop = loop

        user_active = self._active_by_user.get(key, 0)
        # Fast path: global free slot, user below per-user cap, and no eligible waiter ahead.
        if (
            len(self._active_tickets) < self._max_concurrent
            and user_active < eff_max_concurrent_per_user
            and not self._has_eligible_waiter()
        ):
            self._record_accepted_request(key, now_ms)
            ticket = self._new_ticket(key, waited_ms=0)
            self._mark_ticket_active(ticket)
            return ticket

        if self._queued_waiters >= self._max_queue_size:
            raise QueueFullError("Upstream concurrency queue is full.")

        user_queued = self._active_queued_count(key)
        if user_queued >= eff_max_queued_per_user:
            self._spam_rejected_total += 1
            raise UserQueueFullError(
                f"User concurrency queue limit exceeded ({user_queued}/{eff_max_queued_per_user}).",
                queued=user_queued,
                limit=eff_max_queued_per_user,
                retry_after=5,
            )

        self._record_accepted_request(key, now_ms)
        waiter = _Waiter(
            user_key=key,
            future=loop.create_future(),
            cancel_event=cancel_event,
            enqueued_at=time.monotonic(),
            user_max_concurrent=eff_max_concurrent_per_user,
        )
        self._enqueue(waiter)
        # Handles any slot that became available while waiters existed.
        self._drain_grants()

        try:
            return await self._wait_for_turn(waiter, loop)
        except BaseException:
            self._abort_waiter(waiter)
            if not waiter.future.done():
                waiter.future.cancel()
            raise

    def _release_ticket(self, ticket: QueueTicket) -> None:
        ticket_id = getattr(ticket, "ticket_id", "")
        if ticket_id not in self._active_tickets:
            return
        self._active_tickets.remove(ticket_id)
        remaining = self._active_by_user.get(ticket.user_key, 0) - 1
        if remaining > 0:
            self._active_by_user[ticket.user_key] = remaining
        else:
            self._active_by_user.pop(ticket.user_key, None)
        ticket.released = True
        self._drain_grants()

    def release(self, ticket: QueueTicket) -> None:
        """Release a previously acquired ticket (idempotent)."""
        if ticket is None:
            return
        self._release_ticket(ticket)

    def snapshot(self) -> Dict[str, Any]:
        queued_by_user: Dict[str, int] = {}
        for user_key, bucket in self._buckets.items():
            cnt = sum(1 for w in bucket if not w.granted and not w.future.done())
            if cnt > 0:
                queued_by_user[user_key] = cnt
        return {
            "active_slots": len(self._active_tickets),
            "max_concurrent_requests": self._max_concurrent,
            "max_concurrent_per_user": self._max_concurrent_per_user,
            "queued_waiters": self._queued_waiters,
            "max_queue_size": self._max_queue_size,
            "max_queued_per_user": self._max_queued_per_user,
            "min_request_interval_ms": self._min_request_interval_ms,
            "users_waiting": len(self._buckets),
            "active_by_user": dict(self._active_by_user),
            "queued_by_user": queued_by_user,
            "spam_rejected_total": self._spam_rejected_total,
        }


def _to_int(value: Any, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _decrypt_api_key(api_key_enc: Any) -> Optional[str]:
    if not api_key_enc:
        return None
    try:
        return decrypt_secret(str(api_key_enc))
    except Exception as exc:
        logger.warning("Failed to decrypt upstream API key: %s", type(exc).__name__)
        return None


def _mask_api_key(api_key: Optional[str]) -> Optional[str]:
    if not api_key:
        return None
    if len(api_key) > 8:
        return f"{api_key[:4]}••••{api_key[-4:]}"
    return "••••••••"


class UpstreamRegistry:
    """In-memory cache of ``gateway_upstreams`` rows with per-upstream queues."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._upstreams: Dict[str, Dict[str, Any]] = {}
        self._queues: Dict[str, FairConcurrencyQueue] = {}
        self._queue_signatures: Dict[str, Tuple[int, int, float, int, int, int]] = {}

    def reload_from_db(self) -> int:
        """Reload all upstream rows from the Master DB; returns row count."""
        try:
            rows = fetchall(
                "SELECT * FROM gateway_upstreams "
                "ORDER BY priority ASC, upstream_id ASC"
            )
        except Exception as exc:
            logger.warning("Failed to reload gateway_upstreams: %s", exc)
            return 0

        new_upstreams: Dict[str, Dict[str, Any]] = {}
        for row in rows or []:
            if not isinstance(row, dict):
                try:
                    row = dict(row)
                except Exception:
                    continue
            upstream_id = row.get("upstream_id")
            if upstream_id is None:
                continue
            new_upstreams[str(upstream_id)] = dict(row)

        with self._lock:
            self._upstreams = new_upstreams
            for stale_id in list(self._queues.keys()):
                if stale_id not in new_upstreams:
                    self._queues.pop(stale_id, None)
                    self._queue_signatures.pop(stale_id, None)

        logger.debug("Loaded %d gateway upstream(s)", len(new_upstreams))
        return len(new_upstreams)

    def get(self, upstream_id: str) -> Optional[Dict[str, Any]]:
        """Return a copy of the upstream row with decrypted in-memory api_key."""
        with self._lock:
            row = self._upstreams.get(str(upstream_id))
            if row is None:
                return None
            result = dict(row)

        api_key_enc = result.get("api_key_enc")
        if api_key_enc:
            result["api_key"] = _decrypt_api_key(api_key_enc)
            result["has_api_key"] = True
        else:
            existing_key = result.get("api_key")
            result["api_key"] = (
                existing_key if isinstance(existing_key, str) and existing_key else None
            )
            result["has_api_key"] = bool(result["api_key"])
        return result

    def list(self) -> List[Dict[str, Any]]:
        """Return upstream rows safe for admin APIs (masked API keys only)."""
        with self._lock:
            rows = [dict(row) for row in self._upstreams.values()]

        result: List[Dict[str, Any]] = []
        for row in rows:
            api_key_enc = row.pop("api_key_enc", None)
            plain_existing = row.get("api_key")
            if api_key_enc:
                plain = _decrypt_api_key(api_key_enc)
                masked = _mask_api_key(plain) or "••••••••"
                has_api_key = True
            elif isinstance(plain_existing, str) and plain_existing:
                masked = _mask_api_key(plain_existing)
                has_api_key = True
            else:
                masked = None
                has_api_key = False

            row["api_key"] = masked
            row["api_key_masked"] = masked
            row["has_api_key"] = has_api_key
            result.append(row)
        return result

    def queue_for(self, upstream_id: str, row: Dict[str, Any]) -> FairConcurrencyQueue:
        """Return the singleton queue for ``upstream_id``, updating limits dynamically."""
        uid = str(upstream_id)
        config_row = row if isinstance(row, dict) else {}
        signature: Tuple[int, int, float, int, int, int] = (
            max(1, _to_int(config_row.get("max_concurrent_requests"), 2)),
            max(0, _to_int(config_row.get("max_queue_size"), 20)),
            max(0.0, _to_float(config_row.get("queue_timeout_seconds"), 60.0)),
            max(1, _to_int(config_row.get("max_concurrent_per_user"), 2)),
            max(0, _to_int(config_row.get("max_queued_per_user"), 5)),
            max(0, _to_int(config_row.get("min_request_interval_ms"), 0)),
        )
        with self._lock:
            existing = self._queues.get(uid)
            if existing is not None:
                if self._queue_signatures.get(uid) != signature:
                    existing.configure(
                        max_concurrent=signature[0],
                        max_queue_size=signature[1],
                        queue_timeout_seconds=signature[2],
                        max_concurrent_per_user=signature[3],
                        max_queued_per_user=signature[4],
                        min_request_interval_ms=signature[5],
                    )
                    self._queue_signatures[uid] = signature
                return existing
            queue = FairConcurrencyQueue(
                signature[0],
                signature[1],
                signature[2],
                max_concurrent_per_user=signature[3],
                max_queued_per_user=signature[4],
                min_request_interval_ms=signature[5],
            )
            self._queues[uid] = queue
            self._queue_signatures[uid] = signature
            return queue

    def queue_snapshots(self) -> List[Dict[str, Any]]:
        """Return live queue metrics for each configured or instantiated upstream."""
        with self._lock:
            upstream_ids = set(self._upstreams.keys())
            queues = dict(self._queues)
            rows = {uid: dict(row) for uid, row in self._upstreams.items()}

        snapshots: List[Dict[str, Any]] = []
        for uid in sorted(upstream_ids | set(queues.keys())):
            row = rows.get(uid, {})
            queue = queues.get(uid)
            if queue is not None:
                stats = queue.snapshot()
            else:
                stats = {
                    "active_slots": 0,
                    "max_concurrent_requests": max(
                        1, _to_int(row.get("max_concurrent_requests"), 2)
                    ),
                    "max_concurrent_per_user": max(
                        1, _to_int(row.get("max_concurrent_per_user"), 2)
                    ),
                    "queued_waiters": 0,
                    "max_queue_size": max(0, _to_int(row.get("max_queue_size"), 20)),
                    "max_queued_per_user": max(
                        0, _to_int(row.get("max_queued_per_user"), 5)
                    ),
                    "min_request_interval_ms": max(
                        0, _to_int(row.get("min_request_interval_ms"), 0)
                    ),
                    "users_waiting": 0,
                    "active_by_user": {},
                    "queued_by_user": {},
                    "spam_rejected_total": 0,
                }
            entry: Dict[str, Any] = {"upstream_id": uid}
            if row.get("display_name") is not None:
                entry["display_name"] = row.get("display_name")
            entry.update(stats)
            snapshots.append(entry)
        return snapshots


registry = UpstreamRegistry()


@dataclass
class LiveSessionRecord:
    """In-flight queued or running gateway inference session metadata."""

    request_id: str
    username: str
    role: str
    project_id: Optional[str]
    client_type: Optional[str]
    device_id: Optional[str]
    key_alias: str
    model_alias: str
    upstream_id: str
    stream: bool
    client_ip: Optional[str]
    state: str  # "queued" | "running"
    queued_at: float
    queued_mono: float = field(default_factory=time.monotonic)
    started_at: Optional[float] = None
    started_mono: Optional[float] = None
    queue_wait_ms: int = 0
    cancel_event: Optional[asyncio.Event] = None
    task: Optional["asyncio.Task[Any]"] = None
    loop: Optional[asyncio.AbstractEventLoop] = None
    limits: Dict[str, Any] = field(default_factory=dict)


def _signal_session_cancel(rec: LiveSessionRecord) -> bool:
    """Safely trigger cancel_event and task cancellation across threads/loops."""
    ev = rec.cancel_event
    task = rec.task
    loop = rec.loop
    if loop is None and task is not None:
        with contextlib.suppress(Exception):
            loop = task.get_loop()

    if ev is None and (task is None or task.done()):
        return False

    def _do_cancel() -> None:
        if ev is not None and not ev.is_set():
            ev.set()
        if task is not None and not task.done():
            task.cancel()

    if loop is not None and not loop.is_closed():
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _do_cancel()
        else:
            try:
                loop.call_soon_threadsafe(_do_cancel)
            except RuntimeError:
                return False
    else:
        _do_cancel()
    return True


class LiveSessionTracker:
    """Thread- and asyncio-safe registry of live queued/running gateway calls."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: Dict[str, LiveSessionRecord] = {}
        self._spam_total: int = 0
        self._spam_by_user_project: Dict[Tuple[str, str], int] = defaultdict(int)
        self._spam_reasons: Dict[Tuple[str, str, str], int] = defaultdict(int)

    def register_queued(
        self,
        request_id: str,
        *,
        username: str,
        role: str,
        project_id: Optional[str],
        client_type: Optional[str],
        device_id: Optional[str],
        key_alias: str,
        model_alias: str,
        upstream_id: str,
        stream: bool,
        client_ip: Optional[str],
        cancel_event: Optional[asyncio.Event],
        task: Optional["asyncio.Task[Any]"] = None,
        limits: Optional[Dict[str, Any]] = None,
    ) -> LiveSessionRecord:
        loop: Optional[asyncio.AbstractEventLoop] = None
        if task is not None:
            with contextlib.suppress(Exception):
                loop = task.get_loop()
        if loop is None:
            with contextlib.suppress(RuntimeError):
                loop = asyncio.get_running_loop()

        rid = str(request_id)
        rec = LiveSessionRecord(
            request_id=rid,
            username=str(username or "anonymous"),
            role=str(role or "developer"),
            project_id=str(project_id) if project_id else None,
            client_type=str(client_type) if client_type else None,
            device_id=str(device_id) if device_id else None,
            key_alias=str(key_alias or ""),
            model_alias=str(model_alias or ""),
            upstream_id=str(upstream_id or ""),
            stream=bool(stream),
            client_ip=str(client_ip) if client_ip else None,
            state="queued",
            queued_at=time.time(),
            queued_mono=time.monotonic(),
            cancel_event=cancel_event,
            task=task,
            loop=loop,
            limits=dict(limits) if limits else {},
        )
        with self._lock:
            self._sessions[rid] = rec
        return rec

    def mark_running(
        self,
        request_id: str,
        task: Optional["asyncio.Task[Any]"] = None,
    ) -> None:
        rid = str(request_id)
        now_epoch = time.time()
        now_mono = time.monotonic()
        with self._lock:
            rec = self._sessions.get(rid)
            if rec is None:
                return
            rec.state = "running"
            rec.started_at = now_epoch
            rec.started_mono = now_mono
            rec.queue_wait_ms = max(0, int((now_mono - rec.queued_mono) * 1000))
            if task is not None:
                rec.task = task
                with contextlib.suppress(Exception):
                    rec.loop = task.get_loop()

    def finish(self, request_id: str, *, status: str = "ok") -> None:
        _ = status
        rid = str(request_id)
        with self._lock:
            self._sessions.pop(rid, None)

    def record_spam_rejection(
        self,
        username: str,
        project_id: Optional[str],
        reason: str,
    ) -> None:
        user = str(username or "anonymous")
        proj = str(project_id) if project_id else ""
        rsn = str(reason or "spam_rejected")
        with self._lock:
            self._spam_total += 1
            self._spam_by_user_project[(user, proj)] += 1
            self._spam_reasons[(user, proj, rsn)] += 1

    def cancel_request(self, request_id: str) -> bool:
        rid = str(request_id)
        with self._lock:
            rec = self._sessions.get(rid)
        if rec is None:
            return False
        return _signal_session_cancel(rec)

    def cancel_user(self, username: str, project_id: Optional[str] = None) -> int:
        user = str(username)
        proj_filter = str(project_id) if project_id is not None else None
        with self._lock:
            targets = [
                rec
                for rec in self._sessions.values()
                if rec.username == user
                and (proj_filter is None or rec.project_id == proj_filter)
            ]
        count = 0
        for rec in targets:
            if _signal_session_cancel(rec):
                count += 1
        return count

    def snapshot(
        self,
        *,
        allowed_projects: Optional[Set[str]] = None,
        username: Optional[str] = None,
    ) -> Dict[str, Any]:
        now_mono = time.monotonic()
        user_filter = str(username) if username is not None else None
        unscoped_projects = allowed_projects is None or "*" in allowed_projects

        with self._lock:
            raw_sessions = list(self._sessions.values())
            spam_items = list(self._spam_by_user_project.items())
            spam_total_all = self._spam_total

        sessions: List[Dict[str, Any]] = []
        per_user_map: Dict[str, Dict[str, Any]] = {}
        total_active = 0
        total_queued = 0
        users_in_flight: Set[str] = set()
        total_spam_filtered = 0

        def _ensure_user(u: str, role: str = "") -> Dict[str, Any]:
            entry = per_user_map.get(u)
            if entry is None:
                entry = {
                    "username": u,
                    "role": role,
                    "project_ids": set(),
                    "active_count": 0,
                    "queued_count": 0,
                    "max_concurrent_limit": None,
                    "max_queued_limit": None,
                    "min_interval_ms": None,
                    "spam_rejected_count": 0,
                    "client_types": set(),
                }
                per_user_map[u] = entry
            elif not entry["role"] and role:
                entry["role"] = role
            return entry

        for rec in raw_sessions:
            if user_filter is not None and rec.username != user_filter:
                continue
            if not unscoped_projects:
                if (rec.project_id or "") not in allowed_projects:  # type: ignore[operator]
                    continue

            elapsed_ms = max(0, int((now_mono - rec.queued_mono) * 1000))
            queue_wait_ms = rec.queue_wait_ms if rec.state == "running" else elapsed_ms
            sessions.append(
                {
                    "request_id": rec.request_id,
                    "username": rec.username,
                    "role": rec.role,
                    "project_id": rec.project_id,
                    "client_type": rec.client_type,
                    "device_id": rec.device_id,
                    "key_alias": rec.key_alias,
                    "model_alias": rec.model_alias,
                    "upstream_id": rec.upstream_id,
                    "state": rec.state,
                    "stream": rec.stream,
                    "client_ip": rec.client_ip,
                    "queued_at": rec.queued_at,
                    "started_at": rec.started_at,
                    "elapsed_ms": elapsed_ms,
                    "queue_wait_ms": queue_wait_ms,
                }
            )

            users_in_flight.add(rec.username)
            info = _ensure_user(rec.username, rec.role)
            if rec.project_id:
                info["project_ids"].add(rec.project_id)
            if rec.client_type:
                info["client_types"].add(rec.client_type)
            if rec.state == "running":
                total_active += 1
                info["active_count"] += 1
            else:
                total_queued += 1
                info["queued_count"] += 1

            limits = rec.limits or {}
            lim_conc = limits.get("max_concurrent_per_user")
            if lim_conc is not None:
                cur = info["max_concurrent_limit"]
                info["max_concurrent_limit"] = (
                    int(lim_conc) if cur is None else min(cur, int(lim_conc))
                )
            lim_queued = limits.get("max_queued_per_user")
            if lim_queued is not None:
                cur = info["max_queued_limit"]
                info["max_queued_limit"] = (
                    int(lim_queued) if cur is None else min(cur, int(lim_queued))
                )
            lim_int = limits.get("min_request_interval_ms")
            if lim_int is not None:
                cur = info["min_interval_ms"]
                info["min_interval_ms"] = (
                    int(lim_int) if cur is None else max(cur, int(lim_int))
                )

        for (u, proj), count in spam_items:
            if count <= 0:
                continue
            if user_filter is not None and u != user_filter:
                continue
            if not unscoped_projects and proj not in allowed_projects:  # type: ignore[operator]
                continue
            total_spam_filtered += count
            info = _ensure_user(u)
            info["spam_rejected_count"] += count
            if proj:
                info["project_ids"].add(proj)

        sessions.sort(key=lambda s: (0 if s["state"] == "running" else 1, s["queued_at"]))

        per_user: List[Dict[str, Any]] = []
        for info in per_user_map.values():
            total_in_flight = info["active_count"] + info["queued_count"]
            per_user.append(
                {
                    "username": info["username"],
                    "role": info["role"],
                    "project_ids": sorted(info["project_ids"]),
                    "active_count": info["active_count"],
                    "queued_count": info["queued_count"],
                    "total_in_flight": total_in_flight,
                    "max_concurrent_limit": info["max_concurrent_limit"],
                    "max_queued_limit": info["max_queued_limit"],
                    "min_interval_ms": info["min_interval_ms"],
                    "spam_rejected_count": info["spam_rejected_count"],
                    "client_types": sorted(info["client_types"]),
                }
            )
        per_user.sort(
            key=lambda u: (-u["total_in_flight"], -u["spam_rejected_count"], u["username"])
        )

        total_spam_rejected = (
            spam_total_all
            if (unscoped_projects and user_filter is None)
            else total_spam_filtered
        )

        return {
            "summary": {
                "total_active": total_active,
                "total_queued": total_queued,
                "total_in_flight": total_active + total_queued,
                "active_users": len(users_in_flight),
                "total_spam_rejected": total_spam_rejected,
            },
            "per_user": per_user,
            "sessions": sessions,
            "upstreams": registry.queue_snapshots(),
        }

    def reset(self) -> None:
        """Clear all live sessions and spam rejection counters (for tests)."""
        with self._lock:
            self._sessions.clear()
            self._spam_total = 0
            self._spam_by_user_project.clear()
            self._spam_reasons.clear()


live_sessions = LiveSessionTracker()


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def _scrub_probe_error(message: str, api_key: Optional[str]) -> str:
    cleaned = str(message)
    if api_key:
        cleaned = cleaned.replace(str(api_key), "[REDACTED]")
    return cleaned[:500]


def _extract_model_ids(payload: Any) -> List[str]:
    models: List[str] = []

    def _collect(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, str):
                if item:
                    models.append(item)
            elif isinstance(item, dict):
                model_id = item.get("id")
                if not isinstance(model_id, str) or not model_id:
                    model_id = item.get("model")
                if isinstance(model_id, str) and model_id:
                    models.append(model_id)

    if isinstance(payload, list):
        _collect(payload)
    elif isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            _collect(payload.get("data"))
        elif isinstance(payload.get("models"), list):
            _collect(payload.get("models"))
    return models


async def probe_upstream(
    base_url: str,
    api_key: Optional[str] = None,
    timeout: float = 5.0,
) -> UpstreamProbe:
    """Probe ``{base_url}/models`` from an internal upstream with DNS revalidation."""
    started = time.monotonic()
    try:
        normalized = revalidate_upstream_before_connect(base_url)
    except Exception as exc:
        return UpstreamProbe(
            healthy=False,
            models=[],
            error=f"upstream_url_rejected: {_scrub_probe_error(str(exc), api_key)}",
            latency_ms=_elapsed_ms(started),
        )

    url = f"{normalized.rstrip('/')}/models"
    headers: Dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    healthy = False
    models: List[str] = []
    error: Optional[str] = None

    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=timeout,
        ) as client:
            response = await client.get(url, headers=headers)

        status_code = int(response.status_code)
        if 200 <= status_code < 300:
            try:
                payload = response.json()
            except Exception:
                error = "invalid_json"
            else:
                models = _extract_model_ids(payload)
                healthy = True
        else:
            error = f"http_{status_code}"
    except httpx.TimeoutException:
        error = "timeout"
    except httpx.RequestError as exc:
        error = f"request_error: {_scrub_probe_error(str(exc), api_key)}"
    except Exception as exc:
        error = (
            "probe_failed: "
            + _scrub_probe_error(f"{type(exc).__name__}: {exc}", api_key)
        )

    return UpstreamProbe(
        healthy=healthy,
        models=models,
        error=error,
        latency_ms=_elapsed_ms(started),
    )


__all__ = [
    "FairConcurrencyQueue",
    "LiveSessionRecord",
    "LiveSessionTracker",
    "QueueFullError",
    "QueueTicket",
    "QueueTimeoutError",
    "SpamBurstError",
    "UpstreamProbe",
    "UpstreamRegistry",
    "UserQueueFullError",
    "live_sessions",
    "probe_upstream",
    "registry",
]
