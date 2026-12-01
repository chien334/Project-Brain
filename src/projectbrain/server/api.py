from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from ..core.config import env
from .routes import memory, health, sources, pm, mcp_registry, codegraph, auth, graphify, kb, plugins_v3, master_topology, project_sources, client_kit

logger = logging.getLogger("server")

_WRITE_TOOL_KEYWORDS = (
    "store",
    "delete",
    "sync",
    "ingest",
    "register",
    "register_source",
    "link_sources",
    "auto_link",
    "bind_shared",
    "link",
    "bind",
    "upgrade",
    "reinforce",
    "push",
    "promote",
    "upload",
    "build",
    "generate",
    "export",
    "create",
    "write",
    "extract_images",
    "batch_scan",
    "plan_execution",
    "ocr_image",
    "ocr_pdf",
    "img2md_extract",
    "enable",
    "disable",
    "reload",
    "invalidate",
    "purge",
    "index",
    "triage",
    "toggle",
    "bootstrap",
)

_EXPLICIT_WRITE_TOOLS = {
    "docx_create_document",
    "markdown_convert_to_excel",
    "pptx_create_presentation",
    "pdf_extract_images",
    "pptx_extract_images",
    "ocr_image_to_markdown",
    "ocr_pdf_to_markdown",
    "img2md_extract_image",
    "img2md_extract_folder",
    "migration_batch_scan_logic",
    "migration_plan_execution_phases",
}

_ADMIN_MCP_TOOLS = {
    "projectbrain_toggle_plugin",
}

_READ_ONLY_POST_ROUTES = {
    "/memory/search",
    "/codegraph/query",
    "/graphify/query",
    "/graphify/hybrid-query",
    "/graphify/local-diff",
    "/pm/search",
    "/v3/script-cache/lookup",
    "/v3/planner/test-dag",
    "/v3/oracle/context",
    "/master/hub/discover",
}

_PROTECTED_REST_PREFIXES = (
    "/memory",
    "/codegraph",
    "/graphify",
    "/master",
    "/kb",
    "/sources",
    "/pm",
    "/plugins",
    "/v3",
)


def _is_write_tool(tool_name: str, tool_obj: Optional[Dict[str, Any]] = None) -> bool:
    """Return True if a FastMCP tool performs mutations or disk writes."""
    if isinstance(tool_obj, dict):
        annotations = tool_obj.get("annotations")
        if isinstance(annotations, dict) and annotations.get("readOnlyHint") is False:
            return True
        if tool_obj.get("readOnlyHint") is False:
            return True
    elif tool_obj is not None:
        annotations = getattr(tool_obj, "annotations", None)
        if annotations is not None:
            if isinstance(annotations, dict) and annotations.get("readOnlyHint") is False:
                return True
            if getattr(annotations, "readOnlyHint", None) is False:
                return True
    elif tool_name:
        try:
            from ..ai.mcp import mcp_server
            tools_map = getattr(mcp_server._tool_manager, "_tools", None) or {}
            reg_tool = tools_map.get(tool_name)
            if reg_tool is not None:
                annotations = getattr(reg_tool, "annotations", None)
                if isinstance(annotations, dict) and annotations.get("readOnlyHint") is False:
                    return True
                if getattr(annotations, "readOnlyHint", None) is False:
                    return True
        except Exception:
            pass

    name_lower = (tool_name or "").lower().strip()
    if not name_lower:
        return False

    short_name = name_lower.split("-", 1)[1] if "-" in name_lower else name_lower
    tail_name = name_lower.rsplit("-", 1)[-1] if "-" in name_lower else name_lower

    if name_lower in _EXPLICIT_WRITE_TOOLS or short_name in _EXPLICIT_WRITE_TOOLS or tail_name in _EXPLICIT_WRITE_TOOLS:
        return True

    if any(kw in name_lower for kw in _WRITE_TOOL_KEYWORDS):
        return True

    return False


def _is_admin_tool(tool_name: str) -> bool:
    """Return True if a FastMCP tool requires the admin role."""
    name_lower = (tool_name or "").lower().strip()
    if not name_lower:
        return False

    short_name = name_lower.split("-", 1)[1] if "-" in name_lower else name_lower
    tail_name = name_lower.rsplit("-", 1)[-1] if "-" in name_lower else name_lower
    return (
        name_lower in _ADMIN_MCP_TOOLS
        or short_name in _ADMIN_MCP_TOOLS
        or tail_name in _ADMIN_MCP_TOOLS
    )


def _redact_database_url(db_url: Optional[str]) -> str:
    """Return a credential-free database descriptor safe for logs."""
    if not db_url:
        return "sqlite"
    if db_url.startswith("sqlite"):
        return "sqlite"
    try:
        parsed = urlparse(db_url)
        if parsed.scheme and parsed.hostname:
            port_part = f":{parsed.port}" if parsed.port else ""
            return f"{parsed.scheme}://{parsed.hostname}{port_part}"
        if parsed.scheme:
            return f"{parsed.scheme}://[REDACTED]"
    except Exception:
        pass
    return re.sub(r"://[^/@]+@", "://[REDACTED]@", str(db_url))


_SESSION_ID_RE = re.compile(r"(session_id=[a-zA-Z0-9_\-]+)")
_SSE_BUFFER_MAX_BYTES = 8 * 1024 * 1024


def _parse_allowed_tools(allowed_tools_str: Optional[str]) -> Optional[List[str]]:
    """Return explicit allowed tool names, or None when '*' permits all tools."""
    raw = (allowed_tools_str or "*").strip() or "*"
    if raw == "*":
        return None
    if raw == "__none__":
        return []
    return [t.strip() for t in raw.split(",") if t.strip()]


def _filter_tools_list(
    tools: List[Dict[str, Any]],
    role: str,
    allowed_tools_str: str,
) -> List[Dict[str, Any]]:
    allowed_list = _parse_allowed_tools(allowed_tools_str)
    filtered_tools: List[Dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        tool_name = tool.get("name", "")
        short_tool_name = tool_name.split("-", 1)[1] if "-" in tool_name else tool_name
        if allowed_list is not None:
            if tool_name not in allowed_list and short_tool_name not in allowed_list:
                continue
        if role == "reader" and _is_write_tool(tool_name, tool):
            continue
        if role != "admin" and _is_admin_tool(tool_name):
            continue
        filtered_tools.append(tool)
    return filtered_tools


def _filter_jsonrpc_tools_payload(
    text: str,
    role: str,
    allowed_tools_str: str,
) -> Optional[str]:
    """Filter `result.tools` inside a JSON-RPC payload; return updated JSON or None if unchanged."""
    if "result" not in text or "tools" not in text:
        return None
    try:
        res_json = json.loads(text)
    except Exception:
        return None
    if (
        isinstance(res_json, dict)
        and isinstance(res_json.get("result"), dict)
        and isinstance(res_json["result"].get("tools"), list)
    ):
        tools = res_json["result"]["tools"]
        if not all(isinstance(t, dict) and "name" in t for t in tools):
            return None
        res_json["result"]["tools"] = _filter_tools_list(tools, role, allowed_tools_str)
        return json.dumps(res_json)
    return None


class SSEFilter:
    """CRLF-preserving, chunk-safe SSE transformer for MCP token injection & tools/list filtering."""

    def __init__(
        self,
        role: str,
        allowed_tools_str: str,
        *,
        inject_token: Optional[str] = None,
        inject_project_id: Optional[str] = None,
    ):
        self.role = role
        self.allowed_tools_str = allowed_tools_str or "*"
        self.inject_token = inject_token
        self.inject_project_id = inject_project_id
        self._need_tool_filter = (self.role != "admin") or (self.allowed_tools_str != "*")
        self._buffer = b""

    def _transform_line(self, line: str) -> str:
        if line.endswith("\r\n"):
            body, ending = line[:-2], "\r\n"
        elif line.endswith("\n"):
            body, ending = line[:-1], "\n"
        elif line.endswith("\r"):
            body, ending = line[:-1], "\r"
        else:
            body, ending = line, ""

        if not body.startswith("data:"):
            return line

        data_content = body[5:].strip()
        changed = False

        if self.inject_token and "session_id=" in data_content and "token=" not in data_content:
            extra_params = f"&token={quote(self.inject_token, safe='')}"
            if (
                self.inject_project_id
                and "project_id=" not in data_content
                and "user_id=" not in data_content
            ):
                extra_params += f"&project_id={quote(self.inject_project_id, safe='/@:-_.')}"
            new_data = _SESSION_ID_RE.sub(
                lambda m: f"{m.group(1)}{extra_params}",
                data_content,
                count=1,
            )
            if new_data != data_content:
                data_content = new_data
                changed = True

        if self._need_tool_filter and data_content.startswith("{") and data_content.endswith("}"):
            filtered = _filter_jsonrpc_tools_payload(data_content, self.role, self.allowed_tools_str)
            if filtered is not None:
                data_content = filtered
                changed = True

        if not changed:
            return line
        return f"data: {data_content}{ending}"

    def _transform_text(self, text: str) -> str:
        if not text:
            return text
        need_session = bool(self.inject_token and "session_id=" in text)
        need_tools = bool(self._need_tool_filter and "result" in text and "tools" in text)
        if not need_session and not need_tools:
            return text
        return "".join(self._transform_line(line) for line in text.splitlines(keepends=True))

    def process_chunk(self, chunk: bytes) -> bytes:
        """Transform a single chunk while preserving exact CRLF/LF line endings."""
        if not chunk:
            return chunk
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError:
            return chunk
        transformed = self._transform_text(text)
        return transformed.encode("utf-8") if transformed != text else chunk

    def feed(self, chunk: bytes, *, more_body: bool = True) -> bytes:
        """Stream-safe incremental transform buffering incomplete lines across ASGI chunks."""
        if chunk:
            self._buffer += chunk
        if not self._buffer:
            return b""

        if more_body:
            last_nl = self._buffer.rfind(b"\n")
            if last_nl == -1:
                if len(self._buffer) >= _SSE_BUFFER_MAX_BYTES:
                    flushed = self._buffer
                    self._buffer = b""
                    return self.process_chunk(flushed)
                return b""
            complete = self._buffer[: last_nl + 1]
            self._buffer = self._buffer[last_nl + 1 :]
            return self.process_chunk(complete)

        remaining = self._buffer
        self._buffer = b""
        return self.process_chunk(remaining)


async def _send_json_response(send: Send, status_code: int, payload: Dict[str, Any]) -> None:
    body = json.dumps(payload).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


async def _send_text_response(send: Send, status_code: int, text: str) -> None:
    body = text.encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class _McpAsgiMiddleware:
    """Pure-ASGI middleware routing /mcp (SSE) and /mcp-http (Streamable HTTP) around BaseHTTPMiddleware.

    Starlette's BaseHTTPMiddleware breaks ASGI streaming transports (SseServerTransport,
    StreamableHTTPServerTransport) with StreamingResponse/call_next finalization errors on
    Python 3.10+ / Starlette. Handling /mcp and /mcp-http directly at the ASGI layer avoids
    BaseHTTPMiddleware completely while enforcing full authentication, RBAC, project scoping,
    ContextVar propagation, SSE anti-buffering headers, token injection, and CRLF-safe
    tools/list filtering for both transports.
    """

    def __init__(self, app: ASGIApp, mcp_state: Dict[str, Any]) -> None:
        self.app = app
        self.mcp_state = mcp_state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "") or ""
        is_http_transport = path == "/mcp-http" or path.startswith("/mcp-http/")
        is_sse_transport = path == "/mcp" or path.startswith("/mcp/")
        if not is_http_transport and not is_sse_transport:
            await self.app(scope, receive, send)
            return

        start = time.time()
        method = (scope.get("method") or "GET").upper()
        logged_status = 500
        req = Request(scope)
        token = auth.extract_bearer_token(req)
        req_project_id = (
            req.query_params.get("project_id")
            or req.query_params.get("user_id")
            or (req.headers.get("X-PB-Project-Id") or "").strip()
            or None
        )

        try:
            body_bytes = b""
            downstream_receive: Receive = receive
            payload: Any = {}

            if method == "POST":
                body_chunks: List[bytes] = []
                more_body = True
                while more_body:
                    msg = await receive()
                    msg_type = msg.get("type")
                    if msg_type == "http.request":
                        chunk = msg.get("body", b"")
                        if chunk:
                            body_chunks.append(chunk)
                        more_body = bool(msg.get("more_body", False))
                    elif msg_type == "http.disconnect":
                        logged_status = 499
                        return
                body_bytes = b"".join(body_chunks)

                body_sent = False

                async def replay_receive() -> Message:
                    nonlocal body_sent
                    if not body_sent:
                        body_sent = True
                        return {"type": "http.request", "body": body_bytes, "more_body": False}
                    return await receive()

                downstream_receive = replay_receive
                if body_bytes:
                    try:
                        payload = json.loads(body_bytes)
                    except Exception:
                        payload = {}

            rpc_id = payload.get("id") if isinstance(payload, dict) else None

            async def reject_403(message_text: str, code: int = -32003, err_id: Any = rpc_id) -> None:
                nonlocal logged_status
                logged_status = 403
                if method == "POST" or is_http_transport:
                    await _send_json_response(
                        send,
                        403,
                        {
                            "jsonrpc": "2.0",
                            "error": {"code": code, "message": message_text},
                            "id": err_id,
                        },
                    )
                else:
                    await _send_text_response(send, 403, message_text)

            if not token:
                if method == "POST" or is_http_transport:
                    await reject_403(
                        "Authentication required. Please provide a Bearer token in the Authorization header or query params.",
                        code=-32001,
                    )
                else:
                    await reject_403(
                        "Authentication required. Please provide a token parameter.",
                        code=-32001,
                    )
                return

            account = auth.get_authenticated_account(req)
            if not account:
                if method == "POST" or is_http_transport:
                    await reject_403("Permission denied: Invalid access token.", code=-32003)
                else:
                    await reject_403("Permission denied: Invalid token.", code=-32003)
                return

            role = account.get("role") or "reader"
            allowed_tools_str = account.get("allowed_tools") or "*"
            allowed_projects_str = account.get("allowed_projects") or "*"

            if req_project_id and not auth.is_project_allowed(req_project_id, allowed_projects_str):
                await reject_403(
                    f"Permission denied: Account is not authorized for project '{req_project_id}'."
                )
                return

            if method == "POST":
                rpc_items: List[Dict[str, Any]] = []
                if isinstance(payload, dict):
                    rpc_items = [payload]
                elif isinstance(payload, list):
                    rpc_items = [item for item in payload if isinstance(item, dict)]

                allowed_list = _parse_allowed_tools(allowed_tools_str)
                for item in rpc_items:
                    if item.get("method") != "tools/call":
                        continue
                    item_id = item.get("id")
                    params = item.get("params")
                    if not isinstance(params, dict):
                        params = {}
                    tool_name = params.get("name", "") or ""
                    tool_args = params.get("arguments")

                    if isinstance(tool_args, dict):
                        arg_proj = tool_args.get("project_id") or tool_args.get("user_id")
                        if (
                            isinstance(arg_proj, str)
                            and arg_proj.strip()
                            and not auth.is_project_allowed(arg_proj, allowed_projects_str)
                        ):
                            await reject_403(
                                f"Permission denied: Account is not authorized for project '{arg_proj}'.",
                                err_id=item_id,
                            )
                            return

                    if allowed_list is not None:
                        short_tool_name = tool_name.split("-", 1)[1] if "-" in tool_name else tool_name
                        if tool_name not in allowed_list and short_tool_name not in allowed_list:
                            await reject_403(
                                f"Permission denied: Your account is not authorized to call tool '{tool_name}'.",
                                err_id=item_id,
                            )
                            return

                    if role == "reader" and _is_write_tool(tool_name):
                        await reject_403(
                            f"Permission denied: Read-only accounts cannot execute modifying tool '{tool_name}'.",
                            err_id=item_id,
                        )
                        return

                    if _is_admin_tool(tool_name) and role != "admin":
                        await reject_403(
                            f"Permission denied: Admin role required to execute tool '{tool_name}'.",
                            err_id=item_id,
                        )
                        return

            base_root = (scope.get("root_path") or "").rstrip("/")
            if is_http_transport:
                session_mgr = self.mcp_state.get("session_manager")
                if (
                    session_mgr is not None
                    and hasattr(session_mgr, "_task_group")
                    and session_mgr._task_group is None
                ):
                    logged_status = 503
                    await _send_json_response(
                        send,
                        503,
                        {
                            "jsonrpc": "2.0",
                            "error": {
                                "code": -32000,
                                "message": (
                                    "Streamable HTTP transport is not initialized (ASGI lifespan has not started). "
                                    "Run the server with ASGI lifespan enabled or connect via /mcp/sse."
                                ),
                            },
                            "id": rpc_id,
                        },
                    )
                    return

                streamable_http_path = self.mcp_state.get("streamable_http_path", "/mcp")
                sub = path[len("/mcp-http") :]
                if not sub or sub == "/":
                    sub = streamable_http_path
                elif not sub.startswith(streamable_http_path):
                    sub = streamable_http_path.rstrip("/") + sub
                mcp_root_path = f"{base_root}/mcp-http"
                target_app = self.mcp_state["http_app"]
            else:
                sub = path[len("/mcp") :] or "/"
                # Rewrite accidental POSTs to /mcp, /mcp/sse, or /mcp/messages -> /messages/
                if method == "POST" and sub in ("/", "/sse", "/messages"):
                    sub = "/messages/"
                mcp_root_path = f"{base_root}/mcp"
                target_app = self.mcp_state["sse_app"]

            mcp_scope: Scope = {
                **scope,
                "path": sub,
                "raw_path": sub.encode("utf-8"),
                "root_path": mcp_root_path,
            }

            need_tool_filter = (role != "admin") or (allowed_tools_str != "*")
            inject_sse_token = (not is_http_transport) and (method == "GET")
            sse_filter: Optional[SSEFilter] = None
            is_sse_response = False
            buffer_json_response = False
            held_start_msg: Optional[Message] = None
            json_chunks: List[bytes] = []

            async def wrapped_send(message: Message) -> None:
                nonlocal logged_status, sse_filter, is_sse_response, buffer_json_response, held_start_msg

                msg_type = message.get("type")
                if msg_type == "http.response.start":
                    logged_status = int(message.get("status", 200))
                    message.setdefault("headers", [])
                    headers = MutableHeaders(scope=message)
                    content_type = (headers.get("content-type") or "").lower()
                    is_sse_response = "text/event-stream" in content_type
                    is_json_response = "application/json" in content_type

                    if is_sse_response:
                        headers["X-Accel-Buffering"] = "no"
                        existing_cc = (headers.get("cache-control") or "").strip()
                        if "no-cache" not in existing_cc.lower():
                            headers["Cache-Control"] = (
                                f"no-cache, {existing_cc}" if existing_cc else "no-cache"
                            )
                        if logged_status == 200 and (inject_sse_token or need_tool_filter):
                            sse_filter = SSEFilter(
                                role,
                                allowed_tools_str,
                                inject_token=token if inject_sse_token else None,
                                inject_project_id=req_project_id if inject_sse_token else None,
                            )
                            if "content-length" in headers:
                                del headers["content-length"]
                        await send(message)
                        return

                    if is_json_response and logged_status == 200 and need_tool_filter:
                        buffer_json_response = True
                        held_start_msg = message
                        return

                    await send(message)
                    return

                if msg_type == "http.response.body":
                    chunk = message.get("body", b"") or b""
                    more_body = bool(message.get("more_body", False))

                    if is_sse_response and sse_filter is not None:
                        transformed = sse_filter.feed(chunk, more_body=more_body)
                        if transformed or not more_body:
                            await send(
                                {
                                    "type": "http.response.body",
                                    "body": transformed,
                                    "more_body": more_body,
                                }
                            )
                        return

                    if buffer_json_response and held_start_msg is not None:
                        if chunk:
                            json_chunks.append(chunk)
                        if not more_body:
                            raw_body = b"".join(json_chunks)
                            try:
                                text = raw_body.decode("utf-8")
                                filtered_json = _filter_jsonrpc_tools_payload(
                                    text, role, allowed_tools_str
                                )
                                if filtered_json is not None:
                                    raw_body = filtered_json.encode("utf-8")
                            except Exception:
                                pass
                            held_start_msg.setdefault("headers", [])
                            headers = MutableHeaders(scope=held_start_msg)
                            headers["content-length"] = str(len(raw_body))
                            start_to_send = held_start_msg
                            held_start_msg = None
                            buffer_json_response = False
                            await send(start_to_send)
                            await send(
                                {
                                    "type": "http.response.body",
                                    "body": raw_body,
                                    "more_body": False,
                                }
                            )
                        return

                await send(message)

            role_ctx_token = None
            proj_ctx_token = None
            try:
                from ..ai.mcp import mcp_request_project_id, mcp_request_role

                role_ctx_token = mcp_request_role.set(role)
                if req_project_id:
                    proj_ctx_token = mcp_request_project_id.set(req_project_id)
            except Exception:
                pass

            try:
                await target_app(mcp_scope, downstream_receive, wrapped_send)
            finally:
                if role_ctx_token is not None:
                    try:
                        from ..ai.mcp import mcp_request_role

                        mcp_request_role.reset(role_ctx_token)
                    except Exception:
                        pass
                if proj_ctx_token is not None:
                    try:
                        from ..ai.mcp import mcp_request_project_id

                        mcp_request_project_id.reset(proj_ctx_token)
                    except Exception:
                        pass
        finally:
            process_time = (time.time() - start) * 1000
            logger.info(f"{method} {path} - {logged_status} ({process_time:.2f}ms)")


def create_app() -> FastAPI:
    from ..ai.mcp import mcp_server

    def _build_mcp_transports() -> Dict[str, Any]:
        # Reset FastMCP's cached session manager so each FastAPI app instance
        # (or restarted TestClient lifespan) owns a fresh StreamableHTTPSessionManager.
        if hasattr(mcp_server, "_session_manager"):
            mcp_server._session_manager = None
        sse_app = mcp_server.sse_app()
        http_app = mcp_server.streamable_http_app()
        session_mgr = getattr(mcp_server, "_session_manager", None)
        if session_mgr is None:
            try:
                session_mgr = mcp_server.session_manager
            except Exception:
                session_mgr = None
        streamable_http_path = (
            getattr(getattr(mcp_server, "settings", None), "streamable_http_path", "/mcp")
            or "/mcp"
        )
        return {
            "sse_app": sse_app,
            "http_app": http_app,
            "session_manager": session_mgr,
            "streamable_http_path": streamable_http_path,
        }

    mcp_state = _build_mcp_transports()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        auth.init_auth_system()
        try:
            from ..ai.runtime_settings import sync_ai_settings_from_db

            sync_ai_settings_from_db()
        except Exception as exc:
            logger.debug(f"Failed to sync persisted AI settings on startup: {exc}")

        session_mgr = mcp_state.get("session_manager")
        if session_mgr is not None and getattr(session_mgr, "_has_started", False):
            refreshed = _build_mcp_transports()
            mcp_state["http_app"] = refreshed["http_app"]
            mcp_state["session_manager"] = refreshed["session_manager"]
            session_mgr = mcp_state["session_manager"]

        logger.info(
            f"ProjectBrain Server running (database: {_redact_database_url(getattr(env, 'database_url', None))})"
        )

        if session_mgr is not None and hasattr(session_mgr, "run"):
            async with session_mgr.run():
                yield
        else:
            yield

    app = FastAPI(title="ProjectBrain API", version="1.2.2", lifespan=lifespan)

    @app.middleware("http")
    async def add_sse_headers(request: Request, call_next):
        response = await call_next(request)
        if response.headers.get("content-type") == "text/event-stream":
            response.headers["X-Accel-Buffering"] = "no"
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.middleware("http")
    async def rest_auth_middleware(request: Request, call_next):
        if not auth._is_rest_auth_required():
            return await call_next(request)

        method = request.method.upper()
        if method == "OPTIONS":
            return await call_next(request)

        path = request.url.path
        normalized_path = path.rstrip("/") or "/"

        # Exempt public/auth/docs/Web UI/MCP endpoints
        if (
            normalized_path
            in (
                "/",
                "/login",
                "/register",
                "/app",
                "/health",
                "/auth/config",
                "/auth/login",
                "/auth/register",
                "/auth/logout",
                "/auth/verify",
                "/docs",
                "/openapi.json",
                "/redoc",
            )
            or path.startswith("/docs/")
            or path.startswith("/redoc/")
            or path.startswith("/app/")
            or path.startswith("/static/")
            or path.startswith("/dashboard")
            or path.startswith("/mcp")
            or normalized_path == "/client-kit"
            or path.startswith("/client-kit/")
        ):
            return await call_next(request)

        is_self_service_auth_route = (
            normalized_path in ("/auth/me", "/auth/change-password")
            or normalized_path == "/auth/sessions"
            or path.startswith("/auth/sessions/")
            or normalized_path == "/auth/api-keys"
            or path.startswith("/auth/api-keys/")
        )
        is_admin_plugin_route = (
            method in ("POST", "PUT", "PATCH", "DELETE")
            and (normalized_path == "/plugins" or path.startswith("/plugins/"))
        )
        is_admin_ai_settings_route = (
            normalized_path in ("/pm/ai-settings", "/pm/ai-settings/test")
            and method in ("PUT", "POST", "PATCH", "DELETE")
        )
        is_admin_route = (
            (
                (normalized_path == "/auth" or path.startswith("/auth/"))
                and not is_self_service_auth_route
            )
            or normalized_path == "/memory/mcp"
            or path.startswith("/memory/mcp/")
            or is_admin_plugin_route
            or is_admin_ai_settings_route
        )
        is_protected_route = (
            is_self_service_auth_route
            or is_admin_route
            or any(
                normalized_path == prefix or path.startswith(prefix + "/")
                for prefix in _PROTECTED_REST_PREFIXES
            )
        )

        if not is_protected_route:
            return await call_next(request)

        account = auth.get_authenticated_account(request)
        if not account:
            return JSONResponse(
                status_code=401,
                content={"detail": "Authentication required: Valid Bearer token required."},
            )

        role = account.get("role", "")
        if is_admin_route and role != "admin":
            return JSONResponse(
                status_code=403,
                content={"detail": "Permission denied: Admin role required."},
            )

        if role == "reader" and method in ("POST", "PUT", "PATCH", "DELETE"):
            if not is_self_service_auth_route and not (method == "POST" and normalized_path in _READ_ONLY_POST_ROUTES):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Permission denied: Read-only accounts cannot perform mutating operations."},
                )

        allowed_projects_str = (account.get("allowed_projects") or "*").strip()
        if allowed_projects_str != "*" and not is_self_service_auth_route:
            req_project_id = request.query_params.get("project_id") or request.query_params.get("user_id")
            if req_project_id and not auth.is_project_allowed(req_project_id, allowed_projects_str):
                return JSONResponse(
                    status_code=403,
                    content={"detail": f"Permission denied: Account is not authorized for project '{req_project_id}'."},
                )

        return await call_next(request)

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        start = time.time()
        response = await call_next(request)
        process_time = (time.time() - start) * 1000
        logger.info(f"{request.method} {request.url.path} - {response.status_code} ({process_time:.2f}ms)")
        return response

    # Pure-ASGI middleware added AFTER all BaseHTTPMiddleware layers so /mcp and /mcp-http
    # bypass BaseHTTPMiddleware completely (fixing Starlette StreamingResponse crashes).
    app.add_middleware(_McpAsgiMiddleware, mcp_state=mcp_state)

    # Pure-ASGI CORSMiddleware added LAST so it is OUTERMOST and handles preflight +
    # CORS headers (including Mcp-Session-Id) for both MCP transports and REST routes.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id"],
    )

    app.include_router(health.router)
    app.include_router(memory.router, prefix="/memory", tags=["memory"])
    app.include_router(mcp_registry.router, prefix="/memory/mcp", tags=["mcp"])
    app.include_router(codegraph.router, prefix="/codegraph", tags=["codegraph"])
    app.include_router(auth.router, prefix="/auth", tags=["auth"])
    app.include_router(project_sources.router)
    app.include_router(sources.router)
    app.include_router(graphify.router)
    app.include_router(master_topology.router)
    app.include_router(kb.router)
    app.include_router(plugins_v3.router)
    app.include_router(pm.router, prefix="/pm", tags=["pm"])
    app.include_router(client_kit.router)
    logger.info("Registered pure-ASGI MCP transports at /mcp (SSE) and /mcp-http (Streamable HTTP)")

    # Serve static assets and clean multi-route SPA pages
    static_path = Path(__file__).parent / "static"
    if static_path.exists():
        static_root = static_path.resolve()
        index_html_path = static_root / "index.html"

        def _serve_spa_or_static(route_path: str) -> FileResponse:
            clean_rel = (route_path or "").lstrip("/")
            if clean_rel:
                candidate = (static_root / clean_rel).resolve()
                if candidate.is_relative_to(static_root) and candidate.is_file():
                    return FileResponse(str(candidate))
            return FileResponse(str(index_html_path))

        def _redirect_to_overview(request: Request) -> RedirectResponse:
            target = "/app/overview"
            if request.url.query:
                target = f"{target}?{request.url.query}"
            return RedirectResponse(url=target, status_code=307)

        app.mount("/static", StaticFiles(directory=str(static_path)), name="static")

        @app.get("/", include_in_schema=False)
        async def root_redirect(request: Request):
            return _redirect_to_overview(request)

        @app.get("/login", include_in_schema=False)
        async def spa_login():
            return FileResponse(str(index_html_path))

        @app.get("/register", include_in_schema=False)
        async def spa_register():
            return FileResponse(str(index_html_path))

        @app.get("/app", include_in_schema=False)
        async def app_root_redirect(request: Request):
            return _redirect_to_overview(request)

        @app.get("/app/{route_path:path}", include_in_schema=False)
        async def app_spa(route_path: str):
            return _serve_spa_or_static(route_path)

        @app.get("/dashboard", include_in_schema=False)
        async def dashboard_root():
            return FileResponse(str(index_html_path))

        @app.get("/dashboard/{route_path:path}", include_in_schema=False)
        async def dashboard_spa(route_path: str):
            return _serve_spa_or_static(route_path)

        logger.info("Mounted static assets at /static and SPA routes at /, /login, /register, /app, /dashboard")
    else:
        logger.warning(f"Static directory not found at {static_path}, dashboard mount skipped.")

    return app
