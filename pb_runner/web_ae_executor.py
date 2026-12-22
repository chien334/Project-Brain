"""Windows-focused Playwright Web AE Executor for ``pb_runner`` (Spec §3.2.5, INV-WF-08).

Implements the ``web_ae.open_and_execute`` capability with:
- Draft 2020-12 ``WEB_AE_CAPABILITY_DESCRIPTOR``
- Chrome profile lock detection (``chrome_profile_locked``) — NEVER kills user Chrome!
- Loopback-only ``cdp_attach_localhost`` verified via ``validate_cdp_endpoint()``
- Pre-navigation + Playwright ``page.route("**/*", ...)`` network & redirect guard
  enforcing ``allowed_url_prefixes`` (``UrlBlockedByLeaseError`` / ``INV-WF-08``)
- Phase 4 placeholder for ``auth_mode="project_session_config"`` (``feature_not_enabled``)
- Bounded actions, <= 5 MiB PNG screenshots, streaming logs, ``< 500ms`` ``abort_event``
  cleanup, and deterministic ``mock_mode=True`` for Linux CI without Playwright.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import struct
import time
import zlib
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence

try:
    from .url_guard import (
        UrlBlockedByLeaseError,
        is_same_origin_as_any_prefix,
        is_url_allowed,
        validate_cdp_endpoint,
        validate_target_url,
    )
except ImportError:  # pragma: no cover - direct script execution fallback
    from url_guard import (  # type: ignore[no-redef]
        UrlBlockedByLeaseError,
        is_same_origin_as_any_prefix,
        is_url_allowed,
        validate_cdp_endpoint,
        validate_target_url,
    )

CAPABILITY_ID = "web_ae.open_and_execute"
CAPABILITY_VERSION = "1.0.0"

MAX_SCREENSHOT_BYTES: int = 5 * 1024 * 1024  # 5 MiB hard cap
MAX_ACTIONS: int = 50
DEFAULT_TIMEOUT_SEC: int = 180
DEFAULT_ACTION_TIMEOUT_MS: int = 10000
DEFAULT_CDP_PORT: int = 9222
ABORT_CLEANUP_TIMEOUT_SEC: float = 0.35

DEFAULT_WINDOWS_PROFILE_DIR: str = r"%LOCALAPPDATA%\PB-Chrome-Profile"
PROFILE_LOCK_INDICATORS: tuple[str, ...] = (
    "SingletonLock",
    "SingletonCookie",
    "lockfile",
)

_STATIC_ASSET_RESOURCE_TYPES: frozenset[str] = frozenset(
    {"stylesheet", "script", "image", "font", "media"}
)

_CHROME_PROFILE_LOCKED_MESSAGE = (
    "Dedicated Chrome automation profile is currently open/locked. "
    "Close the automation Chrome window and retry."
)

_PROJECT_SESSION_NOT_ENABLED_MESSAGE = (
    "project_session_config requires Phase 4 Session Vault enabled"
)


WEB_AE_CAPABILITY_DESCRIPTOR: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "capability_id": CAPABILITY_ID,
    "version": CAPABILITY_VERSION,
    "title": "Web AE Browser Action",
    "display_name": "Web AE Browser Action",
    "description": (
        "Execute scoped, URL-guarded Playwright actions against internal Web AE "
        "applications using a dedicated Chrome automation profile or loopback CDP."
    ),
    "category": "browser_automation",
    "node_type": "client_action",
    "platform_tags": ["windows", "chrome"],
    "risk_level": "medium",
    "requires_approval": False,
    "requires_approval_default": False,
    "max_duration_sec": DEFAULT_TIMEOUT_SEC,
    "idempotent": False,
    "input_schema": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["target_url", "actions"],
        "additionalProperties": False,
        "properties": {
            "target_url": {
                "type": "string",
                "format": "uri",
                "maxLength": 2048,
            },
            "auth_mode": {
                "type": "string",
                "enum": ["existing_profile", "project_session_config"],
                "default": "existing_profile",
            },
            "profile_strategy": {
                "type": "string",
                "enum": ["dedicated_automation_profile", "cdp_attach_localhost"],
                "default": "dedicated_automation_profile",
            },
            "cdp_port": {
                "type": "integer",
                "minimum": 1024,
                "maximum": 65535,
                "default": DEFAULT_CDP_PORT,
            },
            "cdp_url": {
                "type": "string",
                "maxLength": 256,
            },
            "session_profile_ref": {
                "type": "string",
                "maxLength": 128,
            },
            "capture_screenshot": {
                "type": "boolean",
                "default": True,
            },
            "timeout_sec": {
                "type": "integer",
                "minimum": 5,
                "maximum": 1800,
                "default": DEFAULT_TIMEOUT_SEC,
            },
            "headless": {
                "type": "boolean",
                "default": False,
            },
            "actions": {
                "type": "array",
                "maxItems": MAX_ACTIONS,
                "items": {
                    "type": "object",
                    "required": ["op"],
                    "additionalProperties": False,
                    "properties": {
                        "op": {
                            "type": "string",
                            "enum": [
                                "goto",
                                "click",
                                "fill",
                                "select",
                                "wait_for",
                                "wait_selector",
                                "extract_text",
                                "extract_table",
                                "screenshot",
                            ],
                        },
                        "url": {"type": "string", "maxLength": 2048},
                        "selector": {"type": "string", "maxLength": 512},
                        "value": {"type": "string", "maxLength": 4096},
                        "key": {"type": "string", "maxLength": 128},
                        "state": {
                            "type": "string",
                            "enum": ["attached", "detached", "visible", "hidden"],
                            "default": "visible",
                        },
                        "timeout_ms": {
                            "type": "integer",
                            "minimum": 500,
                            "maximum": 30000,
                            "default": DEFAULT_ACTION_TIMEOUT_MS,
                        },
                    },
                },
            },
        },
    },
    "output_schema": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "final_url": {"type": "string"},
            "extracted": {"type": "object"},
            "screenshot_artifact_id": {"type": ["string", "null"]},
            "page_title": {"type": "string"},
            "steps_executed": {"type": "integer"},
        },
    },
}


class WebAEExecutionError(RuntimeError):
    """Structured execution error raised by ``WebAEExecutor``."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "web_ae_execution_failed",
        status_code: int = 500,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.code = error_code
        self.status_code = status_code


class FeatureNotEnabledError(WebAEExecutionError):
    """Raised when a Phase 4+ feature (``project_session_config``) is requested early."""

    def __init__(self, message: str = _PROJECT_SESSION_NOT_ENABLED_MESSAGE) -> None:
        super().__init__(
            message,
            error_code="feature_not_enabled",
            status_code=400,
        )


class _TaskAbortedSignal(Exception):
    """Internal sentinel raised when ``abort_event`` fires during a step."""


def _make_minimal_png_bytes() -> bytes:
    """Return a valid 1x1 RGB PNG image (67 bytes) for deterministic mock screenshots."""

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    raw_scanline = b"\x00\x20\x80\xff"  # filter byte 0 + 1 RGB pixel
    idat = _chunk(b"IDAT", zlib.compress(raw_scanline, level=9))
    iend = _chunk(b"IEND", b"")
    return signature + ihdr + idat + iend


_MOCK_PNG_BYTES: bytes = _make_minimal_png_bytes()


def resolve_default_profile_dir() -> Path:
    """Resolve the dedicated Chrome automation profile directory safely."""
    if os.name == "nt":
        expanded = os.path.expandvars(DEFAULT_WINDOWS_PROFILE_DIR)
        if expanded != DEFAULT_WINDOWS_PROFILE_DIR and expanded.strip():
            return Path(expanded)
        return Path.home() / "AppData" / "Local" / "PB-Chrome-Profile"
    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        return Path(xdg_data) / "PB-Chrome-Profile"
    return Path.home() / ".local" / "share" / "PB-Chrome-Profile"


def check_chrome_profile_lock(profile_dir: str | Path) -> tuple[bool, str]:
    """Detect whether a Chrome automation profile directory is actively locked.

    Checks ``SingletonLock``, ``SingletonCookie``, and ``lockfile`` (including
    Windows exclusive file locks via ``msvcrt`` when applicable).
    NEVER kills or signals any Chrome process.

    Returns ``(is_locked, indicator_detail)``.
    """
    pdir = Path(profile_dir)
    if not pdir.exists():
        return False, ""

    for name in PROFILE_LOCK_INDICATORS:
        indicator = pdir / name
        # Use lexists() so Linux Chrome's dangling-target SingletonLock symlinks are detected.
        if not os.path.lexists(indicator):
            continue

        if name == "lockfile" and os.name == "nt" and indicator.is_file():
            # Verify Windows exclusive file lock if held by a live Chrome instance.
            try:
                import msvcrt  # type: ignore[import-not-found]

                with open(indicator, "r+b") as fh:
                    try:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        return True, f"active OS lock on {name}"
            except PermissionError:
                return True, f"exclusive lock on {name}"
            except OSError:
                return True, f"lock indicator {name} in use"

        return True, f"lock indicator present: {name}"

    return False, ""


async def _invoke_callback(
    cb: Callable[..., Any] | None,
    *args: Any,
) -> Any:
    if cb is None:
        return None
    res = cb(*args)
    if inspect.isawaitable(res):
        return await res
    return res


async def _await_with_abort(
    coro: Awaitable[Any],
    abort_event: asyncio.Event | None,
    timeout_sec: float | None = None,
) -> Any:
    """Await ``coro`` while racing ``abort_event`` and optional ``timeout_sec``."""
    if abort_event is not None and abort_event.is_set():
        # Close unawaited coroutine cleanly to avoid RuntimeWarning.
        close_fn = getattr(coro, "close", None)
        if callable(close_fn):
            close_fn()
        raise _TaskAbortedSignal("abort_event already set")

    work_task: asyncio.Task[Any] = asyncio.ensure_future(coro)
    if abort_event is None:
        try:
            if timeout_sec is not None:
                return await asyncio.wait_for(work_task, timeout=timeout_sec)
            return await work_task
        except asyncio.TimeoutError as exc:
            work_task.cancel()
            try:
                await work_task
            except BaseException:
                pass
            raise WebAEExecutionError(
                "Web AE operation timed out.",
                error_code="timeout_exceeded",
                status_code=504,
            ) from exc

    abort_task: asyncio.Task[bool] = asyncio.create_task(abort_event.wait())
    try:
        done, pending = await asyncio.wait(
            {work_task, abort_task},
            timeout=timeout_sec,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            work_task.cancel()
            abort_task.cancel()
            await asyncio.gather(work_task, abort_task, return_exceptions=True)
            raise WebAEExecutionError(
                "Web AE operation timed out.",
                error_code="timeout_exceeded",
                status_code=504,
            )
        if abort_task in done:
            work_task.cancel()
            await asyncio.gather(work_task, return_exceptions=True)
            raise _TaskAbortedSignal("abort_event triggered")
        abort_task.cancel()
        await asyncio.gather(abort_task, return_exceptions=True)
        return work_task.result()
    except BaseException:
        for task in (work_task, abort_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(work_task, abort_task, return_exceptions=True)
        raise


class WebAEExecutor:
    """Playwright Web AE executor with strict INV-WF-08 URL guard & Chrome profile safety."""

    capability_descriptor: dict[str, Any] = WEB_AE_CAPABILITY_DESCRIPTOR

    def __init__(
        self,
        *,
        profile_dir: str | Path | None = None,
        headless: bool = False,
        mock_mode: bool = False,
        mock_redirect_map: Mapping[str, str] | None = None,
        mock_step_delay_sec: float = 0.0,
        max_screenshot_bytes: int = MAX_SCREENSHOT_BYTES,
    ) -> None:
        self.profile_dir: Path = (
            Path(profile_dir) if profile_dir is not None else resolve_default_profile_dir()
        )
        self.headless: bool = bool(headless)
        self.mock_mode: bool = bool(mock_mode)
        self.mock_redirect_map: dict[str, str] = dict(mock_redirect_map or {})
        self.mock_step_delay_sec: float = max(0.0, float(mock_step_delay_sec))
        self.max_screenshot_bytes: int = max(
            1024, min(int(max_screenshot_bytes), MAX_SCREENSHOT_BYTES)
        )

    @staticmethod
    def get_capability_descriptor() -> dict[str, Any]:
        """Return the Draft 2020-12 capability descriptor for ``web_ae.open_and_execute``."""
        return WEB_AE_CAPABILITY_DESCRIPTOR

    def _resolve_allowed_prefixes(
        self,
        allowed_url_prefixes: Sequence[str] | None,
        lease: Mapping[str, Any] | None,
    ) -> list[str]:
        if allowed_url_prefixes is not None:
            return list(allowed_url_prefixes)
        if lease is not None and isinstance(lease.get("allowed_url_prefixes"), Sequence):
            raw = lease["allowed_url_prefixes"]
            if not isinstance(raw, (str, bytes)):
                return list(raw)
        return []

    def _validate_and_normalize_inputs(
        self,
        task_input: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(task_input, Mapping):
            raise WebAEExecutionError(
                "task_input must be a mapping.",
                error_code="invalid_step_input",
                status_code=400,
            )

        auth_mode = str(task_input.get("auth_mode") or "existing_profile").strip()
        if auth_mode == "project_session_config":
            raise FeatureNotEnabledError(_PROJECT_SESSION_NOT_ENABLED_MESSAGE)
        if auth_mode != "existing_profile":
            raise WebAEExecutionError(
                f"Unsupported auth_mode '{auth_mode}'.",
                error_code="invalid_step_input",
                status_code=400,
            )

        profile_strategy = str(
            task_input.get("profile_strategy") or "dedicated_automation_profile"
        ).strip()
        if profile_strategy not in ("dedicated_automation_profile", "cdp_attach_localhost"):
            raise WebAEExecutionError(
                f"Unsupported profile_strategy '{profile_strategy}'.",
                error_code="invalid_step_input",
                status_code=400,
            )

        cdp_endpoint: str | None = None
        if profile_strategy == "cdp_attach_localhost":
            raw_cdp_url = task_input.get("cdp_url")
            if raw_cdp_url is not None and str(raw_cdp_url).strip():
                cdp_endpoint = validate_cdp_endpoint(str(raw_cdp_url).strip())
            else:
                raw_port = task_input.get("cdp_port", DEFAULT_CDP_PORT)
                if isinstance(raw_port, bool) or not isinstance(raw_port, int):
                    raise WebAEExecutionError(
                        "cdp_port must be an integer.",
                        error_code="invalid_step_input",
                        status_code=400,
                    )
                cdp_endpoint = validate_cdp_endpoint(f"http://127.0.0.1:{raw_port}")

        target_url = task_input.get("target_url")
        if not isinstance(target_url, str) or not target_url.strip():
            raise WebAEExecutionError(
                "target_url is required and must be a non-empty string.",
                error_code="invalid_step_input",
                status_code=400,
            )

        actions = task_input.get("actions", [])
        if not isinstance(actions, list) or len(actions) > MAX_ACTIONS:
            raise WebAEExecutionError(
                f"actions must be a list of at most {MAX_ACTIONS} items.",
                error_code="invalid_step_input",
                status_code=400,
            )

        raw_timeout = task_input.get("timeout_sec", DEFAULT_TIMEOUT_SEC)
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            raw_timeout = DEFAULT_TIMEOUT_SEC
        timeout_sec = max(1.0, min(float(raw_timeout), 1800.0))

        capture_screenshot = bool(task_input.get("capture_screenshot", True))
        headless = bool(task_input.get("headless", self.headless))

        return {
            "target_url": target_url.strip(),
            "auth_mode": auth_mode,
            "profile_strategy": profile_strategy,
            "cdp_endpoint": cdp_endpoint,
            "actions": actions,
            "timeout_sec": timeout_sec,
            "capture_screenshot": capture_screenshot,
            "headless": headless,
        }

    def _cap_screenshot_bytes(self, png_bytes: bytes) -> bytes:
        if len(png_bytes) > self.max_screenshot_bytes:
            raise WebAEExecutionError(
                f"Screenshot size ({len(png_bytes)} bytes) exceeds "
                f"{self.max_screenshot_bytes} byte limit.",
                error_code="screenshot_too_large",
                status_code=413,
            )
        return png_bytes

    async def execute_task(
        self,
        task_envelope: Mapping[str, Any],
        *,
        abort_event: asyncio.Event | None = None,
        on_log: Callable[[str, str], Any] | None = None,
        on_artifact: Callable[[str, bytes, str], Any] | None = None,
    ) -> dict[str, Any]:
        """Convenience entrypoint accepting a runner task envelope ``{input, lease}``."""
        task_input = task_envelope.get("input") or task_envelope.get("task_input") or {}
        lease = task_envelope.get("lease")
        allowed = task_envelope.get("allowed_url_prefixes")
        return await self.execute(
            task_input,
            allowed_url_prefixes=allowed,
            lease=lease if isinstance(lease, Mapping) else None,
            abort_event=abort_event,
            on_log=on_log,
            on_artifact=on_artifact,
        )

    async def execute(
        self,
        task_input: Mapping[str, Any],
        *,
        allowed_url_prefixes: Sequence[str] | None = None,
        lease: Mapping[str, Any] | None = None,
        abort_event: asyncio.Event | None = None,
        on_log: Callable[[str, str], Any] | None = None,
        on_artifact: Callable[[str, bytes, str], Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a bounded Web AE browser task under the scoped Task Lease."""
        cfg = self._validate_and_normalize_inputs(task_input)
        prefixes = self._resolve_allowed_prefixes(allowed_url_prefixes, lease)

        # Check abort before any work or browser launch.
        if abort_event is not None and abort_event.is_set():
            await _invoke_callback(on_log, "warn", "Task aborted before execution started.")
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "message": "Task aborted by kill switch or user stop.",
                "steps_executed": 0,
                "extracted": {},
                "screenshot_artifact_id": None,
            }

        # Pre-navigation URL guard (INV-WF-08) — fail closed before touching Chrome.
        canonical_target = validate_target_url(cfg["target_url"], prefixes)

        # Chrome profile lock check (NEVER kill user's Chrome!).
        if cfg["profile_strategy"] == "dedicated_automation_profile":
            locked, detail = check_chrome_profile_lock(self.profile_dir)
            if locked:
                await _invoke_callback(
                    on_log,
                    "error",
                    f"chrome_profile_locked ({detail}): {_CHROME_PROFILE_LOCKED_MESSAGE}",
                )
                return {
                    "status": "failed",
                    "error_code": "chrome_profile_locked",
                    "message": _CHROME_PROFILE_LOCKED_MESSAGE,
                }

        if self.mock_mode:
            return await self._execute_mock(
                cfg=cfg,
                canonical_target=canonical_target,
                allowed_prefixes=prefixes,
                abort_event=abort_event,
                on_log=on_log,
                on_artifact=on_artifact,
            )

        return await self._execute_playwright(
            cfg=cfg,
            canonical_target=canonical_target,
            allowed_prefixes=prefixes,
            abort_event=abort_event,
            on_log=on_log,
            on_artifact=on_artifact,
        )

    async def _execute_mock(
        self,
        *,
        cfg: dict[str, Any],
        canonical_target: str,
        allowed_prefixes: list[str],
        abort_event: asyncio.Event | None,
        on_log: Callable[[str, str], Any] | None,
        on_artifact: Callable[[str, bytes, str], Any] | None,
    ) -> dict[str, Any]:
        """Deterministic CI mock executor exercising URL guard, redirects, actions & abort."""
        extracted: dict[str, Any] = {}
        screenshots: list[dict[str, Any]] = []
        last_artifact_id: str | None = None
        steps_executed = 0
        current_url = canonical_target

        async def _mock_navigate(dest_url: str) -> str:
            checked = validate_target_url(dest_url, allowed_prefixes)
            await _invoke_callback(on_log, "info", f"[mock] navigate -> {checked}")
            # Simulate HTTP 30x / JS redirect interception through the same URL guard.
            visited: set[str] = {checked}
            hop = checked
            while hop in self.mock_redirect_map:
                next_url = self.mock_redirect_map[hop]
                await _invoke_callback(
                    on_log, "info", f"[mock] route.intercept redirect -> {next_url}"
                )
                hop = validate_target_url(next_url, allowed_prefixes)
                if hop in visited:
                    break
                visited.add(hop)
            return hop

        try:
            current_url = await _await_with_abort(
                _mock_navigate(canonical_target),
                abort_event,
                timeout_sec=cfg["timeout_sec"],
            )

            for idx, action in enumerate(cfg["actions"]):
                if abort_event is not None and abort_event.is_set():
                    raise _TaskAbortedSignal("aborted before action")

                if self.mock_step_delay_sec > 0:
                    await _await_with_abort(
                        asyncio.sleep(self.mock_step_delay_sec),
                        abort_event,
                        timeout_sec=cfg["timeout_sec"],
                    )

                if not isinstance(action, Mapping):
                    raise WebAEExecutionError(
                        f"Action #{idx} must be a mapping.",
                        error_code="invalid_step_input",
                        status_code=400,
                    )

                op = str(action.get("op") or "").strip()
                selector = str(action.get("selector") or "")
                value = str(action.get("value") or "")
                key = str(action.get("key") or selector or f"step_{idx}")

                if op == "goto":
                    dest = str(action.get("url") or value).strip()
                    current_url = await _await_with_abort(
                        _mock_navigate(dest),
                        abort_event,
                        timeout_sec=cfg["timeout_sec"],
                    )
                elif op == "click":
                    await _invoke_callback(on_log, "info", f"[mock] click {selector}")
                elif op == "fill":
                    await _invoke_callback(on_log, "info", f"[mock] fill {selector}")
                elif op == "select":
                    await _invoke_callback(on_log, "info", f"[mock] select {selector}")
                elif op in ("wait_for", "wait_selector"):
                    await _invoke_callback(on_log, "info", f"[mock] {op} {selector}")
                elif op == "extract_text":
                    extracted[key] = f"mock_text({selector or 'body'})"
                    await _invoke_callback(on_log, "info", f"[mock] extract_text {key}")
                elif op == "extract_table":
                    extracted[key] = [
                        ["Column A", "Column B"],
                        ["mock_val_1", "mock_val_2"],
                    ]
                    await _invoke_callback(on_log, "info", f"[mock] extract_table {key}")
                elif op == "screenshot":
                    png_bytes = self._cap_screenshot_bytes(_MOCK_PNG_BYTES)
                    name = f"step_{idx + 1}.png"
                    artifact_id = await _invoke_callback(
                        on_artifact, name, png_bytes, "image/png"
                    )
                    if isinstance(artifact_id, str) and artifact_id:
                        last_artifact_id = artifact_id
                    screenshots.append(
                        {
                            "name": name,
                            "mime_type": "image/png",
                            "size_bytes": len(png_bytes),
                            "artifact_id": artifact_id if isinstance(artifact_id, str) else None,
                        }
                    )
                    await _invoke_callback(
                        on_log, "info", f"[mock] screenshot {name} ({len(png_bytes)} bytes)"
                    )
                else:
                    raise WebAEExecutionError(
                        f"Unsupported Web AE action op '{op}'.",
                        error_code="invalid_step_input",
                        status_code=400,
                    )

                steps_executed += 1

            if cfg["capture_screenshot"]:
                if abort_event is not None and abort_event.is_set():
                    raise _TaskAbortedSignal("aborted before final screenshot")
                png_bytes = self._cap_screenshot_bytes(_MOCK_PNG_BYTES)
                name = "final.png"
                artifact_id = await _invoke_callback(
                    on_artifact, name, png_bytes, "image/png"
                )
                if isinstance(artifact_id, str) and artifact_id:
                    last_artifact_id = artifact_id
                screenshots.append(
                    {
                        "name": name,
                        "mime_type": "image/png",
                        "size_bytes": len(png_bytes),
                        "artifact_id": artifact_id if isinstance(artifact_id, str) else None,
                    }
                )
                await _invoke_callback(
                    on_log, "info", f"[mock] captured final screenshot ({len(png_bytes)} bytes)"
                )

        except _TaskAbortedSignal:
            await _invoke_callback(on_log, "warn", "Task aborted cleanly during mock execution.")
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "message": "Task aborted by kill switch or user stop.",
                "steps_executed": steps_executed,
                "extracted": extracted,
                "screenshot_artifact_id": last_artifact_id,
            }

        return {
            "status": "succeeded",
            "final_url": current_url,
            "page_title": "Mock Web AE Page",
            "extracted": extracted,
            "steps_executed": steps_executed,
            "screenshots": screenshots,
            "screenshot_artifact_id": last_artifact_id,
            "mock": True,
        }

    async def _execute_playwright(
        self,
        *,
        cfg: dict[str, Any],
        canonical_target: str,
        allowed_prefixes: list[str],
        abort_event: asyncio.Event | None,
        on_log: Callable[[str, str], Any] | None,
        on_artifact: Callable[[str, bytes, str], Any] | None,
    ) -> dict[str, Any]:
        """Execute Web AE actions via real Playwright Chromium with INV-WF-08 route guard."""
        try:
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]
        except ImportError as exc:
            raise WebAEExecutionError(
                "Playwright is not installed on this runner. Install with: "
                "pip install -r pb_runner/requirements-win.txt && "
                "python -m playwright install chromium",
                error_code="playwright_not_installed",
                status_code=503,
            ) from exc

        extracted: dict[str, Any] = {}
        screenshots: list[dict[str, Any]] = []
        last_artifact_id: str | None = None
        steps_executed = 0
        blocked_error: list[UrlBlockedByLeaseError] = []

        deadline = time.monotonic() + cfg["timeout_sec"]

        def _remaining_timeout() -> float:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise WebAEExecutionError(
                    f"Task exceeded timeout_sec={cfg['timeout_sec']}.",
                    error_code="timeout_exceeded",
                    status_code=504,
                )
            return rem

        async def _route_interceptor(route: Any) -> None:
            request = route.request
            req_url = str(request.url)
            resource_type = str(getattr(request, "resource_type", "") or "").lower()
            is_nav = bool(request.is_navigation_request())
            is_redirect = getattr(request, "redirected_from", None) is not None

            # Every navigation, redirect (30x/meta/JS), subframe doc, popup, or XHR/fetch
            # MUST strictly match lease allowed_url_prefixes (INV-WF-08).
            if is_nav or is_redirect or resource_type not in _STATIC_ASSET_RESOURCE_TYPES:
                try:
                    validate_target_url(req_url, allowed_prefixes)
                except UrlBlockedByLeaseError as err:
                    if not blocked_error:
                        blocked_error.append(err)
                    await _invoke_callback(
                        on_log,
                        "error",
                        f"url_blocked_by_lease: aborted {resource_type or 'navigation'} "
                        f"request to {req_url}",
                    )
                    await route.abort("blockedbyclient")
                    return
                await route.continue_()
                return

            # Static assets (CSS/JS/images/fonts/media): allow prefix match or same-origin.
            if is_url_allowed(req_url, allowed_prefixes) or is_same_origin_as_any_prefix(
                req_url, allowed_prefixes
            ):
                await route.continue_()
            else:
                await _invoke_callback(
                    on_log,
                    "warn",
                    f"Blocked cross-origin static asset ({resource_type}): {req_url}",
                )
                await route.abort("blockedbyclient")

        playwright_cm = async_playwright()
        pw = None
        browser = None
        context = None
        page = None
        is_cdp = cfg["profile_strategy"] == "cdp_attach_localhost"

        async def _capture_png(target_page: Any, name: str) -> str | None:
            raw_bytes = await _await_with_abort(
                target_page.screenshot(type="png", full_page=False),
                abort_event,
                timeout_sec=min(15.0, _remaining_timeout()),
            )
            capped = self._cap_screenshot_bytes(bytes(raw_bytes))
            artifact_id = await _invoke_callback(on_artifact, name, capped, "image/png")
            screenshots.append(
                {
                    "name": name,
                    "mime_type": "image/png",
                    "size_bytes": len(capped),
                    "artifact_id": artifact_id if isinstance(artifact_id, str) else None,
                }
            )
            return artifact_id if isinstance(artifact_id, str) and artifact_id else None

        try:
            pw = await _await_with_abort(
                playwright_cm.__aenter__(),
                abort_event,
                timeout_sec=_remaining_timeout(),
            )

            if is_cdp:
                cdp_url = str(cfg["cdp_endpoint"])
                await _invoke_callback(on_log, "info", f"Attaching to loopback CDP at {cdp_url}")
                browser = await _await_with_abort(
                    pw.chromium.connect_over_cdp(cdp_url),
                    abort_event,
                    timeout_sec=min(15.0, _remaining_timeout()),
                )
                contexts = browser.contexts
                context = contexts[0] if contexts else await browser.new_context()
                # Open a dedicated tab for this task; close ONLY this tab on finish/abort.
                page = await _await_with_abort(
                    context.new_page(),
                    abort_event,
                    timeout_sec=min(10.0, _remaining_timeout()),
                )
                await page.route("**/*", _route_interceptor)
            else:
                self.profile_dir.mkdir(parents=True, exist_ok=True)
                await _invoke_callback(
                    on_log,
                    "info",
                    f"Launching dedicated Chrome automation profile at {self.profile_dir}",
                )
                context = await _await_with_abort(
                    pw.chromium.launch_persistent_context(
                        user_data_dir=str(self.profile_dir),
                        headless=cfg["headless"],
                    ),
                    abort_event,
                    timeout_sec=min(30.0, _remaining_timeout()),
                )
                # Guard all pages/popups/subframes inside the dedicated context.
                await context.route("**/*", _route_interceptor)
                page = context.pages[0] if context.pages else await context.new_page()
                await page.route("**/*", _route_interceptor)

            # Initial navigation to target_url
            await _invoke_callback(on_log, "info", f"Navigating to {canonical_target}")
            try:
                await _await_with_abort(
                    page.goto(
                        canonical_target,
                        wait_until="domcontentloaded",
                        timeout=int(min(30.0, _remaining_timeout()) * 1000),
                    ),
                    abort_event,
                    timeout_sec=_remaining_timeout(),
                )
            except Exception:
                if blocked_error:
                    raise blocked_error[0]
                raise

            if blocked_error:
                raise blocked_error[0]
            # Defense-in-depth post-navigation URL verification.
            validate_target_url(str(page.url), allowed_prefixes)

            for idx, action in enumerate(cfg["actions"]):
                if abort_event is not None and abort_event.is_set():
                    raise _TaskAbortedSignal("aborted before action")
                if not isinstance(action, Mapping):
                    raise WebAEExecutionError(
                        f"Action #{idx} must be a mapping.",
                        error_code="invalid_step_input",
                        status_code=400,
                    )

                op = str(action.get("op") or "").strip()
                selector = str(action.get("selector") or "")
                value = str(action.get("value") or "")
                key = str(action.get("key") or selector or f"step_{idx}")
                action_timeout_ms = int(action.get("timeout_ms") or DEFAULT_ACTION_TIMEOUT_MS)
                action_timeout_ms = max(500, min(action_timeout_ms, 30000))
                rem_sec = _remaining_timeout()
                eff_timeout_ms = min(action_timeout_ms, int(rem_sec * 1000))

                try:
                    if op == "goto":
                        dest = validate_target_url(
                            str(action.get("url") or value).strip(),
                            allowed_prefixes,
                        )
                        await _invoke_callback(on_log, "info", f"Action {idx + 1}: goto {dest}")
                        await _await_with_abort(
                            page.goto(dest, wait_until="domcontentloaded", timeout=eff_timeout_ms),
                            abort_event,
                            timeout_sec=rem_sec,
                        )
                    elif op == "click":
                        await _invoke_callback(on_log, "info", f"Action {idx + 1}: click {selector}")
                        await _await_with_abort(
                            page.click(selector, timeout=eff_timeout_ms),
                            abort_event,
                            timeout_sec=rem_sec,
                        )
                    elif op == "fill":
                        await _invoke_callback(on_log, "info", f"Action {idx + 1}: fill {selector}")
                        await _await_with_abort(
                            page.fill(selector, value, timeout=eff_timeout_ms),
                            abort_event,
                            timeout_sec=rem_sec,
                        )
                    elif op == "select":
                        await _invoke_callback(on_log, "info", f"Action {idx + 1}: select {selector}")
                        await _await_with_abort(
                            page.select_option(selector, value=value, timeout=eff_timeout_ms),
                            abort_event,
                            timeout_sec=rem_sec,
                        )
                    elif op in ("wait_for", "wait_selector"):
                        state = str(action.get("state") or "visible")
                        await _invoke_callback(
                            on_log, "info", f"Action {idx + 1}: {op} {selector} ({state})"
                        )
                        await _await_with_abort(
                            page.wait_for_selector(
                                selector, state=state, timeout=eff_timeout_ms
                            ),
                            abort_event,
                            timeout_sec=rem_sec,
                        )
                    elif op == "extract_text":
                        await _invoke_callback(
                            on_log, "info", f"Action {idx + 1}: extract_text {selector}"
                        )
                        text = await _await_with_abort(
                            page.locator(selector).first.inner_text(timeout=eff_timeout_ms),
                            abort_event,
                            timeout_sec=rem_sec,
                        )
                        extracted[key] = text
                    elif op == "extract_table":
                        await _invoke_callback(
                            on_log, "info", f"Action {idx + 1}: extract_table {selector}"
                        )
                        rows = await _await_with_abort(
                            page.locator(selector).first.evaluate(
                                """(tbl) => {
                                    const out = [];
                                    for (const tr of tbl.querySelectorAll('tr')) {
                                        const cells = Array.from(tr.querySelectorAll('th,td'))
                                            .map(c => (c.innerText || '').trim());
                                        if (cells.length) out.push(cells);
                                    }
                                    return out;
                                }"""
                            ),
                            abort_event,
                            timeout_sec=rem_sec,
                        )
                        extracted[key] = rows
                    elif op == "screenshot":
                        art_id = await _capture_png(page, f"step_{idx + 1}.png")
                        if art_id:
                            last_artifact_id = art_id
                    else:
                        raise WebAEExecutionError(
                            f"Unsupported Web AE action op '{op}'.",
                            error_code="invalid_step_input",
                            status_code=400,
                        )
                except Exception:
                    if blocked_error:
                        raise blocked_error[0]
                    raise

                if blocked_error:
                    raise blocked_error[0]

                # Re-verify current page URL after every action (catches JS redirects).
                validate_target_url(str(page.url), allowed_prefixes)
                steps_executed += 1

            if cfg["capture_screenshot"]:
                art_id = await _capture_png(page, "final.png")
                if art_id:
                    last_artifact_id = art_id

            final_url = validate_target_url(str(page.url), allowed_prefixes)
            page_title = await _await_with_abort(
                page.title(),
                abort_event,
                timeout_sec=min(5.0, _remaining_timeout()),
            )
            return {
                "status": "succeeded",
                "final_url": final_url,
                "page_title": str(page_title or ""),
                "extracted": extracted,
                "steps_executed": steps_executed,
                "screenshots": screenshots,
                "screenshot_artifact_id": last_artifact_id,
                "mock": False,
            }

        except _TaskAbortedSignal:
            await _invoke_callback(on_log, "warn", "Task aborted; closing Playwright context.")
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "message": "Task aborted by kill switch or user stop.",
                "steps_executed": steps_executed,
                "extracted": extracted,
                "screenshot_artifact_id": last_artifact_id,
            }
        finally:
            # Bounded fast cleanup (< 500ms budget for control.kill SLA).
            async def _close_quietly(coro: Awaitable[Any]) -> None:
                try:
                    await asyncio.wait_for(coro, timeout=ABORT_CLEANUP_TIMEOUT_SEC)
                except BaseException:
                    pass

            if is_cdp:
                if page is not None:
                    await _close_quietly(page.close())
                if browser is not None:
                    await _close_quietly(browser.close())
            else:
                if context is not None:
                    await _close_quietly(context.close())
            if pw is not None:
                await _close_quietly(playwright_cm.__aexit__(None, None, None))


def register_web_ae_executor(
    runner: Any,
    *,
    config: Any = None,
    mock_mode: bool = False,
    profile_dir: str | Path | None = None,
    headless: bool = False,
) -> WebAEExecutor:
    """Register ``web_ae.open_and_execute`` on a ``PBRunner`` instance."""
    resolved_profile: str | Path | None = profile_dir
    if resolved_profile is None and config is not None:
        cfg_profile = getattr(config, "chrome_profile_dir", None)
        if cfg_profile:
            resolved_profile = cfg_profile

    executor = WebAEExecutor(
        profile_dir=resolved_profile,
        headless=bool(headless),
        mock_mode=bool(mock_mode),
    )

    async def _web_ae_handler(ctx: Any, task_input: dict[str, Any]) -> dict[str, Any]:
        async def _on_log(level: str, message: str) -> None:
            await ctx.log(message, level=level)

        async def _on_artifact(
            filename: str,
            content_bytes: bytes,
            content_type: str = "image/png",
        ) -> str | None:
            resp = await ctx.upload_artifact(
                filename,
                content_bytes,
                content_type=content_type,
                kind="screenshot",
            )
            if isinstance(resp, Mapping):
                art_id = resp.get("artifact_id") or resp.get("id")
                return str(art_id) if art_id else None
            return None

        return await executor.execute(
            task_input,
            allowed_url_prefixes=getattr(ctx, "allowed_url_prefixes", None),
            lease={"allowed_url_prefixes": list(getattr(ctx, "allowed_url_prefixes", ()) or ())},
            abort_event=getattr(ctx, "abort_event", None),
            on_log=_on_log,
            on_artifact=_on_artifact,
        )

    runner.register_executor(WEB_AE_CAPABILITY_DESCRIPTOR, _web_ae_handler)
    return executor


__all__ = [
    "CAPABILITY_ID",
    "CAPABILITY_VERSION",
    "DEFAULT_WINDOWS_PROFILE_DIR",
    "FeatureNotEnabledError",
    "MAX_SCREENSHOT_BYTES",
    "PROFILE_LOCK_INDICATORS",
    "WEB_AE_CAPABILITY_DESCRIPTOR",
    "WebAEExecutionError",
    "WebAEExecutor",
    "check_chrome_profile_lock",
    "register_web_ae_executor",
    "resolve_default_profile_dir",
]
