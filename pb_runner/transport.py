"""Outbound-only WebSocket + HTTP Long-Poll transport for ``pb_runner``.

Architecture & Security Invariants:
- 100% outbound-only: ZERO inbound / listening ports.
- ``INV-WF-12``: Never transmits client, enrollment, or lease tokens in URL
  query strings. Authentication uses ``Authorization: Bearer <client_token>``
  and the initial WebSocket ``auth`` frame (sent within 5 seconds).
- ``INV-WF-09``: Inbound ``control.kill`` and ``control.revoke`` frames are
  dispatched immediately without waiting for active task execution so local
  abort completes well under ``< 500ms``.
- Graceful fallback: if ``websockets`` is unavailable or the WebSocket
  connection drops, ``transport_mode="auto"`` seamlessly falls back to HTTP
  Long-Poll (``POST /workflows/clients/{client_id}/poll``) with bounded
  exponential backoff (``1s..15s``).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import ssl
import time
from typing import Any, Awaitable, Callable, Mapping, Sequence
from urllib.parse import quote

import httpx

from .config import (
    RunnerConfig,
    derive_http_base_url,
    derive_ws_url,
    detect_os_name,
    redact_token,
    runtime_host_metadata,
    sanitize_log_text,
)

try:
    import websockets  # type: ignore[import-not-found]

    HAS_WEBSOCKETS = True
except ImportError:  # pragma: no cover - fallback when websockets is absent
    websockets = None  # type: ignore[assignment]
    HAS_WEBSOCKETS = False

logger = logging.getLogger("pb_runner.transport")

RUNNER_VERSION = "0.1.0"
DEFAULT_AUTH_TIMEOUT_SEC = 5.0
MIN_BACKOFF_SEC = 1.0
MAX_BACKOFF_SEC = 15.0
DEFAULT_WS_RETRY_AFTER_SEC = 60.0

AsyncFrameCallback = Callable[[dict[str, Any]], Awaitable[Any] | Any]
CapabilitiesProvider = Callable[[], list[dict[str, Any]]]
StateProvider = Callable[[], tuple[int, bool]]
WSConnector = Callable[[str, dict[str, str], ssl.SSLContext | None], Any]


class TransportError(RuntimeError):
    """Raised when an outbound HTTP or WebSocket transport operation fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(sanitize_log_text(message))
        self.status_code = status_code
        self.error_code = error_code


class LeaseError(TransportError):
    """Raised when the server rejects a task callback due to an invalid/revoked lease."""


def _build_ssl_context(ca_bundle_path: str | None, *, is_tls: bool) -> ssl.SSLContext | None:
    if not is_tls:
        return None
    if ca_bundle_path:
        return ssl.create_default_context(cafile=ca_bundle_path)
    return ssl.create_default_context()


def _ws_connect_header_kwarg() -> str:
    """Return the correct headers kwarg for installed ``websockets`` version."""
    if websockets is None:
        return "additional_headers"
    try:
        sig = inspect.signature(websockets.connect)
        if "additional_headers" in sig.parameters:
            return "additional_headers"
        if "extra_headers" in sig.parameters:
            return "extra_headers"
    except (TypeError, ValueError):
        pass
    return "additional_headers"


async def _invoke_callback(cb: AsyncFrameCallback | None, payload: dict[str, Any]) -> Any:
    if cb is None:
        return None
    result = cb(payload)
    if inspect.isawaitable(result):
        return await result
    return result


def _is_route_not_found(resp: httpx.Response) -> bool:
    """Return True only when FastAPI/proxy returns a generic route 404 (not domain 404)."""
    if resp.status_code != 404:
        return False
    try:
        body = resp.json()
    except Exception:
        return True
    if not isinstance(body, dict):
        return True
    if body.get("error_code"):
        return False
    return str(body.get("detail", "")).strip().lower() == "not found"


def _is_revoked_response(resp: httpx.Response) -> bool:
    if resp.status_code not in (401, 403):
        return False
    try:
        body = resp.json()
    except Exception:
        body = {}
    if isinstance(body, dict):
        code = str(body.get("error_code") or body.get("code") or "").lower()
        detail = str(body.get("detail") or body.get("message") or "").lower()
        if "revok" in code or "revok" in detail:
            return True
    return False


def _extract_error_code(resp: httpx.Response) -> str | None:
    try:
        body = resp.json()
    except Exception:
        return None
    if isinstance(body, dict):
        for key in ("error_code", "code", "detail"):
            val = body.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _normalize_dispatch_frame(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize both direct WS ``task.dispatch`` and nested Long-Poll ``{task, lease}``."""
    task_obj = raw.get("task") if isinstance(raw.get("task"), Mapping) else None
    merged: dict[str, Any] = {}
    if task_obj:
        merged.update(dict(task_obj))
    for k, v in raw.items():
        if k != "task":
            merged[k] = v
    merged.setdefault("type", "task.dispatch")
    if "step_run_id" not in merged and "task_id" in merged:
        merged["step_run_id"] = merged["task_id"]
    if not merged.get("lease") and merged.get("lease_token"):
        merged["lease"] = merged["lease_token"]
    if "input" not in merged or merged["input"] is None:
        merged["input"] = {}
    if "constraints" not in merged or merged["constraints"] is None:
        merged["constraints"] = {}
    return merged


async def enroll_client(
    server_url: str,
    enrollment_token: str,
    client_id: str,
    display_name: str,
    capabilities: Sequence[Mapping[str, Any]],
    tags: Sequence[str] | None = None,
    *,
    project_ids: Sequence[str] | None = None,
    hostname: str | None = None,
    os_name: str | None = None,
    runner_version: str = RUNNER_VERSION,
    ca_bundle_path: str | None = None,
    timeout_sec: float = 15.0,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Enroll a runner client via ``POST /workflows/clients/register``.

    Sends the one-time ``enrollment_token`` in the JSON body (and
    ``X-PB-Enrollment-Token`` header) — never in URL query parameters.
    """
    if not enrollment_token or not str(enrollment_token).strip():
        raise ValueError("enrollment_token must be a non-empty string.")
    if not client_id or not str(client_id).strip():
        raise ValueError("client_id must be a non-empty string.")

    base_url = derive_http_base_url(server_url)
    url = f"{base_url}/workflows/clients/register"
    meta = runtime_host_metadata()
    payload: dict[str, Any] = {
        "enrollment_token": str(enrollment_token).strip(),
        "client_id": str(client_id).strip(),
        "display_name": str(display_name or client_id).strip(),
        "hostname": str(hostname or meta["hostname"]),
        "os_name": str(os_name or detect_os_name()),
        "os": str(os_name or detect_os_name()),
        "runner_version": str(runner_version),
        "capabilities": [dict(cap) for cap in capabilities],
        "tags": [str(t).strip() for t in (tags or []) if str(t).strip()],
        "project_ids": [str(p).strip() for p in (project_ids or []) if str(p).strip()],
    }
    headers = {
        "Content-Type": "application/json",
        "X-PB-Enrollment-Token": str(enrollment_token).strip(),
    }

    owns_client = http_client is None
    client = (
        http_client
        if http_client is not None
        else httpx.AsyncClient(
            verify=ca_bundle_path or True,
            timeout=timeout_sec,
            follow_redirects=False,
        )
    )
    try:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code not in (200, 201):
            err_code = _extract_error_code(resp)
            raise TransportError(
                f"Client enrollment failed with HTTP {resp.status_code} ({err_code or 'error'}).",
                status_code=resp.status_code,
                error_code=err_code,
            )
        data = resp.json()
        if not isinstance(data, dict):
            raise TransportError("Enrollment response must be a JSON object.")
        return data
    finally:
        if owns_client:
            await client.aclose()


class RunnerTransport:
    """Manages outbound WebSocket primary + HTTP Long-Poll fallback + task HTTP callbacks."""

    def __init__(
        self,
        config: RunnerConfig,
        *,
        on_task_dispatch: AsyncFrameCallback | None = None,
        on_control_kill: AsyncFrameCallback | None = None,
        on_control_revoke: AsyncFrameCallback | None = None,
        capabilities_provider: CapabilitiesProvider | None = None,
        state_provider: StateProvider | None = None,
        http_client: httpx.AsyncClient | None = None,
        ws_connector: WSConnector | None = None,
        auth_timeout_sec: float = DEFAULT_AUTH_TIMEOUT_SEC,
        ws_retry_after_sec: float = DEFAULT_WS_RETRY_AFTER_SEC,
        runner_version: str = RUNNER_VERSION,
    ) -> None:
        self.config = config
        self.on_task_dispatch = on_task_dispatch
        self.on_control_kill = on_control_kill
        self.on_control_revoke = on_control_revoke
        self._capabilities_provider = capabilities_provider or (lambda: [])
        self._state_provider = state_provider or (lambda: (0, False))
        self._external_http_client = http_client
        self._http_client: httpx.AsyncClient | None = http_client
        self._ws_connector = ws_connector
        self.auth_timeout_sec = max(1.0, min(5.0, float(auth_timeout_sec)))
        self.ws_retry_after_sec = max(5.0, float(ws_retry_after_sec))
        self.runner_version = runner_version

        self._stop_event = asyncio.Event()
        self._revoked = False
        self._connected = False
        self._active_mode: str = "disconnected"
        self._ws: Any = None
        self._ws_send_lock = asyncio.Lock()
        self._last_server_ack_ts: float = 0.0
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def is_revoked(self) -> bool:
        return self._revoked

    @property
    def active_mode(self) -> str:
        """Return current active transport: ``ws``, ``poll``, or ``disconnected``."""
        return self._active_mode

    def _auth_headers(self, lease: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.config.client_token:
            headers["Authorization"] = f"Bearer {self.config.client_token}"
        if self.config.client_id:
            headers["X-PB-Client-Id"] = self.config.client_id
        if lease:
            clean_lease = str(lease).strip()
            headers["X-PB-Task-Lease"] = clean_lease
            headers["X-PB-Lease"] = clean_lease
        return headers

    def _ensure_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            verify: str | bool = self.config.ca_bundle_path or True
            timeout = httpx.Timeout(
                connect=10.0,
                read=max(35.0, float(self.config.poll_interval_sec) + 30.0),
                write=30.0,
                pool=10.0,
            )
            self._http_client = httpx.AsyncClient(
                verify=verify,
                timeout=timeout,
                follow_redirects=False,
            )
        return self._http_client

    def build_auth_frame(self) -> dict[str, Any]:
        """Construct the initial WebSocket auth + capability announcement frame."""
        active_jobs, paused = self._state_provider()
        meta = runtime_host_metadata()
        return {
            "type": "auth",
            "client_id": self.config.client_id,
            "token": self.config.client_token,
            "client_version": self.runner_version,
            "runner_version": self.runner_version,
            "os": meta["os"],
            "hostname": meta["hostname"],
            "capabilities": self._capabilities_provider(),
            "tags": list(self.config.tags),
            "project_ids": list(self.config.project_ids),
            "paused": bool(paused),
            "active_jobs": int(active_jobs),
            "ts": int(time.time()),
        }

    def build_hello_frame(self) -> dict[str, Any]:
        """Construct a capability announcement ``hello`` frame (Spec §3.2.2)."""
        active_jobs, paused = self._state_provider()
        meta = runtime_host_metadata()
        return {
            "type": "hello",
            "client_id": self.config.client_id,
            "os": meta["os"],
            "hostname": meta["hostname"],
            "runner_version": self.runner_version,
            "paused": bool(paused),
            "active_jobs": int(active_jobs),
            "capabilities": self._capabilities_provider(),
            "tags": list(self.config.tags),
            "project_ids": list(self.config.project_ids),
            "ts": int(time.time()),
        }

    def build_heartbeat_frame(self) -> dict[str, Any]:
        """Construct a periodic heartbeat frame."""
        active_jobs, paused = self._state_provider()
        return {
            "type": "heartbeat",
            "client_id": self.config.client_id,
            "active_jobs": int(active_jobs),
            "paused": bool(paused),
            "ts": int(time.time()),
        }

    async def _ws_send_json(self, payload: Mapping[str, Any]) -> bool:
        ws = self._ws
        if ws is None:
            return False
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        async with self._ws_send_lock:
            if self._ws is None:
                return False
            await self._ws.send(raw)
        return True

    async def send_status(self, *, paused: bool, active_jobs: int | None = None) -> bool:
        """Push an immediate status/pause update over active WebSocket (if connected)."""
        if active_jobs is None:
            active_jobs, _ = self._state_provider()
        try:
            return await self._ws_send_json(
                {
                    "type": "status",
                    "client_id": self.config.client_id,
                    "paused": bool(paused),
                    "active_jobs": int(active_jobs),
                    "ts": int(time.time()),
                }
            )
        except Exception as exc:
            logger.debug("Status push skipped: %s", sanitize_log_text(str(exc)))
            return False

    async def announce_capabilities(self) -> bool:
        """Send an updated ``hello`` capability announcement over WebSocket if connected."""
        try:
            return await self._ws_send_json(self.build_hello_frame())
        except Exception as exc:
            logger.debug("Capability announcement skipped: %s", sanitize_log_text(str(exc)))
            return False

    def _spawn_background(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def handle_server_frame(self, frame: Mapping[str, Any]) -> None:
        """Dispatch a single decoded server control/task frame without blocking receive."""
        if not isinstance(frame, Mapping):
            return
        frame_dict = dict(frame)
        msg_type = str(frame_dict.get("type") or "").strip().lower()
        control_kind = str(frame_dict.get("control") or "").strip().lower()

        if msg_type == "ping":
            await self._ws_send_json(
                {
                    "type": "pong",
                    "ts": frame_dict.get("ts") or int(time.time()),
                }
            )
            self._last_server_ack_ts = time.monotonic()
            return

        if msg_type in (
            "pong",
            "auth_ok",
            "auth.ok",
            "hello_ok",
            "status_ack",
            "heartbeat_ack",
            "heartbeat.ack",
        ):
            self._last_server_ack_ts = time.monotonic()
            if msg_type in ("auth_ok", "auth.ok") and frame_dict.get("require_hello"):
                await self._ws_send_json(self.build_hello_frame())
            return

        if msg_type == "control.kill" or control_kind == "kill":
            # Immediate non-blocking dispatch for <500ms local abort SLA (INV-WF-09)
            self._spawn_background(_invoke_callback(self.on_control_kill, frame_dict))
            return

        if msg_type == "control.revoke" or control_kind == "revoke":
            logger.warning(
                "Received control.revoke for client_id=%s reason=%s; stopping transport.",
                self.config.client_id,
                sanitize_log_text(str(frame_dict.get("reason") or "revoked")),
            )
            self._revoked = True
            self._stop_event.set()
            try:
                await _invoke_callback(self.on_control_revoke, frame_dict)
            finally:
                await self._close_ws_quietly()
            return

        if msg_type == "task.dispatch" or isinstance(frame_dict.get("task"), Mapping):
            normalized = _normalize_dispatch_frame(frame_dict)
            self._spawn_background(_invoke_callback(self.on_task_dispatch, normalized))
            return

        if msg_type in ("error", "auth_error"):
            code = str(frame_dict.get("error_code") or frame_dict.get("code") or "").lower()
            detail = sanitize_log_text(
                str(frame_dict.get("detail") or frame_dict.get("message") or code or "server_error")
            )
            logger.warning("Server error frame: code=%s detail=%s", code, detail)
            if "revok" in code or "revok" in detail.lower():
                self._revoked = True
                self._stop_event.set()
                await _invoke_callback(self.on_control_revoke, frame_dict)
                await self._close_ws_quietly()
            return

        # Batch container support for Long-Poll responses
        batch = (
            frame_dict.get("items")
            or frame_dict.get("events")
            or frame_dict.get("messages")
        )
        if isinstance(batch, list):
            for item in batch:
                if isinstance(item, Mapping):
                    await self.handle_server_frame(item)

    async def _close_ws_quietly(self) -> None:
        ws = self._ws
        self._ws = None
        self._connected = False
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    def _open_ws_context(self) -> Any:
        ws_url = derive_ws_url(self.config.server_url)
        if "?" in ws_url or "#" in ws_url:
            raise TransportError("Refusing to connect to WebSocket URL containing query/fragment.")

        headers = self._auth_headers()
        ssl_ctx = _build_ssl_context(
            self.config.ca_bundle_path,
            is_tls=ws_url.startswith("wss://"),
        )

        if self._ws_connector is not None:
            return self._ws_connector(ws_url, headers, ssl_ctx)

        if not HAS_WEBSOCKETS or websockets is None:
            raise TransportError(
                "websockets library is not installed; falling back to HTTP Long-Poll.",
                error_code="websockets_unavailable",
            )

        kwargs: dict[str, Any] = {
            _ws_connect_header_kwarg(): headers,
            "open_timeout": self.auth_timeout_sec,
            "close_timeout": 2.0,
            "ping_interval": None,  # Handled explicitly at app protocol layer
        }
        if ssl_ctx is not None:
            kwargs["ssl"] = ssl_ctx
        return websockets.connect(ws_url, **kwargs)

    async def _heartbeat_loop(self) -> None:
        interval = float(self.config.heartbeat_interval_sec)
        while not self._stop_event.is_set() and self._ws is not None:
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            if self._stop_event.is_set() or self._ws is None:
                break
            try:
                await self._ws_send_json(self.build_heartbeat_frame())
            except Exception as exc:
                logger.debug("Heartbeat send failed: %s", sanitize_log_text(str(exc)))
                break

    async def run_ws_session(self) -> None:
        """Run a single outbound WebSocket session until closed, revoked, or stopped."""
        ws_url = derive_ws_url(self.config.server_url)
        logger.info(
            "Connecting outbound WebSocket to %s as client_id=%s (token=%s)",
            ws_url,
            self.config.client_id,
            redact_token(self.config.client_token),
        )
        async with self._open_ws_context() as ws:
            self._ws = ws
            self._connected = True
            self._active_mode = "ws"
            try:
                # Spec §3.2.2: Send initial auth frame well within 5s window
                await asyncio.wait_for(
                    self._ws_send_json(self.build_auth_frame()),
                    timeout=self.auth_timeout_sec,
                )
                heartbeat_task = asyncio.create_task(self._heartbeat_loop())
                try:
                    while not self._stop_event.is_set():
                        recv_task = asyncio.create_task(ws.recv())
                        stop_task = asyncio.create_task(self._stop_event.wait())
                        done, pending = await asyncio.wait(
                            {recv_task, stop_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for p in pending:
                            p.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)

                        if stop_task in done and self._stop_event.is_set():
                            break

                        raw_msg = recv_task.result()
                        if raw_msg is None:
                            break
                        if isinstance(raw_msg, bytes):
                            raw_msg = raw_msg.decode("utf-8", errors="replace")
                        try:
                            frame = json.loads(raw_msg)
                        except json.JSONDecodeError:
                            logger.warning("Ignoring non-JSON WebSocket frame from server.")
                            continue
                        if isinstance(frame, dict):
                            await self.handle_server_frame(frame)
                finally:
                    heartbeat_task.cancel()
                    await asyncio.gather(heartbeat_task, return_exceptions=True)
            finally:
                await self._close_ws_quietly()
                self._active_mode = "disconnected"

    async def poll_once(self, *, wait_sec: int | None = None) -> bool:
        """Execute a single HTTP Long-Poll request to the server.

        Returns True when the request succeeded (HTTP 200 or 204), or raises
        ``TransportError`` on transient failure. Stops cleanly if revoked.
        """
        client = self._ensure_http_client()
        base_url = self.config.http_base_url
        cid = quote(self.config.client_id, safe="")
        primary_url = f"{base_url}/workflows/clients/{cid}/poll"
        fallback_url = f"{base_url}/workflows/clients/poll"

        active_jobs, paused = self._state_provider()
        meta = runtime_host_metadata()
        effective_wait = (
            self.config.poll_interval_sec
            if wait_sec is None
            else max(1, min(30, int(wait_sec)))
        )
        payload = {
            "client_id": self.config.client_id,
            "wait_sec": effective_wait,
            "active_jobs": int(active_jobs),
            "paused": bool(paused),
            "capabilities": self._capabilities_provider(),
            "tags": list(self.config.tags),
            "project_ids": list(self.config.project_ids),
            "runner_version": self.runner_version,
            "os": meta["os"],
            "hostname": meta["hostname"],
            "ts": int(time.time()),
        }
        headers = self._auth_headers()
        resp = await client.post(primary_url, json=payload, headers=headers)
        if _is_route_not_found(resp):
            resp = await client.post(fallback_url, json=payload, headers=headers)

        if _is_revoked_response(resp):
            self._revoked = True
            self._stop_event.set()
            await _invoke_callback(
                self.on_control_revoke,
                {"type": "control.revoke", "reason": _extract_error_code(resp) or "revoked"},
            )
            return False

        if resp.status_code == 204:
            self._connected = True
            self._active_mode = "poll"
            self._last_server_ack_ts = time.monotonic()
            return True

        if resp.status_code == 200:
            self._connected = True
            self._active_mode = "poll"
            self._last_server_ack_ts = time.monotonic()
            if resp.content:
                try:
                    body = resp.json()
                except Exception:
                    body = None
                if isinstance(body, dict) and body:
                    await self.handle_server_frame(body)
                elif isinstance(body, list):
                    for item in body:
                        if isinstance(item, dict):
                            await self.handle_server_frame(item)
            return True

        err_code = _extract_error_code(resp)
        raise TransportError(
            f"Long-poll failed with HTTP {resp.status_code} ({err_code or 'error'}).",
            status_code=resp.status_code,
            error_code=err_code,
        )

    async def _sleep_or_stop(self, seconds: float) -> None:
        if seconds <= 0 or self._stop_event.is_set():
            return
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def _run_poll_loop(self, *, max_duration_sec: float | None = None) -> None:
        """Run HTTP Long-Poll loop with exponential backoff ``1s..15s``."""
        started = time.monotonic()
        consecutive_failures = 0
        while not self._stop_event.is_set() and not self._revoked:
            if max_duration_sec is not None and (time.monotonic() - started) >= max_duration_sec:
                return
            try:
                ok = await self.poll_once()
                if not ok:
                    return
                consecutive_failures = 0
                await self._sleep_or_stop(float(self.config.poll_interval_sec))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                consecutive_failures += 1
                backoff = min(MAX_BACKOFF_SEC, max(MIN_BACKOFF_SEC, float(2 ** (consecutive_failures - 1))))
                logger.warning(
                    "Long-poll error (attempt=%d, backoff=%.1fs): %s",
                    consecutive_failures,
                    backoff,
                    sanitize_log_text(str(exc)),
                )
                await self._sleep_or_stop(backoff)

    async def run_forever(self) -> None:
        """Maintain outbound connectivity according to ``config.transport_mode``."""
        self._stop_event.clear()
        mode = self.config.transport_mode
        ws_failures = 0

        while not self._stop_event.is_set() and not self._revoked:
            can_try_ws = (
                mode in ("auto", "ws")
                and (self._ws_connector is not None or HAS_WEBSOCKETS)
            )
            if can_try_ws:
                try:
                    await self.run_ws_session()
                    ws_failures = 0
                    if self._stop_event.is_set() or self._revoked:
                        break
                    if mode == "auto":
                        # Graceful fallback to HTTP Long-Poll before retrying WS
                        logger.info(
                            "WebSocket disconnected; falling back to HTTP Long-Poll for %.0fs.",
                            self.ws_retry_after_sec,
                        )
                        await self._run_poll_loop(max_duration_sec=self.ws_retry_after_sec)
                    else:
                        await self._sleep_or_stop(MIN_BACKOFF_SEC)
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    ws_failures += 1
                    backoff = min(MAX_BACKOFF_SEC, max(MIN_BACKOFF_SEC, float(2 ** (ws_failures - 1))))
                    logger.warning(
                        "WebSocket session error (mode=%s, attempt=%d): %s",
                        mode,
                        ws_failures,
                        sanitize_log_text(str(exc)),
                    )
                    if mode == "auto":
                        logger.info(
                            "Switching seamlessly to HTTP Long-Poll fallback for %.0fs.",
                            self.ws_retry_after_sec,
                        )
                        await self._run_poll_loop(max_duration_sec=self.ws_retry_after_sec)
                        continue
                    await self._sleep_or_stop(backoff)
                    continue

            # Poll-only mode or websockets library unavailable
            await self._run_poll_loop()

    async def stop(self) -> None:
        """Stop all outbound loops, close active WebSocket, and release HTTP pool."""
        self._stop_event.set()
        await self._close_ws_quietly()
        if self._bg_tasks:
            tasks = list(self._bg_tasks)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._http_client is not None and self._external_http_client is None:
            await self._http_client.aclose()
            self._http_client = None
        self._active_mode = "disconnected"

    # ------------------------------------------------------------------
    # Outbound HTTP Task Callbacks (Bearer client_token + X-PB-Task-Lease)
    # ------------------------------------------------------------------

    async def _post_task_callback(
        self,
        step_run_id: str,
        action: str,
        lease: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not step_run_id or not str(step_run_id).strip():
            raise ValueError("step_run_id must be a non-empty string.")
        if not lease or not str(lease).strip():
            raise LeaseError("Task callback requires a valid lease.", error_code="missing_lease")

        client = self._ensure_http_client()
        base_url = self.config.http_base_url
        cid = quote(self.config.client_id, safe="")
        sid = quote(str(step_run_id).strip(), safe="")
        primary_url = f"{base_url}/workflows/clients/{cid}/tasks/{sid}/{action}"
        fallback_url = f"{base_url}/workflows/clients/tasks/{sid}/{action}"

        headers = self._auth_headers(lease=lease)
        req_kwargs: dict[str, Any] = {"headers": headers}
        if files is not None:
            req_kwargs["files"] = files
            if data is not None:
                req_kwargs["data"] = dict(data)
        else:
            req_kwargs["json"] = dict(json_body or {})

        resp = await client.post(primary_url, **req_kwargs)
        if _is_route_not_found(resp):
            resp = await client.post(fallback_url, **req_kwargs)

        if _is_revoked_response(resp):
            self._revoked = True
            self._stop_event.set()
            raise LeaseError(
                f"Task {action} rejected: client or lease revoked.",
                status_code=resp.status_code,
                error_code=_extract_error_code(resp) or "lease_revoked",
            )

        if resp.status_code in (401, 403):
            err_code = _extract_error_code(resp) or "lease_invalid"
            raise LeaseError(
                f"Task {action} rejected with HTTP {resp.status_code} ({err_code}).",
                status_code=resp.status_code,
                error_code=err_code,
            )

        if resp.status_code not in (200, 201, 202, 204):
            err_code = _extract_error_code(resp)
            raise TransportError(
                f"Task {action} callback failed with HTTP {resp.status_code} ({err_code or 'error'}).",
                status_code=resp.status_code,
                error_code=err_code,
            )

        if resp.status_code == 204 or not resp.content:
            return {"status": "ok"}
        try:
            parsed = resp.json()
            return parsed if isinstance(parsed, dict) else {"status": "ok", "data": parsed}
        except Exception:
            return {"status": "ok"}

    async def ack_task(
        self,
        step_run_id: str,
        lease: str,
        *,
        status: str = "accepted",
        reason: str | None = None,
        meta: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST ``/workflows/clients/{client_id}/tasks/{step_run_id}/ack``."""
        body: dict[str, Any] = {
            "client_id": self.config.client_id,
            "step_run_id": step_run_id,
            "status": status,
            "ts": int(time.time()),
        }
        if reason:
            body["reason"] = sanitize_log_text(reason)
        if meta:
            body["meta"] = dict(meta)
        return await self._post_task_callback(step_run_id, "ack", lease, json_body=body)

    async def send_task_log(
        self,
        step_run_id: str,
        lease: str,
        message: str,
        *,
        level: str = "info",
        ts: int | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST ``/workflows/clients/{client_id}/tasks/{step_run_id}/log``."""
        body: dict[str, Any] = {
            "client_id": self.config.client_id,
            "step_run_id": step_run_id,
            "level": str(level or "info").lower(),
            "message": sanitize_log_text(message),
            "ts": int(ts if ts is not None else time.time()),
        }
        if extra:
            body["extra"] = dict(extra)
        return await self._post_task_callback(step_run_id, "log", lease, json_body=body)

    async def upload_task_artifact(
        self,
        step_run_id: str,
        lease: str,
        *,
        filename: str,
        content_bytes: bytes,
        content_type: str = "application/octet-stream",
        kind: str = "screenshot",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST ``/workflows/clients/{client_id}/tasks/{step_run_id}/artifact`` (multipart)."""
        if not isinstance(content_bytes, (bytes, bytearray)):
            raise TypeError("content_bytes must be bytes.")
        safe_name = (filename or "artifact.bin").replace("\\", "/").split("/")[-1] or "artifact.bin"
        form_data: dict[str, str] = {
            "client_id": self.config.client_id,
            "step_run_id": step_run_id,
            "kind": str(kind or "artifact"),
        }
        if metadata:
            form_data["metadata_json"] = json.dumps(dict(metadata), separators=(",", ":"))
        files = {
            "file": (safe_name, bytes(content_bytes), content_type),
        }
        return await self._post_task_callback(
            step_run_id,
            "artifact",
            lease,
            files=files,
            data=form_data,
        )

    async def complete_task(
        self,
        step_run_id: str,
        lease: str,
        *,
        status: str = "done",
        output: Mapping[str, Any] | None = None,
        error_code: str | None = None,
        error_detail: str | None = None,
        artifacts: Sequence[Mapping[str, Any]] | None = None,
        duration_ms: int | None = None,
    ) -> dict[str, Any]:
        """POST ``/workflows/clients/{client_id}/tasks/{step_run_id}/complete``."""
        body: dict[str, Any] = {
            "client_id": self.config.client_id,
            "step_run_id": step_run_id,
            "status": status,
            "output": dict(output) if output is not None else {},
            "artifacts": [dict(a) for a in (artifacts or [])],
            "ts": int(time.time()),
        }
        if error_code:
            body["error_code"] = str(error_code)
        if error_detail:
            body["error_detail"] = sanitize_log_text(error_detail)
        if duration_ms is not None:
            body["duration_ms"] = max(0, int(duration_ms))
        return await self._post_task_callback(step_run_id, "complete", lease, json_body=body)
