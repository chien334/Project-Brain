#!/usr/bin/env python3
# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "mcp>=1.2.0,<2.0.0",
#   "httpx>=0.27.0",
# ]
# ///
"""ProjectBrain Local Stdio MCP Proxy (Remote SSE / Streamable HTTP -> Local Stdio).

Maps all MCP tools, resources, resource templates, and prompts from a remote
ProjectBrain HTTP MCP server (/mcp-http or /mcp/sse) onto a local stdio MCP
server so any coding agent (Claude Code, Cursor, Antigravity, Codex, CodeVista,
Windsurf, Cline) can connect reliably over stdio even when agent HTTP/SSE
clients, corporate proxies, TLS certificates, or auth headers cause issues.

Zero heavy ProjectBrain server dependencies: this module imports only the
Python standard library, ``mcp``, and ``httpx``, so it can be run either:
  1. Installed:   ``projectbrain-mcp-proxy --url http://host:8080 --token <TOK>``
                  ``python3 -m projectbrain.main mcp-proxy --url ... --token ...``
  2. Standalone:  ``python3 mcp_proxy.py --url http://host:8080 --token <TOK>``
                  ``uv run mcp_proxy.py --url http://host:8080 --token <TOK>``
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set, Tuple, TypeVar
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import anyio
import httpx
import mcp.types as types
from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import McpError

try:
    from mcp.client.streamable_http import streamablehttp_client
except ImportError:  # pragma: no cover - older mcp<1.8 fallback
    streamablehttp_client = None  # type: ignore[assignment]

logger = logging.getLogger("projectbrain.mcp_proxy")
T = TypeVar("T")

_VALID_TRANSPORTS = ("auto", "streamable-http", "sse")


def _parse_bool_env(raw: Optional[str], default: bool = False) -> bool:
    if raw is None:
        return default
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def _parse_csv_set(raw: Optional[str]) -> Set[str]:
    if not raw:
        return set()
    return {item.strip() for item in raw.split(",") if item.strip()}


def _parse_header_items(
    cli_headers: Optional[Sequence[str]] = None,
    env_headers_json: Optional[str] = None,
) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    if env_headers_json:
        try:
            loaded = json.loads(env_headers_json)
            if isinstance(loaded, dict):
                for k, v in loaded.items():
                    if k and v is not None:
                        headers[str(k).strip()] = str(v).strip()
        except Exception as exc:
            logger.warning("Ignoring invalid PB_MCP_HEADERS JSON: %s", exc)
    for item in cli_headers or ():
        if ":" not in item:
            logger.warning("Ignoring malformed --header (expected 'Key: Value'): %s", item)
            continue
        k, v = item.split(":", 1)
        if k.strip():
            headers[k.strip()] = v.strip()
    return headers


@dataclass
class ProxyConfig:
    url: str
    token: Optional[str] = None
    transport: str = "auto"  # auto | streamable-http | sse
    project_id: Optional[str] = None
    source_id: Optional[str] = None
    timeout: float = 60.0
    sse_read_timeout: float = 300.0
    insecure: bool = False
    extra_headers: Dict[str, str] = field(default_factory=dict)
    tool_prefix: str = ""
    include_tools: Set[str] = field(default_factory=set)
    exclude_tools: Set[str] = field(default_factory=set)
    server_name: str = "projectbrain-stdio-proxy"
    reconnect_retries: int = 1


def resolve_upstream_candidates(cfg: ProxyConfig) -> Tuple[List[Tuple[str, str]], Dict[str, str]]:
    """Build ordered list of ``(transport_kind, resolved_url)`` candidates and HTTP headers."""
    raw_url = (cfg.url or "").strip()
    if not raw_url:
        raise ValueError("Remote ProjectBrain URL is required (--url or PB_MCP_URL / PB_URL).")

    if "://" not in raw_url:
        raw_url = "http://" + raw_url

    parsed = urlparse(raw_url)
    existing_qs = dict(parse_qsl(parsed.query, keep_blank_values=False))

    token = (cfg.token or "").strip() or existing_qs.get("token") or existing_qs.get("api_key") or ""
    project_id = (
        (cfg.project_id or "").strip()
        or existing_qs.get("project_id")
        or existing_qs.get("user_id")
        or ""
    )
    source_id = (cfg.source_id or "").strip() or existing_qs.get("source_id") or ""

    headers: Dict[str, str] = dict(cfg.extra_headers)
    if token and not any(k.lower() == "authorization" for k in headers):
        headers["Authorization"] = f"Bearer {token}"
    if project_id and not any(k.lower() == "x-pb-project-id" for k in headers):
        headers["X-PB-Project-Id"] = project_id
    if source_id and not any(k.lower() == "x-pb-source-id" for k in headers):
        headers["X-PB-Source-Id"] = source_id

    path_clean = (parsed.path or "").rstrip("/")

    # Detect explicit endpoint vs server base URL
    explicit_kind: Optional[str] = None
    base_path = path_clean
    if path_clean.endswith("/mcp/sse"):
        explicit_kind = "sse"
        base_path = path_clean[: -len("/mcp/sse")]
    elif path_clean.endswith("/sse"):
        explicit_kind = "sse"
        base_path = path_clean[: -len("/sse")]
    elif path_clean.endswith("/mcp-http/mcp"):
        explicit_kind = "streamable-http"
        base_path = path_clean[: -len("/mcp-http/mcp")]
    elif path_clean.endswith("/mcp-http"):
        explicit_kind = "streamable-http"
        base_path = path_clean[: -len("/mcp-http")]

    def _build_url(target_path: str, *, include_token_qs: bool) -> str:
        qs = dict(existing_qs)
        if project_id and "project_id" not in qs and "user_id" not in qs:
            qs["project_id"] = project_id
        if source_id and "source_id" not in qs:
            qs["source_id"] = source_id
        if include_token_qs and token and "token" not in qs and "api_key" not in qs:
            qs["token"] = token
        elif not include_token_qs:
            # Keep token in Authorization header for streamable-http unless already in user's URL
            pass
        return urlunparse(
            (
                parsed.scheme,
                parsed.netloc,
                target_path,
                "",
                urlencode(qs),
                "",
            )
        )

    sse_path = path_clean if explicit_kind == "sse" else f"{base_path}/mcp/sse"
    http_path = path_clean if explicit_kind == "streamable-http" else f"{base_path}/mcp-http"

    sse_url = _build_url(sse_path, include_token_qs=True)
    http_url = _build_url(http_path, include_token_qs=False)

    transport = (cfg.transport or "auto").strip().lower()
    if transport == "http":
        transport = "streamable-http"
    if transport not in _VALID_TRANSPORTS:
        raise ValueError(f"Unsupported transport '{cfg.transport}'. Choose from: auto, streamable-http, sse.")

    candidates: List[Tuple[str, str]] = []
    if transport == "sse":
        candidates.append(("sse", sse_url))
    elif transport == "streamable-http":
        if streamablehttp_client is None:
            raise RuntimeError(
                "Installed 'mcp' package does not support streamable-http client. "
                "Upgrade 'mcp' or pass --transport sse."
            )
        candidates.append(("streamable-http", http_url))
    else:
        # auto: respect explicit URL hint first, otherwise prefer Streamable HTTP -> SSE fallback
        if explicit_kind == "sse":
            candidates.append(("sse", sse_url))
            if streamablehttp_client is not None:
                candidates.append(("streamable-http", http_url))
        elif explicit_kind == "streamable-http":
            if streamablehttp_client is not None:
                candidates.append(("streamable-http", http_url))
            candidates.append(("sse", sse_url))
        else:
            if streamablehttp_client is not None:
                candidates.append(("streamable-http", http_url))
            candidates.append(("sse", sse_url))

    return candidates, headers


def _make_httpx_client_factory(
    *,
    insecure: bool,
    default_timeout: float,
    sse_read_timeout: float,
    on_http_error: Optional[Callable[[int, str], None]] = None,
) -> Callable[..., httpx.AsyncClient]:
    async def _response_hook(response: httpx.Response) -> None:
        if on_http_error is None:
            return
        if response.status_code in (401, 403) and response.request is not None:
            if response.request.method.upper() == "POST":
                try:
                    await response.aread()
                except Exception:
                    pass
                detail = f"HTTP {response.status_code} from remote ProjectBrain MCP server"
                try:
                    data = response.json()
                    if isinstance(data, dict):
                        err = data.get("error")
                        if isinstance(err, dict) and err.get("message"):
                            detail = str(err["message"])
                        elif data.get("detail"):
                            detail = str(data["detail"])
                except Exception:
                    text = (response.text or "").strip()
                    if text:
                        detail = text
                on_http_error(response.status_code, detail)

    def _factory(
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[httpx.Timeout] = None,
        auth: Optional[httpx.Auth] = None,
    ) -> httpx.AsyncClient:
        kwargs: Dict[str, Any] = {
            "follow_redirects": True,
            "verify": not insecure,
            "timeout": timeout or httpx.Timeout(default_timeout, read=sse_read_timeout),
        }
        if on_http_error is not None:
            kwargs["event_hooks"] = {"response": [_response_hook]}
        if headers is not None:
            kwargs["headers"] = headers
        if auth is not None:
            kwargs["auth"] = auth
        return httpx.AsyncClient(**kwargs)

    return _factory


def _build_transport_kwargs(
    fn: Any,
    *,
    headers: Dict[str, str],
    timeout: float,
    sse_read_timeout: float,
    insecure: bool,
    on_http_error: Optional[Callable[[int, str], None]] = None,
) -> Dict[str, Any]:
    """Filter optional kwargs to match the installed mcp client signature cleanly."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {"headers": headers}

    kwargs: Dict[str, Any] = {}
    if "headers" in params:
        kwargs["headers"] = headers
    if "timeout" in params:
        kwargs["timeout"] = timeout
    if "sse_read_timeout" in params:
        kwargs["sse_read_timeout"] = sse_read_timeout
    if "httpx_client_factory" in params:
        kwargs["httpx_client_factory"] = _make_httpx_client_factory(
            insecure=insecure,
            default_timeout=timeout,
            sse_read_timeout=sse_read_timeout,
            on_http_error=on_http_error,
        )
    return kwargs


def _extract_http_error_detail(exc: httpx.HTTPStatusError) -> Tuple[int, str]:
    status = exc.response.status_code
    try:
        data = exc.response.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and err.get("message"):
                return status, str(err["message"])
            if data.get("detail"):
                return status, str(data["detail"])
    except Exception:
        pass
    text = (exc.response.text or "").strip()
    return status, text or f"HTTP {status} from remote ProjectBrain MCP server"


def _is_non_retryable_http_status(exc: BaseException) -> Optional[Tuple[int, str]]:
    """Return (status_code, detail) if exc (or wrapped ExceptionGroup) is a 4xx auth/RBAC error."""
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code in (400, 401, 403, 404, 422):
            return _extract_http_error_detail(exc)
        return None
    sub_exceptions = getattr(exc, "exceptions", None)
    if isinstance(sub_exceptions, (tuple, list)):
        for sub in sub_exceptions:
            if isinstance(sub, BaseException):
                found = _is_non_retryable_http_status(sub)
                if found is not None:
                    return found
    cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    if cause is not None and cause is not exc:
        return _is_non_retryable_http_status(cause)
    return None


def _is_retryable_transport_error(exc: BaseException) -> bool:
    if isinstance(exc, McpError):
        return False
    if _is_non_retryable_http_status(exc) is not None:
        return False
    return isinstance(
        exc,
        (
            httpx.HTTPError,
            anyio.ClosedResourceError,
            anyio.BrokenResourceError,
            ConnectionError,
            EOFError,
            OSError,
            asyncio.TimeoutError,
            TimeoutError,
            RuntimeError,
        ),
    )


class UpstreamMcpBridge:
    """Persistent upstream MCP client owned by a single asyncio task (anyio cancel-scope safe)."""

    def __init__(self, config: ProxyConfig) -> None:
        self.config = config
        self.candidates, self.headers = resolve_upstream_candidates(config)
        self.active_transport: Optional[str] = None
        self.active_url: Optional[str] = None
        self.server_info: Optional[types.Implementation] = None

        self._session: Optional[ClientSession] = None
        self._ready = asyncio.Event()
        self._reconnect_evt = asyncio.Event()
        self._stop_evt = asyncio.Event()
        self._http_error_evt = asyncio.Event()
        self._last_http_error: Optional[Tuple[int, str]] = None
        self._connect_error: Optional[BaseException] = None
        self._owner_task: Optional[asyncio.Task[None]] = None
        self._reconnect_lock = asyncio.Lock()

    def _record_http_error(self, status_code: int, detail: str) -> None:
        self._last_http_error = (status_code, detail)
        self._http_error_evt.set()

    async def start(self) -> None:
        if self._owner_task is None or self._owner_task.done():
            self._stop_evt.clear()
            self._owner_task = asyncio.create_task(self._owner_loop(), name="pb-mcp-proxy-upstream")

    async def close(self) -> None:
        self._stop_evt.set()
        self._reconnect_evt.set()
        if self._owner_task is not None and not self._owner_task.done():
            try:
                await asyncio.wait_for(self._owner_task, timeout=5.0)
            except asyncio.TimeoutError:
                self._owner_task.cancel()
                try:
                    await self._owner_task
                except BaseException:
                    pass
        self._session = None
        self._ready.clear()

    async def _run_candidate_session(self, kind: str, url: str) -> None:
        """Open one transport candidate, initialize ClientSession, and hold until reconnect/stop."""
        if kind == "streamable-http":
            if streamablehttp_client is None:
                raise RuntimeError("streamablehttp_client is unavailable in installed mcp package")
            kwargs = _build_transport_kwargs(
                streamablehttp_client,
                headers=self.headers,
                timeout=self.config.timeout,
                sse_read_timeout=self.config.sse_read_timeout,
                insecure=self.config.insecure,
                on_http_error=self._record_http_error,
            )
            async with streamablehttp_client(url, **kwargs) as transport_tuple:
                read_stream, write_stream = transport_tuple[0], transport_tuple[1]
                async with ClientSession(read_stream, write_stream) as session:
                    init_res = await asyncio.wait_for(session.initialize(), timeout=self.config.timeout)
                    self._session = session
                    self.active_transport = kind
                    self.active_url = url
                    self.server_info = init_res.serverInfo
                    self._connect_error = None
                    self._ready.set()
                    logger.info(
                        "Connected to ProjectBrain MCP via %s (%s)",
                        kind,
                        url.split("?", 1)[0],
                    )
                    await self._wait_until_disconnect()
        else:
            kwargs = _build_transport_kwargs(
                sse_client,
                headers=self.headers,
                timeout=self.config.timeout,
                sse_read_timeout=self.config.sse_read_timeout,
                insecure=self.config.insecure,
                on_http_error=self._record_http_error,
            )
            async with sse_client(url, **kwargs) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    init_res = await asyncio.wait_for(session.initialize(), timeout=self.config.timeout)
                    self._session = session
                    self.active_transport = kind
                    self.active_url = url
                    self.server_info = init_res.serverInfo
                    self._connect_error = None
                    self._ready.set()
                    logger.info(
                        "Connected to ProjectBrain MCP via %s (%s)",
                        kind,
                        url.split("?", 1)[0],
                    )
                    await self._wait_until_disconnect()

    async def _wait_until_disconnect(self) -> None:
        stop_wait = asyncio.create_task(self._stop_evt.wait())
        reconnect_wait = asyncio.create_task(self._reconnect_evt.wait())
        try:
            done, pending = await asyncio.wait(
                {stop_wait, reconnect_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
        finally:
            self._ready.clear()
            self._session = None

    async def _owner_loop(self) -> None:
        backoff = 0.5
        while not self._stop_evt.is_set():
            self._reconnect_evt.clear()
            last_err: Optional[BaseException] = None
            connected_once = False

            for kind, url in self.candidates:
                if self._stop_evt.is_set():
                    break
                try:
                    await self._run_candidate_session(kind, url)
                    connected_once = True
                    backoff = 0.5
                    break
                except asyncio.CancelledError:
                    return
                except BaseException as exc:
                    last_err = exc
                    self._ready.clear()
                    self._session = None
                    # If auth failed (401/403), do not mask it by trying another transport
                    http_err = _is_non_retryable_http_status(exc)
                    if http_err is not None and http_err[0] in (401, 403):
                        logger.error(
                            "Authentication/authorization rejected on %s (%s): HTTP %s - %s",
                            kind,
                            url.split("?", 1)[0],
                            http_err[0],
                            http_err[1],
                        )
                        break
                    logger.warning(
                        "Upstream %s failed (%s): %s",
                        kind,
                        url.split("?", 1)[0],
                        exc,
                    )

            if self._stop_evt.is_set():
                break

            if not connected_once and last_err is not None:
                self._connect_error = last_err
                # Wake waiters so they can inspect _connect_error immediately instead of hanging
                self._ready.set()
                try:
                    await asyncio.wait_for(self._reconnect_evt.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                self._ready.clear()
                backoff = min(backoff * 2.0, 10.0)

    async def ensure_session(self) -> ClientSession:
        await self.start()
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=self.config.timeout + 5.0)
        except asyncio.TimeoutError as exc:
            raise ConnectionError(
                f"Timed out waiting to connect to ProjectBrain MCP at {self.config.url}"
            ) from exc

        if self._session is None:
            err = self._connect_error
            if err is not None:
                http_err = _is_non_retryable_http_status(err)
                if http_err is not None:
                    raise McpError(
                        types.ErrorData(
                            code=-32003 if http_err[0] == 403 else -32001,
                            message=f"Remote ProjectBrain MCP HTTP {http_err[0]}: {http_err[1]}",
                        )
                    ) from err
                raise ConnectionError(f"Failed to connect to ProjectBrain MCP: {err}") from err
            raise ConnectionError("Upstream ProjectBrain MCP session is not connected.")
        return self._session

    async def _force_reconnect(self) -> None:
        async with self._reconnect_lock:
            self._ready.clear()
            self._session = None
            self._connect_error = None
            self._reconnect_evt.set()
            # Yield so owner loop begins reconnecting
            await asyncio.sleep(0.05)

    async def call_upstream(
        self,
        operation: Callable[[ClientSession], Awaitable[T]],
        *,
        allow_retry: bool = True,
    ) -> T:
        attempts = 1 + (self.config.reconnect_retries if allow_retry else 0)
        last_exc: Optional[BaseException] = None
        for attempt in range(attempts):
            session = await self.ensure_session()
            self._http_error_evt.clear()
            self._last_http_error = None
            op_task: asyncio.Task[T] = asyncio.create_task(operation(session))
            err_task: asyncio.Task[bool] = asyncio.create_task(self._http_error_evt.wait())
            try:
                done, pending = await asyncio.wait(
                    {op_task, err_task},
                    timeout=self.config.timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                for p in pending:
                    try:
                        await p
                    except BaseException:
                        pass

                if not done:
                    raise asyncio.TimeoutError(
                        f"Timed out after {self.config.timeout}s waiting for remote ProjectBrain MCP response"
                    )

                if err_task in done and self._last_http_error is not None:
                    status_code, detail = self._last_http_error
                    self._last_http_error = None
                    self._http_error_evt.clear()
                    # mcp.client.sse's post_writer closes write_stream on raise_for_status(),
                    # so recycle the SSE session immediately for subsequent healthy calls.
                    if self.active_transport == "sse":
                        await self._force_reconnect()
                    raise McpError(
                        types.ErrorData(
                            code=-32003 if status_code == 403 else -32001,
                            message=detail,
                        )
                    )

                return op_task.result()
            except McpError:
                raise
            except BaseException as exc:
                http_err = _is_non_retryable_http_status(exc)
                if http_err is not None:
                    raise McpError(
                        types.ErrorData(
                            code=-32003 if http_err[0] == 403 else -32000,
                            message=http_err[1],
                        )
                    ) from exc
                last_exc = exc
                if attempt + 1 < attempts and _is_retryable_transport_error(exc):
                    logger.warning("Upstream MCP call failed (%s); reconnecting and retrying...", exc)
                    await self._force_reconnect()
                    continue
                raise
        assert last_exc is not None
        raise last_exc


def create_proxy_server(bridge: UpstreamMcpBridge) -> Server:
    """Create a local low-level MCP Server forwarding all MCP primitives to ``bridge``."""
    cfg = bridge.config
    server = Server(cfg.server_name)
    prefix = cfg.tool_prefix or ""

    def _matches_local_filter(remote_name: str) -> bool:
        if cfg.include_tools and remote_name not in cfg.include_tools:
            return False
        if cfg.exclude_tools and remote_name in cfg.exclude_tools:
            return False
        return True

    def _to_local_name(remote_name: str) -> str:
        return f"{prefix}{remote_name}" if prefix else remote_name

    def _to_remote_name(local_name: str) -> str:
        if prefix and local_name.startswith(prefix):
            return local_name[len(prefix) :]
        return local_name

    async def _handle_list_tools(req: types.ListToolsRequest) -> types.ServerResult:
        upstream_res = await bridge.call_upstream(lambda s: s.list_tools(), allow_retry=True)
        mapped_tools: List[types.Tool] = []
        for tool in upstream_res.tools:
            if not _matches_local_filter(tool.name):
                continue
            if prefix:
                mapped_tools.append(tool.model_copy(update={"name": _to_local_name(tool.name)}))
            else:
                mapped_tools.append(tool)
        return types.ServerResult(types.ListToolsResult(tools=mapped_tools))

    async def _handle_call_tool(req: types.CallToolRequest) -> types.ServerResult:
        remote_name = _to_remote_name(req.params.name)
        if not _matches_local_filter(remote_name):
            return types.ServerResult(
                types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=f"Error: Tool '{req.params.name}' is excluded by local proxy filter.",
                        )
                    ],
                    isError=True,
                )
            )
        arguments = req.params.arguments or {}
        try:
            upstream_res = await bridge.call_upstream(
                lambda s: s.call_tool(remote_name, arguments=arguments),
                allow_retry=True,
            )
            return types.ServerResult(upstream_res)
        except McpError as exc:
            return types.ServerResult(
                types.CallToolResult(
                    content=[types.TextContent(type="text", text=f"Error: {exc.error.message}")],
                    isError=True,
                )
            )
        except Exception as exc:
            return types.ServerResult(
                types.CallToolResult(
                    content=[types.TextContent(type="text", text=f"Error calling remote tool '{remote_name}': {exc}")],
                    isError=True,
                )
            )

    async def _handle_list_resources(req: types.ListResourcesRequest) -> types.ServerResult:
        try:
            upstream_res = await bridge.call_upstream(lambda s: s.list_resources(), allow_retry=True)
            return types.ServerResult(upstream_res)
        except McpError:
            return types.ServerResult(types.ListResourcesResult(resources=[]))

    async def _handle_list_resource_templates(
        req: types.ListResourceTemplatesRequest,
    ) -> types.ServerResult:
        try:
            upstream_res = await bridge.call_upstream(
                lambda s: s.list_resource_templates(), allow_retry=True
            )
            return types.ServerResult(upstream_res)
        except McpError:
            return types.ServerResult(types.ListResourceTemplatesResult(resourceTemplates=[]))

    async def _handle_read_resource(req: types.ReadResourceRequest) -> types.ServerResult:
        upstream_res = await bridge.call_upstream(
            lambda s: s.read_resource(req.params.uri), allow_retry=True
        )
        return types.ServerResult(upstream_res)

    async def _handle_list_prompts(req: types.ListPromptsRequest) -> types.ServerResult:
        try:
            upstream_res = await bridge.call_upstream(lambda s: s.list_prompts(), allow_retry=True)
            return types.ServerResult(upstream_res)
        except McpError:
            return types.ServerResult(types.ListPromptsResult(prompts=[]))

    async def _handle_get_prompt(req: types.GetPromptRequest) -> types.ServerResult:
        upstream_res = await bridge.call_upstream(
            lambda s: s.get_prompt(req.params.name, arguments=req.params.arguments),
            allow_retry=True,
        )
        return types.ServerResult(upstream_res)

    server.request_handlers[types.ListToolsRequest] = _handle_list_tools
    server.request_handlers[types.CallToolRequest] = _handle_call_tool
    server.request_handlers[types.ListResourcesRequest] = _handle_list_resources
    server.request_handlers[types.ListResourceTemplatesRequest] = _handle_list_resource_templates
    server.request_handlers[types.ReadResourceRequest] = _handle_read_resource
    server.request_handlers[types.ListPromptsRequest] = _handle_list_prompts
    server.request_handlers[types.GetPromptRequest] = _handle_get_prompt

    return server


async def run_stdio_proxy(config: ProxyConfig) -> None:
    """Run the local stdio MCP proxy server until stdin closes."""
    bridge = UpstreamMcpBridge(config)
    server = create_proxy_server(bridge)
    await bridge.start()
    try:
        async with stdio_server() as (read_stream, write_stream):
            init_options = server.create_initialization_options(
                notification_options=NotificationOptions(),
                experimental_capabilities={},
            )
            await server.run(read_stream, write_stream, init_options)
    finally:
        await bridge.close()


async def run_check(config: ProxyConfig) -> Dict[str, Any]:
    """Verify upstream connectivity, transport negotiation, auth, and tool discovery."""
    bridge = UpstreamMcpBridge(config)
    await bridge.start()
    try:
        await bridge.ensure_session()
        tools_res = await bridge.call_upstream(lambda s: s.list_tools(), allow_retry=False)
        filtered = [
            (f"{config.tool_prefix}{t.name}" if config.tool_prefix else t.name)
            for t in tools_res.tools
            if (not config.include_tools or t.name in config.include_tools)
            and (not config.exclude_tools or t.name not in config.exclude_tools)
        ]
        return {
            "status": "ok",
            "transport": bridge.active_transport,
            "url": (bridge.active_url or "").split("?", 1)[0],
            "upstream_server": bridge.server_info.name if bridge.server_info else None,
            "tools_count": len(filtered),
            "tools": filtered,
        }
    finally:
        await bridge.close()


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="projectbrain-mcp-proxy",
        description=(
            "Local Stdio MCP Proxy mapping a remote ProjectBrain HTTP/SSE MCP server "
            "into a local stdio MCP server for AI coding agents."
        ),
    )
    parser.add_argument(
        "--url",
        default=os.getenv("PB_MCP_URL") or os.getenv("PB_URL") or "http://localhost:8080",
        help="Remote ProjectBrain base URL or full /mcp/sse or /mcp-http URL (env: PB_MCP_URL / PB_URL).",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("PB_API_KEY") or os.getenv("PB_TOKEN") or "",
        help="Bearer access token / PAT (env: PB_API_KEY / PB_TOKEN).",
    )
    parser.add_argument(
        "--transport",
        choices=["auto", "streamable-http", "http", "sse"],
        default=os.getenv("PB_MCP_TRANSPORT", "auto"),
        help="Upstream MCP transport: auto (default: streamable-http -> sse fallback), streamable-http, or sse.",
    )
    parser.add_argument(
        "--project-id",
        default=os.getenv("PB_PROJECT_ID") or os.getenv("PB_DEFAULT_USER_ID") or "",
        help="Default ProjectBrain project_id / user_id forwarded on requests (env: PB_PROJECT_ID).",
    )
    parser.add_argument(
        "--source-id",
        default=os.getenv("PB_SOURCE_ID") or "",
        help="Optional default multi-source source_id forwarded on requests (env: PB_SOURCE_ID).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.getenv("PB_MCP_TIMEOUT", "60")),
        help="HTTP request / tool call timeout in seconds (default: 60, env: PB_MCP_TIMEOUT).",
    )
    parser.add_argument(
        "--sse-read-timeout",
        type=float,
        default=float(os.getenv("PB_MCP_SSE_READ_TIMEOUT", "300")),
        help="SSE stream idle read timeout in seconds (default: 300, env: PB_MCP_SSE_READ_TIMEOUT).",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        default=_parse_bool_env(os.getenv("PB_MCP_INSECURE"), False),
        help="Disable TLS certificate verification for self-signed internal servers (env: PB_MCP_INSECURE=true).",
    )
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        help="Extra HTTP header in 'Key: Value' format (repeatable; or set PB_MCP_HEADERS JSON).",
    )
    parser.add_argument(
        "--tool-prefix",
        default=os.getenv("PB_MCP_TOOL_PREFIX", ""),
        help="Optional prefix added to every mapped tool name (env: PB_MCP_TOOL_PREFIX).",
    )
    parser.add_argument(
        "--include-tools",
        default=os.getenv("PB_MCP_INCLUDE_TOOLS", ""),
        help="Optional comma-separated allowlist of remote tool names to expose locally.",
    )
    parser.add_argument(
        "--exclude-tools",
        default=os.getenv("PB_MCP_EXCLUDE_TOOLS", ""),
        help="Optional comma-separated denylist of remote tool names to hide locally.",
    )
    parser.add_argument(
        "--server-name",
        default=os.getenv("PB_MCP_SERVER_NAME", "projectbrain-stdio-proxy"),
        help="Local MCP server name reported during stdio initialize.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Connect to remote ProjectBrain MCP, print JSON diagnostics + mapped tools, and exit.",
    )
    parser.add_argument(
        "--log-level",
        default=os.getenv("PB_MCP_LOG_LEVEL", "WARNING"),
        help="Stderr log level (DEBUG, INFO, WARNING, ERROR). Default: WARNING.",
    )
    return parser


def cli_main(argv: Optional[Sequence[str]] = None) -> None:
    parser = _build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    # Always log exclusively to stderr — stdout is reserved for MCP stdio JSON-RPC frames.
    level = getattr(logging, str(args.log_level).upper(), logging.WARNING)
    logging.basicConfig(
        stream=sys.stderr,
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )

    config = ProxyConfig(
        url=args.url,
        token=args.token or None,
        transport=args.transport,
        project_id=args.project_id or None,
        source_id=args.source_id or None,
        timeout=args.timeout,
        sse_read_timeout=args.sse_read_timeout,
        insecure=bool(args.insecure),
        extra_headers=_parse_header_items(args.header, os.getenv("PB_MCP_HEADERS")),
        tool_prefix=args.tool_prefix or "",
        include_tools=_parse_csv_set(args.include_tools),
        exclude_tools=_parse_csv_set(args.exclude_tools),
        server_name=args.server_name,
    )

    try:
        if args.check:
            report = asyncio.run(run_check(config))
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return
        asyncio.run(run_stdio_proxy(config))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        logger.error("ProjectBrain stdio MCP proxy exited with error: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    cli_main()
