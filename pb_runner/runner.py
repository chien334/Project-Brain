"""Core client runner orchestration, local lease guard & <500ms kill switch.

Implements ``PBRunner`` for Project-Brain Dynamic Workflows:
- 100% outbound-only (ZERO inbound/listening ports).
- Dynamic capability plugin registry (``register_executor``).
- Fail-closed local safety checks before any executor runs:
  1. Rejects immediately with ``paused`` nack when ``self.paused`` is True.
  2. Structurally parses & validates ``pblease.v1.<payload>.<sig>`` checking
     expiry (``exp > now``), ``client_id``, ``capability_id``, ``run_id``,
     and ``step_run_id`` (fail-closed).
  3. Enforces ``max_concurrency`` via ``asyncio.Semaphore`` and tracks every
     in-flight ``step_run_id`` ``asyncio.Task`` + executor abort hooks.
- ``control.kill`` cancels the active ``asyncio.Task`` AND fires executor abort
  hooks within ``< 500ms`` (``INV-WF-09``).
- CLI entry point ``python -m pb_runner.runner`` with ``--mock`` for headless
  Linux / CI testing without Playwright.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import inspect
import json
import logging
import re
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from .config import (
    RunnerConfig,
    detect_os_name,
    generate_default_client_id,
    load_config,
    redact_token,
    sanitize_log_text,
    save_config,
)
from .transport import (
    RUNNER_VERSION,
    LeaseError,
    RunnerTransport,
    enroll_client,
)

logger = logging.getLogger("pb_runner.runner")

LEASE_PREFIX = "pblease.v1."
MAX_LEASE_CHARS = 8192
MAX_FUTURE_IAT_SKEW_SEC = 30
EXPECTED_HMAC_SHA256_BYTES = 32
DEFAULT_ABORT_HOOK_TIMEOUT_SEC = 0.25
DEFAULT_CANCEL_WAIT_TIMEOUT_SEC = 0.20

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_CAPABILITY_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}\.[a-z][a-z0-9_]{1,63}$")

AbortHook = Callable[[], Awaitable[None] | None]
ExecutorHandler = Callable[["TaskContext", dict[str, Any]], Awaitable[dict[str, Any]]]


class LeaseValidationError(PermissionError):
    """Raised when local fail-closed validation of a task lease fails."""

    def __init__(self, message: str, *, code: str = "lease_invalid") -> None:
        super().__init__(sanitize_log_text(message))
        self.code = code


class TaskCancelledError(asyncio.CancelledError):
    """Raised inside an executor when aborted by ``control.kill`` or local stop."""

    def __init__(self, reason: str = "killed_by_control") -> None:
        super().__init__(reason)
        self.reason = reason


def _b64url_decode_canonical(segment: str, *, label: str) -> bytes:
    if not segment or not _B64URL_RE.fullmatch(segment):
        raise LeaseValidationError(
            f"Malformed base64url {label} segment in task lease.",
            code="invalid_lease_format",
        )
    padding = "=" * (-len(segment) % 4)
    try:
        raw = base64.urlsafe_b64decode((segment + padding).encode("ascii"))
    except Exception as exc:
        raise LeaseValidationError(
            f"Unable to decode {label} segment in task lease.",
            code="invalid_lease_format",
        ) from exc
    canonical = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    if canonical != segment:
        raise LeaseValidationError(
            f"Non-canonical base64url {label} segment in task lease.",
            code="invalid_lease_format",
        )
    return raw


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_and_validate_lease(
    lease_token: Any,
    *,
    expected_client_id: str,
    expected_capability_id: str,
    expected_run_id: str | None = None,
    expected_step_run_id: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Fail-closed local structural & claim validation for ``pblease.v1.<p>.<s>``.

    Note: Cryptographic HMAC verification is performed server-side (the client
    never holds ``PB_WF_LEASE_SIGNING_KEY``). Locally, the runner enforces
    canonical encoding, 32-byte signature shape, expiry, client binding,
    capability binding, and run/step binding before executing anything.
    """
    if not isinstance(lease_token, str):
        raise LeaseValidationError("Task lease must be a string.", code="invalid_lease_format")
    token = lease_token.strip()
    if not token or len(token) > MAX_LEASE_CHARS or not token.startswith(LEASE_PREFIX):
        raise LeaseValidationError(
            "Task lease does not match pblease.v1.<payload>.<sig> format.",
            code="invalid_lease_format",
        )

    parts = token.split(".")
    if len(parts) != 4 or parts[0] != "pblease" or parts[1] != "v1":
        raise LeaseValidationError(
            "Task lease must contain exactly 4 dot-separated segments.",
            code="invalid_lease_format",
        )

    payload_b64, sig_b64 = parts[2], parts[3]
    payload_bytes = _b64url_decode_canonical(payload_b64, label="payload")
    sig_bytes = _b64url_decode_canonical(sig_b64, label="signature")
    if len(sig_bytes) != EXPECTED_HMAC_SHA256_BYTES:
        raise LeaseValidationError(
            "Task lease signature does not have expected 32-byte HMAC-SHA256 length.",
            code="invalid_lease_format",
        )

    try:
        claims = json.loads(payload_bytes.decode("utf-8"))
    except Exception as exc:
        raise LeaseValidationError(
            "Task lease payload is not valid UTF-8 JSON.",
            code="invalid_lease_format",
        ) from exc

    if not isinstance(claims, dict):
        raise LeaseValidationError(
            "Task lease payload must be a JSON object.",
            code="invalid_lease_format",
        )

    if not _is_strict_int(claims.get("v")) or claims.get("v") != 1:
        raise LeaseValidationError("Unsupported lease version.", code="invalid_lease_version")

    for req_str in ("jti", "nonce", "run_id", "step_run_id", "client_id", "project_id", "capability_id"):
        val = claims.get(req_str)
        if not isinstance(val, str) or not val.strip():
            raise LeaseValidationError(
                f"Task lease missing required claim {req_str!r}.",
                code="lease_missing_claim",
            )

    iat = claims.get("iat")
    exp = claims.get("exp")
    max_dur = claims.get("max_duration_sec")
    if not _is_strict_int(iat) or not _is_strict_int(exp):
        raise LeaseValidationError(
            "Task lease iat/exp claims must be integers.",
            code="invalid_lease_format",
        )
    if not _is_strict_int(max_dur) or max_dur <= 0:
        raise LeaseValidationError(
            "Task lease max_duration_sec must be a positive integer.",
            code="invalid_lease_format",
        )

    prefixes = claims.get("allowed_url_prefixes")
    if not isinstance(prefixes, list) or not all(isinstance(p, str) for p in prefixes):
        raise LeaseValidationError(
            "Task lease allowed_url_prefixes must be a list of strings.",
            code="invalid_lease_format",
        )

    now_ts = int(time.time()) if now is None else int(now)
    if exp <= iat:
        raise LeaseValidationError("Task lease exp must be greater than iat.", code="lease_expired")
    if exp <= now_ts:
        raise LeaseValidationError("Task lease has expired.", code="lease_expired")
    if iat > now_ts + MAX_FUTURE_IAT_SKEW_SEC:
        raise LeaseValidationError(
            "Task lease iat is too far in the future.",
            code="lease_not_yet_valid",
        )

    if claims["client_id"] != expected_client_id:
        raise LeaseValidationError(
            "Task lease client_id does not match this runner.",
            code="lease_client_mismatch",
        )
    if claims["capability_id"] != expected_capability_id:
        raise LeaseValidationError(
            "Task lease capability_id does not match dispatched task.",
            code="lease_capability_mismatch",
        )
    if expected_run_id and claims["run_id"] != expected_run_id:
        raise LeaseValidationError(
            "Task lease run_id does not match dispatched task.",
            code="lease_run_mismatch",
        )
    if expected_step_run_id and claims["step_run_id"] != expected_step_run_id:
        raise LeaseValidationError(
            "Task lease step_run_id does not match dispatched task.",
            code="lease_step_mismatch",
        )

    return copy.deepcopy(claims)


@dataclass
class _RegisteredExecutor:
    descriptor: dict[str, Any]
    handler: ExecutorHandler
    default_abort_hook: AbortHook | None = None


@dataclass
class TaskContext:
    """Execution context passed to capability handlers during task execution."""

    run_id: str
    step_run_id: str
    capability_id: str
    lease: str
    lease_claims: dict[str, Any]
    constraints: dict[str, Any]
    transport: RunnerTransport
    abort_event: asyncio.Event = field(default_factory=asyncio.Event)
    abort_reason: str | None = None
    _abort_hooks: list[AbortHook] = field(default_factory=list, repr=False)
    _hooks_fired: bool = field(default=False, repr=False)
    _artifacts: list[dict[str, Any]] = field(default_factory=list, repr=False)

    @property
    def jti(self) -> str:
        return str(self.lease_claims.get("jti") or "")

    @property
    def project_id(self) -> str:
        return str(self.lease_claims.get("project_id") or "")

    @property
    def allowed_url_prefixes(self) -> list[str]:
        return list(self.lease_claims.get("allowed_url_prefixes") or [])

    @property
    def max_duration_sec(self) -> int:
        return int(self.lease_claims.get("max_duration_sec") or 180)

    def is_aborted(self) -> bool:
        return self.abort_event.is_set()

    def check_aborted(self) -> None:
        if self.abort_event.is_set():
            raise TaskCancelledError(self.abort_reason or "killed_by_control")

    def add_abort_hook(self, hook: AbortHook) -> None:
        """Register an instant abort callback (e.g. closing Playwright page/context)."""
        if callable(hook):
            self._abort_hooks.append(hook)

    async def trigger_abort(
        self,
        reason: str = "killed_by_control",
        *,
        hook_timeout_sec: float = DEFAULT_ABORT_HOOK_TIMEOUT_SEC,
    ) -> None:
        """Set ``abort_event`` and run all registered abort hooks concurrently (bounded)."""
        if not self.abort_reason:
            self.abort_reason = reason
        self.abort_event.set()
        if self._hooks_fired:
            return
        self._hooks_fired = True

        hooks = list(self._abort_hooks)
        if not hooks:
            return

        async def _run_one(hook: AbortHook) -> None:
            try:
                res = hook()
                if inspect.isawaitable(res):
                    await asyncio.wait_for(res, timeout=hook_timeout_sec)
            except Exception as exc:
                logger.debug(
                    "Abort hook error for step_run_id=%s: %s",
                    self.step_run_id,
                    sanitize_log_text(str(exc)),
                )

        await asyncio.gather(*(_run_one(h) for h in hooks), return_exceptions=True)

    async def log(
        self,
        message: str,
        *,
        level: str = "info",
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        """Stream a sanitized log line back to the server under this task lease."""
        try:
            await self.transport.send_task_log(
                self.step_run_id,
                self.lease,
                message,
                level=level,
                extra=extra,
            )
        except Exception as exc:
            logger.debug(
                "Task log upload skipped for step_run_id=%s: %s",
                self.step_run_id,
                sanitize_log_text(str(exc)),
            )

    async def upload_artifact(
        self,
        filename: str,
        content_bytes: bytes,
        *,
        content_type: str = "image/png",
        kind: str = "screenshot",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Upload an artifact (e.g. PNG screenshot) under this task lease."""
        resp = await self.transport.upload_task_artifact(
            self.step_run_id,
            self.lease,
            filename=filename,
            content_bytes=content_bytes,
            content_type=content_type,
            kind=kind,
            metadata=metadata,
        )
        self._artifacts.append(resp)
        return resp


# ---------------------------------------------------------------------------
# Built-in Headless Mock Capability (for --mock CI / Linux testing)
# ---------------------------------------------------------------------------

MOCK_ECHO_CAPABILITY: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "capability_id": "mock.echo",
    "version": "1.0.0",
    "display_name": "Mock Echo (Headless CI)",
    "category": "diagnostics",
    "platform_tags": ["linux", "windows", "macos", "mock"],
    "risk_level": "low",
    "requires_approval_default": False,
    "max_duration_sec": 60,
    "idempotent": True,
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "message": {"type": "string", "maxLength": 2048, "default": "hello"},
            "delay_ms": {"type": "integer", "minimum": 0, "maximum": 30000, "default": 0},
        },
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "echo": {"type": "string"},
            "run_id": {"type": "string"},
            "step_run_id": {"type": "string"},
            "elapsed_ms": {"type": "integer"},
        },
    },
}


async def mock_echo_executor(ctx: TaskContext, task_input: dict[str, Any]) -> dict[str, Any]:
    """Headless mock capability handler for CI and Linux testing without Playwright."""
    started = time.monotonic()
    message = str(task_input.get("message", "hello"))
    delay_ms = int(task_input.get("delay_ms") or 0)
    await ctx.log(f"mock.echo starting (delay_ms={delay_ms})")
    if delay_ms > 0:
        try:
            await asyncio.wait_for(ctx.abort_event.wait(), timeout=delay_ms / 1000.0)
            ctx.check_aborted()
        except asyncio.TimeoutError:
            pass
    ctx.check_aborted()
    elapsed_ms = int((time.monotonic() - started) * 1000)
    await ctx.log(f"mock.echo finished in {elapsed_ms}ms")
    return {
        "echo": message,
        "run_id": ctx.run_id,
        "step_run_id": ctx.step_run_id,
        "elapsed_ms": elapsed_ms,
    }


# ---------------------------------------------------------------------------
# Main Runner Orchestrator
# ---------------------------------------------------------------------------


class PBRunner:
    """Outbound-only workflow client runner with capability registry & local kill switch."""

    def __init__(
        self,
        config: RunnerConfig,
        *,
        transport: RunnerTransport | None = None,
        paused: bool = False,
    ) -> None:
        self.config = config
        self._paused: bool = bool(paused)
        self._stopped: bool = False
        self._executors: dict[str, _RegisteredExecutor] = {}
        self._semaphore = asyncio.Semaphore(self.config.max_concurrency)
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._active_contexts: dict[str, TaskContext] = {}

        if transport is not None:
            self.transport = transport
            self.transport.on_task_dispatch = self.handle_task_dispatch
            self.transport.on_control_kill = self.handle_control_kill
            self.transport.on_control_revoke = self.handle_control_revoke
            self.transport._capabilities_provider = self.get_capabilities
            self.transport._state_provider = self._state_tuple
        else:
            self.transport = RunnerTransport(
                self.config,
                on_task_dispatch=self.handle_task_dispatch,
                on_control_kill=self.handle_control_kill,
                on_control_revoke=self.handle_control_revoke,
                capabilities_provider=self.get_capabilities,
                state_provider=self._state_tuple,
            )

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def active_task_count(self) -> int:
        return len(self._active_tasks)

    @property
    def is_connected(self) -> bool:
        return self.transport.is_connected

    def _state_tuple(self) -> tuple[int, bool]:
        return (len(self._active_tasks), self._paused)

    def status_snapshot(self) -> dict[str, Any]:
        """Return safe runtime status snapshot (for CLI / Windows System Tray)."""
        return {
            "client_id": self.config.client_id,
            "display_name": self.config.display_name,
            "server_url": self.config.server_url,
            "connected": self.transport.is_connected,
            "transport_mode": self.transport.active_mode,
            "paused": self._paused,
            "revoked": self.transport.is_revoked,
            "active_jobs": len(self._active_tasks),
            "active_step_run_ids": sorted(self._active_tasks.keys()),
            "capabilities": sorted(self._executors.keys()),
            "runner_version": RUNNER_VERSION,
            "os": detect_os_name(),
        }

    def set_paused(self, paused: bool) -> None:
        """Toggle local pause state; schedules live status notification to server."""
        new_val = bool(paused)
        if self._paused == new_val:
            return
        self._paused = new_val
        logger.info("Runner pause state changed: paused=%s", self._paused)
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(
                self.transport.send_status(
                    paused=self._paused,
                    active_jobs=len(self._active_tasks),
                )
            )
        except RuntimeError:
            # No running event loop (e.g. synchronous configuration before start)
            pass

    async def set_paused_async(self, paused: bool) -> bool:
        """Async pause toggle that awaits server status frame delivery."""
        self._paused = bool(paused)
        logger.info("Runner pause state changed: paused=%s", self._paused)
        return await self.transport.send_status(
            paused=self._paused,
            active_jobs=len(self._active_tasks),
        )

    def register_executor(
        self,
        capability_descriptor: Mapping[str, Any],
        async_handler: ExecutorHandler,
        *,
        abort_hook: AbortHook | None = None,
    ) -> None:
        """Register a dynamic capability plugin descriptor and its async executor."""
        if not isinstance(capability_descriptor, Mapping):
            raise TypeError("capability_descriptor must be a mapping.")
        cap_id = str(capability_descriptor.get("capability_id") or "").strip()
        if not _CAPABILITY_ID_RE.fullmatch(cap_id):
            raise ValueError(
                f"Invalid capability_id {cap_id!r}; expected '<namespace>.<action>' lowercase slug."
            )
        if not isinstance(capability_descriptor.get("input_schema"), Mapping):
            raise ValueError(
                f"Capability {cap_id!r} must include a JSON Schema 'input_schema' object."
            )
        if not callable(async_handler):
            raise TypeError("async_handler must be callable.")

        descriptor_copy = copy.deepcopy(dict(capability_descriptor))
        descriptor_copy.setdefault("version", "1.0.0")
        descriptor_copy.setdefault("display_name", cap_id)
        descriptor_copy.setdefault("category", "custom")
        descriptor_copy.setdefault("risk_level", "medium")
        descriptor_copy.setdefault("max_duration_sec", 180)
        descriptor_copy.setdefault("output_schema", {"type": "object"})

        self._executors[cap_id] = _RegisteredExecutor(
            descriptor=descriptor_copy,
            handler=async_handler,
            default_abort_hook=abort_hook,
        )
        logger.info("Registered capability executor: %s", cap_id)

    def unregister_executor(self, capability_id: str) -> bool:
        """Unregister a previously registered capability executor."""
        return self._executors.pop(capability_id, None) is not None

    def get_capabilities(self) -> list[dict[str, Any]]:
        """Return deep copies of all registered capability descriptors."""
        return [copy.deepcopy(entry.descriptor) for entry in self._executors.values()]

    async def handle_task_dispatch(self, frame: Mapping[str, Any]) -> dict[str, Any]:
        """Validate safety invariants and schedule a dispatched task asynchronously."""
        run_id = str(frame.get("run_id") or "").strip()
        step_run_id = str(frame.get("step_run_id") or frame.get("task_id") or "").strip()
        capability_id = str(frame.get("capability_id") or "").strip()
        lease = frame.get("lease") or frame.get("lease_token")
        task_input = frame.get("input") if isinstance(frame.get("input"), Mapping) else {}
        constraints = (
            frame.get("constraints") if isinstance(frame.get("constraints"), Mapping) else {}
        )

        # Safety Check 1: Local Pause Guard (never touch browser/executor when paused)
        if self._paused:
            logger.info(
                "Rejecting task step_run_id=%s capability=%s because runner is paused.",
                step_run_id,
                capability_id,
            )
            if step_run_id and isinstance(lease, str) and lease.strip():
                try:
                    await self.transport.ack_task(
                        step_run_id,
                        lease,
                        status="paused",
                        reason="runner_paused",
                    )
                except Exception as exc:
                    logger.debug(
                        "Paused nack callback failed for step_run_id=%s: %s",
                        step_run_id,
                        sanitize_log_text(str(exc)),
                    )
            return {
                "status": "paused",
                "step_run_id": step_run_id,
                "reason": "runner_paused",
            }

        # Safety Check 2: Fail-Closed Local Lease Verification
        try:
            claims = parse_and_validate_lease(
                lease,
                expected_client_id=self.config.client_id,
                expected_capability_id=capability_id,
                expected_run_id=run_id or None,
                expected_step_run_id=step_run_id or None,
            )
        except LeaseValidationError as exc:
            logger.warning(
                "Rejected dispatched task step_run_id=%s capability=%s: %s (%s)",
                step_run_id,
                capability_id,
                exc,
                exc.code,
            )
            return {
                "status": "rejected",
                "step_run_id": step_run_id,
                "error_code": exc.code,
            }

        effective_run_id = run_id or str(claims["run_id"])
        effective_step_run_id = step_run_id or str(claims["step_run_id"])

        # Safety Check 3: Capability Must Be Registered
        entry = self._executors.get(capability_id)
        if entry is None:
            logger.warning(
                "Unknown capability_id=%s for step_run_id=%s",
                capability_id,
                effective_step_run_id,
            )
            try:
                await self.transport.complete_task(
                    effective_step_run_id,
                    str(lease),
                    status="failed",
                    error_code="unknown_capability",
                    error_detail=f"Capability {capability_id!r} is not registered on this runner.",
                )
            except Exception:
                pass
            return {
                "status": "rejected",
                "step_run_id": effective_step_run_id,
                "error_code": "unknown_capability",
            }

        # Safety Check 4: Duplicate step_run_id Guard
        if effective_step_run_id in self._active_tasks:
            logger.warning(
                "Duplicate dispatch ignored for active step_run_id=%s",
                effective_step_run_id,
            )
            return {
                "status": "duplicate",
                "step_run_id": effective_step_run_id,
            }

        ctx = TaskContext(
            run_id=effective_run_id,
            step_run_id=effective_step_run_id,
            capability_id=capability_id,
            lease=str(lease),
            lease_claims=claims,
            constraints=dict(constraints),
            transport=self.transport,
        )
        if entry.default_abort_hook is not None:
            ctx.add_abort_hook(entry.default_abort_hook)

        self._active_contexts[effective_step_run_id] = ctx
        task = asyncio.create_task(
            self._execute_task(ctx, entry, dict(task_input)),
            name=f"pb_task:{effective_step_run_id}",
        )
        self._active_tasks[effective_step_run_id] = task
        return {
            "status": "scheduled",
            "run_id": effective_run_id,
            "step_run_id": effective_step_run_id,
            "jti": ctx.jti,
        }

    async def _execute_task(
        self,
        ctx: TaskContext,
        entry: _RegisteredExecutor,
        task_input: dict[str, Any],
    ) -> None:
        started = time.monotonic()
        try:
            async with self._semaphore:
                ctx.check_aborted()
                # Re-check pause in case user toggled Pause while task waited on semaphore
                if self._paused:
                    try:
                        await self.transport.ack_task(
                            ctx.step_run_id,
                            ctx.lease,
                            status="paused",
                            reason="runner_paused",
                        )
                    except Exception:
                        pass
                    return

                try:
                    await self.transport.ack_task(
                        ctx.step_run_id,
                        ctx.lease,
                        status="accepted",
                        meta={"jti": ctx.jti, "capability_id": ctx.capability_id},
                    )
                except LeaseError as exc:
                    logger.warning(
                        "Server rejected /ack for step_run_id=%s (%s); aborting before execution.",
                        ctx.step_run_id,
                        exc.error_code,
                    )
                    return

                ctx.check_aborted()

                # Bound execution timeout to both lease max_duration_sec and remaining lease TTL
                remaining_ttl = max(1.0, float(ctx.lease_claims["exp"] - int(time.time())))
                timeout_sec = min(float(ctx.max_duration_sec), remaining_ttl)
                handler_coro = entry.handler(ctx, task_input)
                if not inspect.isawaitable(handler_coro):
                    raise TypeError(
                        f"Executor for {ctx.capability_id!r} must return an awaitable."
                    )
                output = await asyncio.wait_for(handler_coro, timeout=timeout_sec)
                ctx.check_aborted()

                duration_ms = int((time.monotonic() - started) * 1000)
                await self.transport.complete_task(
                    ctx.step_run_id,
                    ctx.lease,
                    status="done",
                    output=output if isinstance(output, Mapping) else {"result": output},
                    artifacts=ctx._artifacts,
                    duration_ms=duration_ms,
                )

        except (asyncio.CancelledError, TaskCancelledError):
            duration_ms = int((time.monotonic() - started) * 1000)
            reason = ctx.abort_reason or "killed_by_control"
            await ctx.trigger_abort(reason)
            try:
                await asyncio.wait_for(
                    self.transport.complete_task(
                        ctx.step_run_id,
                        ctx.lease,
                        status="killed",
                        error_code="killed_by_control",
                        error_detail=reason,
                        artifacts=ctx._artifacts,
                        duration_ms=duration_ms,
                    ),
                    timeout=1.0,
                )
            except Exception:
                # Server may have already revoked the lease; best-effort report only
                pass

        except asyncio.TimeoutError:
            duration_ms = int((time.monotonic() - started) * 1000)
            await ctx.trigger_abort("task_timeout")
            try:
                await self.transport.complete_task(
                    ctx.step_run_id,
                    ctx.lease,
                    status="failed",
                    error_code="task_timeout",
                    error_detail=f"Task exceeded lease max_duration_sec ({ctx.max_duration_sec}s).",
                    artifacts=ctx._artifacts,
                    duration_ms=duration_ms,
                )
            except Exception:
                pass

        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            err_code = getattr(exc, "code", None) or getattr(exc, "error_code", None) or "executor_error"
            logger.warning(
                "Task step_run_id=%s failed (%s): %s",
                ctx.step_run_id,
                err_code,
                sanitize_log_text(str(exc)),
            )
            try:
                await self.transport.complete_task(
                    ctx.step_run_id,
                    ctx.lease,
                    status="failed",
                    error_code=str(err_code),
                    error_detail=sanitize_log_text(str(exc)),
                    artifacts=ctx._artifacts,
                    duration_ms=duration_ms,
                )
            except Exception:
                pass

        finally:
            self._active_tasks.pop(ctx.step_run_id, None)
            self._active_contexts.pop(ctx.step_run_id, None)

    async def handle_control_kill(self, frame: Mapping[str, Any]) -> list[str]:
        """Immediately abort matching active tasks & run abort hooks in ``< 500ms``."""
        target_step = str(frame.get("step_run_id") or frame.get("task_id") or "").strip()
        target_run = str(frame.get("run_id") or "").strip()
        target_jti = str(frame.get("jti") or "").strip()
        reason = sanitize_log_text(str(frame.get("reason") or "killed_by_control"))

        matched_ids: list[str] = []
        for sid, ctx in list(self._active_contexts.items()):
            if target_step and sid != target_step:
                continue
            if target_jti and ctx.jti != target_jti:
                continue
            if target_run and ctx.run_id != target_run:
                continue
            matched_ids.append(sid)

        if not matched_ids:
            return []

        logger.warning(
            "Executing control.kill on %d active task(s): %s (reason=%s)",
            len(matched_ids),
            matched_ids,
            reason,
        )

        # Fire all abort hooks concurrently (bounded to 250ms) and cancel tasks immediately
        abort_coros = []
        tasks_to_wait: list[asyncio.Task[Any]] = []
        for sid in matched_ids:
            ctx = self._active_contexts.get(sid)
            if ctx is not None:
                abort_coros.append(
                    ctx.trigger_abort(reason, hook_timeout_sec=DEFAULT_ABORT_HOOK_TIMEOUT_SEC)
                )
            task = self._active_tasks.get(sid)
            if task is not None and not task.done():
                task.cancel()
                tasks_to_wait.append(task)

        if abort_coros:
            await asyncio.gather(*abort_coros, return_exceptions=True)

        if tasks_to_wait:
            await asyncio.wait(tasks_to_wait, timeout=DEFAULT_CANCEL_WAIT_TIMEOUT_SEC)

        return matched_ids

    async def stop_current_task(
        self,
        step_run_id: str | None = None,
        *,
        reason: str = "stopped_by_local_user",
    ) -> list[str]:
        """Local employee Stop Current Task trigger (< 500ms abort)."""
        frame: dict[str, Any] = {"reason": reason}
        if step_run_id:
            frame["step_run_id"] = step_run_id
        return await self.handle_control_kill(frame)

    async def handle_control_revoke(self, frame: Mapping[str, Any]) -> list[str]:
        """Abort all active tasks immediately when server revokes this client."""
        reason = sanitize_log_text(str(frame.get("reason") or "client_revoked"))
        return await self.handle_control_kill({"reason": reason})

    async def enroll_if_needed(self, *, config_path: str | Path | None = None) -> bool:
        """Run one-time enrollment if ``enrollment_token`` is set and ``client_token`` is empty."""
        if self.config.client_token:
            return False
        if not self.config.enrollment_token:
            raise ValueError(
                "Neither client_token (PB_RUNNER_TOKEN) nor enrollment_token is configured."
            )
        if not self.config.client_id:
            self.config.client_id = generate_default_client_id()

        resp = await enroll_client(
            server_url=self.config.server_url,
            enrollment_token=self.config.enrollment_token,
            client_id=self.config.client_id,
            display_name=self.config.display_name,
            capabilities=self.get_capabilities(),
            tags=self.config.tags,
            project_ids=self.config.project_ids,
            ca_bundle_path=self.config.ca_bundle_path,
        )
        token = str(resp.get("client_token") or resp.get("token") or "").strip()
        if not token:
            raise RuntimeError("Server enrollment response did not include client_token.")
        self.config.client_id = str(resp.get("client_id") or self.config.client_id).strip()
        self.config.client_token = token
        self.config.enrollment_token = None
        if config_path is not None:
            save_config(self.config, config_path, include_enrollment_token=False)
        logger.info(
            "Enrolled client_id=%s status=%s (token=%s)",
            self.config.client_id,
            resp.get("status", "pending_approval"),
            redact_token(self.config.client_token),
        )
        return True

    async def start(self, *, config_path: str | Path | None = None) -> None:
        """Start outbound runner loop (enrolling first if needed)."""
        self._stopped = False
        await self.enroll_if_needed(config_path=config_path)
        self.config.validate()
        await self.transport.run_forever()

    async def stop(self) -> None:
        """Stop runner cleanly, aborting any in-flight tasks within < 500ms."""
        if self._stopped:
            return
        self._stopped = True
        await self.handle_control_kill({"reason": "runner_stopping"})
        await self.transport.stop()


# ---------------------------------------------------------------------------
# Optional Plugin Auto-Discovery & CLI Entry Point
# ---------------------------------------------------------------------------


def _try_register_default_executors(runner: PBRunner, *, mock_mode: bool) -> None:
    if mock_mode:
        runner.register_executor(MOCK_ECHO_CAPABILITY, mock_echo_executor)
        return
    # Soft optional load of Windows Playwright Web AE executor (added by sibling P2-10)
    try:
        from . import web_ae_executor  # type: ignore[attr-defined]

        register_fn = getattr(web_ae_executor, "register_web_ae_executor", None)
        if callable(register_fn):
            register_fn(runner, config=runner.config, mock_mode=False)
    except ImportError:
        logger.info(
            "web_ae_executor not installed; running with %d registered capability(ies).",
            len(runner.get_capabilities()),
        )


async def _run_mock_selftest() -> int:
    """Offline self-test verifying outbound auth, pause blocking, and <500ms kill."""
    import hashlib
    import hmac

    def _mint_test_lease(
        client_id: str,
        capability_id: str,
        run_id: str,
        step_run_id: str,
        ttl_sec: int = 120,
    ) -> str:
        now_ts = int(time.time())
        payload = {
            "v": 1,
            "jti": f"lse_{step_run_id}",
            "nonce": "0123456789abcdef0123456789abcdef",
            "run_id": run_id,
            "step_run_id": step_run_id,
            "client_id": client_id,
            "project_id": "selftest-proj",
            "capability_id": capability_id,
            "risk_level": "low",
            "allowed_url_prefixes": [],
            "max_duration_sec": ttl_sec,
            "iat": now_ts,
            "exp": now_ts + ttl_sec,
        }
        p_b64 = base64.urlsafe_b64encode(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).rstrip(b"=").decode("ascii")
        sig = hmac.new(
            b"selftest-signing-key-at-least-32-bytes!!",
            f"pblease.v1.{p_b64}".encode("ascii"),
            hashlib.sha256,
        ).digest()
        s_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
        return f"pblease.v1.{p_b64}.{s_b64}"

    import httpx

    recorded_calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        recorded_calls.append((str(request.url), dict(request.headers), body))
        return httpx.Response(200, json={"status": "ok"})

    cfg = RunnerConfig(
        server_url="http://192.168.80.70:8090",
        client_id="cli_selftest_01",
        display_name="Selftest Runner",
        client_token="pb_cli_selftest_secret_token_1234",
        transport_mode="poll",
    )
    assert "?" not in cfg.ws_url and "token" not in cfg.ws_url, "WS URL must never contain token!"

    async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler)) as http_client:
        transport = RunnerTransport(cfg, http_client=http_client)
        runner = PBRunner(cfg, transport=transport)
        runner.register_executor(MOCK_ECHO_CAPABILITY, mock_echo_executor)

        # 1. Pause check
        runner.set_paused(True)
        lease_paused = _mint_test_lease(cfg.client_id, "mock.echo", "wfr_1", "wfs_paused")
        res_paused = await runner.handle_task_dispatch(
            {
                "type": "task.dispatch",
                "run_id": "wfr_1",
                "step_run_id": "wfs_paused",
                "capability_id": "mock.echo",
                "lease": lease_paused,
                "input": {"message": "should_not_run"},
            }
        )
        assert res_paused["status"] == "paused", res_paused

        # 2. Kill < 500ms check
        runner.set_paused(False)
        hook_fired = asyncio.Event()

        async def _slow_exec(ctx: TaskContext, task_input: dict[str, Any]) -> dict[str, Any]:
            ctx.add_abort_hook(lambda: hook_fired.set())
            await asyncio.sleep(10.0)
            return {"done": True}

        runner.register_executor(
            {**MOCK_ECHO_CAPABILITY, "capability_id": "mock.slow"},
            _slow_exec,
        )
        lease_slow = _mint_test_lease(cfg.client_id, "mock.slow", "wfr_2", "wfs_slow")
        sched = await runner.handle_task_dispatch(
            {
                "type": "task.dispatch",
                "run_id": "wfr_2",
                "step_run_id": "wfs_slow",
                "capability_id": "mock.slow",
                "lease": lease_slow,
                "input": {},
            }
        )
        assert sched["status"] == "scheduled", sched
        await asyncio.sleep(0.03)
        t0 = time.monotonic()
        killed = await runner.handle_control_kill({"step_run_id": "wfs_slow", "reason": "test_kill"})
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert killed == ["wfs_slow"], killed
        assert hook_fired.is_set(), "Abort hook did not fire!"
        assert elapsed_ms < 500.0, f"Kill took {elapsed_ms:.1f}ms (>= 500ms)"

        await runner.stop()

    print(
        f"pb_runner mock selftest PASSED: ws_url={cfg.ws_url}, "
        f"kill_latency_ms={elapsed_ms:.1f}, http_callbacks={len(recorded_calls)}"
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pb_runner",
        description="Project-Brain Outbound-Only Workflow Client Runner (Zero Inbound Ports)",
    )
    parser.add_argument("--config", type=str, default=None, help="Path to runner config.json")
    parser.add_argument("--server-url", type=str, default=None, help="Override server base URL")
    parser.add_argument("--client-id", type=str, default=None, help="Override client_id")
    parser.add_argument("--display-name", type=str, default=None, help="Override display_name")
    parser.add_argument(
        "--transport",
        choices=["auto", "ws", "poll"],
        default=None,
        help="Outbound transport mode (auto | ws | poll)",
    )
    parser.add_argument(
        "--enroll",
        action="store_true",
        help="Enroll with PB_RUNNER_ENROLLMENT_TOKEN, save config, and exit.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Headless CI/Linux mode: register mock.echo capability without Playwright.",
    )
    parser.add_argument(
        "--mock-selftest",
        action="store_true",
        help="Run offline self-test verifying auth, pause guard, and <500ms kill switch.",
    )
    parser.add_argument("--paused", action="store_true", help="Start runner in paused state.")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity.",
    )
    return parser


async def _async_main(args: argparse.Namespace) -> int:
    if args.mock_selftest:
        return await _run_mock_selftest()

    cfg_path = Path(args.config) if args.config else None
    cfg = load_config(cfg_path)
    if args.server_url:
        cfg.server_url = args.server_url
    if args.client_id:
        cfg.client_id = args.client_id
    if args.display_name:
        cfg.display_name = args.display_name
    if args.transport:
        cfg.transport_mode = args.transport

    runner = PBRunner(cfg, paused=args.paused)
    _try_register_default_executors(runner, mock_mode=bool(args.mock))

    if args.enroll:
        await runner.enroll_if_needed(config_path=cfg_path)
        logger.info("Enrollment completed for client_id=%s.", cfg.client_id)
        return 0

    loop = asyncio.get_running_loop()
    stop_triggered = asyncio.Event()

    def _request_stop() -> None:
        if not stop_triggered.is_set():
            stop_triggered.set()
            loop.create_task(runner.stop())

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except (NotImplementedError, RuntimeError):
            # Windows event loop does not support add_signal_handler
            try:
                signal.signal(sig, lambda _s, _f: _request_stop())
            except Exception:
                pass

    logger.info(
        "Starting Project-Brain pb_runner v%s (client_id=%s, mode=%s, ws=%s, mock=%s)",
        RUNNER_VERSION,
        cfg.client_id or "<pending-enroll>",
        cfg.transport_mode,
        cfg.ws_url,
        bool(args.mock),
    )
    try:
        await runner.start(config_path=cfg_path)
    finally:
        await runner.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    try:
        return asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
