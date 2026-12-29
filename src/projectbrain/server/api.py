# Copyright (c) 2025-2026 LE QUYET CHIEN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
import asyncio
import importlib
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

from ..core.config import env
from ..core.ownership_seal import enforce_startup_seal
from ..gateway.project_memberships import (
    build_effective_memberships_map,
    resolve_effective_mcp_tools_for_project,
    resolve_membership_role,
)
from ..gateway.proxy import retention_purge_loop
from ..gateway.schema import ensure_gateway_schema
from ..gateway.upstream_pool import registry as upstream_registry
from ..graphify_engine.mistake_consolidator import (
    ensure_mistake_signal_observer_registered,
    mistake_consolidation_loop,
)
from ..workflows.artifacts import purge_expired_artifacts
from .routes import memory, health, legal, sources, doc_build, doc_cross_project, pm, mcp_registry, codegraph, auth, graphify, kb, plugins_v3, master_topology, project_sources, client_kit, oauth_broker, gateway_v1, pm_team, admin_gateway, workflows
from .routes.auth import (
    get_current_request_auth_context,
    request_allowed_projects_ctx,
    request_auth_method_ctx,
    request_capabilities_ctx,
    request_has_default_token_ctx,
    request_persona_ctx,
    request_role_ctx,
    request_username_ctx,
)
from .security_guards import SlidingWindowRateLimiter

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
    "rollback",
    "approve",
    "publish",
    "transition",
    "archive",
    "deprecate",
    "restore",
    "signoff",
    "baseline",
    "freeze",
    "comment",
    "patch",
    "waive",
    "feedback",
    "learn",
    "revoke",
    "manage_working_set",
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
    "projectbrain_manage_working_set",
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
    "/pm/search/stream",
    "/pm/copilot/unified-search",
    "/v3/script-cache/lookup",
    "/v3/planner/test-dag",
    "/v3/oracle/context",
    "/master/hub/discover",
    "/dms/discover",
}

_READ_ONLY_TEMPLATE_RENDER_RE = re.compile(r"^/templates/[^/]+/render-export$")

_PROTECTED_REST_PREFIXES = (
    "/memory",
    "/codegraph",
    "/graphify",
    "/master",
    "/kb",
    "/sources",
    "/pm",
    "/pm/team",
    "/pm/projects",
    "/admin/gateway",
    "/audit",
    "/plugins",
    "/v3",
    "/dms",
    "/ba",
    "/qa",
    "/portal",
    "/learning",
    "/notifications",
    "/client-kit/reports",
    "/workflows",
    "/templates",
    "/translate",
    "/legal",
)

_PROJECT_SCOPED_PREFIXES = (
    "/memory",
    "/codegraph",
    "/graphify",
    "/master",
    "/kb",
    "/sources",
    "/dms",
    "/ba",
    "/qa",
    "/portal",
    "/learning",
    "/notifications",
    "/v3",
    "/client-kit/reports",
    "/workflows",
    "/templates",
    "/translate",
)

_MCP_PROJECT_ARG_KEYS: Tuple[str, ...] = (
    "project_id",
    "user_id",
    "base_project_id",
    "target_project_id",
    "source_project_id",
)

_REST_PATH_PROJECT_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^/codegraph/projects/(.+)$"),
    re.compile(r"^/master/projects/([^/]+)/branches(?:/.*)?$"),
    re.compile(r"^/master/projects/([^/]+)(?:/.*)?$"),
)


def _extract_rest_path_project_id(normalized_path: str) -> Optional[str]:
    for pat in _REST_PATH_PROJECT_PATTERNS:
        m = pat.match(normalized_path)
        if m:
            raw = unquote(m.group(1)).strip()
            if raw:
                return raw
    return None

_CLIENT_ALLOWED_GET_EXACT = frozenset(
    {
        "/auth/me",
        "/auth/sessions",
        "/auth/personas",
        "/notifications/feed",
        "/sources/documents",
        "/learning/rules",
        "/learning/feedback",
        "/learning/pitfalls-page",
        "/dms/my-accessible-docs",
        "/dms/working-sets",
    }
)

_CLIENT_ALLOWED_GET_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^/portal(?:/.*)?$"),
    re.compile(r"^/sources/documents/[^/]+/versions$"),
    re.compile(r"^/sources/documents/[^/]+/versions/[^/]+/content$"),
    re.compile(r"^/sources/documents/[^/]+/versions/[^/]+/download$"),
    re.compile(r"^/sources/documents/[^/]+/versions/[^/]+/comments$"),
    re.compile(r"^/sources/documents/[^/]+/diff$"),
    re.compile(r"^/dms/working-sets/[^/]+$"),
)

_CLIENT_ALLOWED_WRITE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^/sources/documents/[^/]+/versions/[^/]+/comments$"),
    re.compile(r"^/learning/feedback$"),
    re.compile(r"^/portal/uat/cycles/[^/]+/client-signoff$"),
)

_CLIENT_ALLOWED_SCOPE_POST_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^/dms/discover$"),
    re.compile(r"^/dms/working-sets$"),
    re.compile(r"^/dms/working-sets/deactivate$"),
    re.compile(r"^/dms/working-sets/[^/]+/activate$"),
    re.compile(r"^/dms/working-sets/[^/]+/deactivate$"),
)

_CLIENT_ALLOWED_SCOPE_MUTATION_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^/dms/working-sets/[^/]+$"),
)

_WORKFLOW_RUNNER_POST_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^/workflows/clients/register$"),
    re.compile(r"^/workflows/clients/[^/]+/heartbeat$"),
    re.compile(r"^/workflows/clients/[^/]+/poll$"),
    re.compile(r"^/workflows/clients/[^/]+/tasks/[^/]+/(?:ack|log|artifact|complete)$"),
)

_TRACKER_WEBHOOK_POST_RE = re.compile(r"^/v3/webhooks/tracker/[^/]+$")

_CLIENT_SELF_SERVICE_POST_PATHS = frozenset(
    {
        "/auth/logout",
        "/auth/change-password",
        "/auth/me/active-persona",
    }
)

_client_write_rate_limiter = SlidingWindowRateLimiter()

def _build_csp_header() -> str:
    """Build air-gapped Content-Security-Policy with zero external CDNs or inline scripts."""
    server_mode = str(os.getenv("PB_SERVER_MODE") or "standard").strip().lower()
    if server_mode not in ("standard", "dedicated_project"):
        server_mode = "standard"
    # Zero inline <script> or inline event handlers remain in index.html/app.js/modules/,
    # so script-src 'self' applies cleanly in both standard and dedicated_project modes.
    _ = server_mode
    return (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "font-src 'self' data:; "
        "img-src 'self' data: blob:; "
        "connect-src 'self' ws: wss:; "
        "base-uri 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'none'"
    )


_DEFAULT_CSP_HEADER = _build_csp_header()

_V31_OPTIONAL_ROUTER_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("docs_governance", "", "docs-governance"),
    ("doc_scope", "", "doc-scope"),
    ("ba", "/ba", "ba"),
    ("qa_uat", "/qa", "qa"),
    ("learning", "/learning", "learning"),
    ("portal", "/portal", "portal"),
    ("onboarding_hub", "", "onboarding"),
    ("templates", "", "templates"),
    ("translate", "", "translate"),
)


def _is_client_allowed_get(normalized_path: str) -> bool:
    if normalized_path in _CLIENT_ALLOWED_GET_EXACT:
        return True
    return any(p.match(normalized_path) for p in _CLIENT_ALLOWED_GET_PATTERNS)


def _is_client_allowed_write(normalized_path: str) -> bool:
    return any(p.match(normalized_path) for p in _CLIENT_ALLOWED_WRITE_PATTERNS)


def _is_client_allowed_scope_post(normalized_path: str) -> bool:
    return any(p.match(normalized_path) for p in _CLIENT_ALLOWED_SCOPE_POST_PATTERNS)


def _is_client_allowed_scope_mutation(normalized_path: str) -> bool:
    return any(p.match(normalized_path) for p in _CLIENT_ALLOWED_SCOPE_MUTATION_PATTERNS)


def _resolve_cors_origins() -> List[str]:
    raw = (
        os.getenv("PB_CORS_ALLOW_ORIGINS")
        or os.getenv("PB_CORS_ORIGINS")
        or ""
    ).strip()
    if not raw:
        return ["*"]
    origins = [item.strip() for item in raw.split(",") if item.strip()]
    return origins or ["*"]


def _include_optional_v31_routers(app: FastAPI) -> List[str]:
    """Safely try-import and mount optional v3.1 routers without Wave 1/2/3 conflicts."""
    mounted: List[str] = []
    for mod_name, default_prefix, tag in _V31_OPTIONAL_ROUTER_SPECS:
        fq_mod = f".routes.{mod_name}"
        try:
            mod = importlib.import_module(fq_mod, package=__package__ or "projectbrain.server")
        except ModuleNotFoundError as exc:
            if exc.name and (
                exc.name == f"projectbrain.server.routes.{mod_name}"
                or exc.name.endswith(f".{mod_name}")
            ):
                logger.debug(f"Optional v3.1 router '{mod_name}' not present yet; skipping mount.")
                continue
            logger.warning(f"Optional v3.1 router '{mod_name}' skipped due to missing dependency: {exc}")
            continue
        except ImportError as exc:
            logger.debug(f"Optional v3.1 router '{mod_name}' skipped due to ImportError: {exc}")
            continue

        router_obj = getattr(mod, "router", None)
        if router_obj is None:
            logger.debug(f"Optional v3.1 module '{mod_name}' defines no 'router'; skipping.")
            continue

        router_prefix = (getattr(router_obj, "prefix", "") or "").strip()
        if router_prefix or not default_prefix:
            app.include_router(router_obj)
        else:
            route_paths = [
                str(getattr(r, "path", "") or "")
                for r in getattr(router_obj, "routes", [])
            ]
            has_prefixed_paths = any(
                p == default_prefix
                or p.startswith(default_prefix + "/")
                or p.startswith("/sources/")
                or p.startswith("/dms/")
                or p.startswith("/notifications/")
                for p in route_paths
            )
            if has_prefixed_paths:
                app.include_router(router_obj)
            else:
                app.include_router(router_obj, prefix=default_prefix, tags=[tag])

        extra_router = getattr(mod, "extra_router", None) or getattr(mod, "sources_router", None)
        if extra_router is not None:
            app.include_router(extra_router)

        mounted.append(mod_name)
    return mounted


def _is_write_tool(tool_name: str, tool_obj: Optional[Dict[str, Any]] = None) -> bool:
    """Return True if a FastMCP tool performs mutations or disk writes."""
    name_lower = (tool_name or "").lower().strip()
    short_name = name_lower.split("-", 1)[1] if "-" in name_lower else name_lower
    tail_name = name_lower.rsplit("-", 1)[-1] if "-" in name_lower else name_lower
    explicit_write = bool(
        name_lower in _EXPLICIT_WRITE_TOOLS
        or short_name in _EXPLICIT_WRITE_TOOLS
        or tail_name in _EXPLICIT_WRITE_TOOLS
    )
    if explicit_write:
        return True

    read_only_hint: Optional[bool] = None
    if isinstance(tool_obj, dict):
        annotations = tool_obj.get("annotations")
        if isinstance(annotations, dict) and annotations.get("readOnlyHint") is not None:
            read_only_hint = bool(annotations.get("readOnlyHint"))
        elif tool_obj.get("readOnlyHint") is not None:
            read_only_hint = bool(tool_obj.get("readOnlyHint"))
    elif tool_obj is not None:
        annotations = getattr(tool_obj, "annotations", None)
        if annotations is not None:
            if isinstance(annotations, dict) and annotations.get("readOnlyHint") is not None:
                read_only_hint = bool(annotations.get("readOnlyHint"))
            elif getattr(annotations, "readOnlyHint", None) is not None:
                read_only_hint = bool(getattr(annotations, "readOnlyHint"))
    elif tool_name:
        try:
            from ..ai.mcp import mcp_server
            tools_map = getattr(mcp_server._tool_manager, "_tools", None) or {}
            reg_tool = tools_map.get(tool_name)
            if reg_tool is not None:
                annotations = getattr(reg_tool, "annotations", None)
                if isinstance(annotations, dict) and annotations.get("readOnlyHint") is not None:
                    read_only_hint = bool(annotations.get("readOnlyHint"))
                elif getattr(annotations, "readOnlyHint", None) is not None:
                    read_only_hint = bool(getattr(annotations, "readOnlyHint"))
        except Exception:
            pass

    if read_only_hint is False:
        return True
    if read_only_hint is True:
        return False

    if not name_lower:
        return False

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
        token = auth.extract_bearer_token(req, allow_query=True)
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
            username = account.get("username") or ""
            primary_persona = (account.get("primary_persona") or "developer").strip().lower()
            capabilities = tuple(account.get("capabilities") or ())
            allowed_tools_str = account.get("allowed_tools") or "*"
            allowed_projects_str = (account.get("allowed_projects") or "*").strip() or "*"
            auth_method = account.get("auth_method") or "none"
            has_default_token = bool(account.get("has_default_token"))
            effective_memberships = build_effective_memberships_map(account)

            def _is_mcp_proj_permitted(candidate_proj: str) -> bool:
                if auth.is_project_allowed(candidate_proj, allowed_projects_str):
                    return True
                base_cand = candidate_proj.split(":", 1)[0].split("@", 1)[0].strip()
                return bool(base_cand and base_cand in effective_memberships)

            # Block portal:only (client) accounts from MCP transports unless admin.
            if role != "admin" and ("portal:only" in capabilities or primary_persona == "client"):
                await reject_403(
                    "Permission denied: Client portal-only accounts cannot access MCP endpoints.",
                    code=-32003,
                )
                return

            if allowed_projects_str == "__none__" and not effective_memberships:
                await reject_403(
                    "Permission denied: Account has no allowed projects ('__none__').",
                    code=-32003,
                )
                return

            if req_project_id and not _is_mcp_proj_permitted(req_project_id):
                await reject_403(
                    f"Permission denied: Account is not authorized for project '{req_project_id}'."
                )
                return

            filter_role = role
            filter_allowed_tools_str = allowed_tools_str
            if req_project_id and role != "admin":
                req_m_role = resolve_membership_role(account, req_project_id)
                if req_m_role in ("kb_reader", "doc_reader"):
                    filter_role = "reader"
                    eff_req_tools = resolve_effective_mcp_tools_for_project(account, req_project_id)
                    if eff_req_tools:
                        filter_allowed_tools_str = ",".join(sorted(eff_req_tools))
                    else:
                        filter_allowed_tools_str = "__none__"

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
                    short_tool_name = tool_name.split("-", 1)[1] if "-" in tool_name else tool_name

                    referenced_projects: List[str] = []
                    if isinstance(tool_args, dict):
                        for p_key in _MCP_PROJECT_ARG_KEYS:
                            raw_val = tool_args.get(p_key)
                            if raw_val is None:
                                continue
                            if not isinstance(raw_val, str):
                                await reject_403(
                                    f"Permission denied: Invalid non-string project argument '{p_key}'.",
                                    code=-32003,
                                    err_id=item_id,
                                )
                                return
                            cleaned_val = raw_val.strip()
                            if not cleaned_val:
                                continue
                            if "::" in cleaned_val:
                                cleaned_val = cleaned_val.split("::", 1)[0].strip()
                            if cleaned_val and cleaned_val not in referenced_projects:
                                referenced_projects.append(cleaned_val)

                    if req_project_id:
                        req_cleaned = req_project_id.strip()
                        if "::" in req_cleaned:
                            req_cleaned = req_cleaned.split("::", 1)[0].strip()
                        if req_cleaned and req_cleaned not in referenced_projects:
                            referenced_projects.append(req_cleaned)

                    for cand_proj in referenced_projects:
                        if not _is_mcp_proj_permitted(cand_proj):
                            await reject_403(
                                f"Permission denied: Account is not authorized for project '{cand_proj}'.",
                                code=-32003,
                                err_id=item_id,
                            )
                            return

                    if allowed_projects_str != "*" and not referenced_projects:
                        await reject_403(
                            "Permission denied: Explicit project_id is required for project-scoped accounts.",
                            code=-32003,
                            err_id=item_id,
                        )
                        return

                    if role != "admin":
                        if referenced_projects:
                            for cand_proj in referenced_projects:
                                m_role = resolve_membership_role(account, cand_proj)
                                if m_role is None:
                                    await reject_403(
                                        f"Permission denied: Account is not authorized for project '{cand_proj}'.",
                                        code=-32003,
                                        err_id=item_id,
                                    )
                                    return
                                if m_role in ("kb_reader", "doc_reader"):
                                    eff_mcp_tools = resolve_effective_mcp_tools_for_project(account, cand_proj)
                                    if (
                                        eff_mcp_tools is None
                                        or (
                                            tool_name not in eff_mcp_tools
                                            and short_tool_name not in eff_mcp_tools
                                        )
                                        or _is_write_tool(tool_name)
                                        or _is_admin_tool(tool_name)
                                    ):
                                        await reject_403(
                                            f"Permission denied ({m_role}_restricted): Membership '{m_role}' on project '{cand_proj}' cannot execute tool '{tool_name}'.",
                                            code=-32003,
                                            err_id=item_id,
                                        )
                                        return
                        elif effective_memberships:
                            for mem_pid, mem_role in effective_memberships.items():
                                if mem_role in ("kb_reader", "doc_reader"):
                                    eff_mcp_tools = resolve_effective_mcp_tools_for_project(account, mem_pid)
                                    if (
                                        eff_mcp_tools is None
                                        or (
                                            tool_name not in eff_mcp_tools
                                            and short_tool_name not in eff_mcp_tools
                                        )
                                        or _is_write_tool(tool_name)
                                        or _is_admin_tool(tool_name)
                                    ):
                                        await reject_403(
                                            f"Permission denied ({mem_role}_restricted): Account holds restricted membership '{mem_role}' on project '{mem_pid}'; explicit permitted project_id is required to execute tool '{tool_name}'.",
                                            code=-32003,
                                            err_id=item_id,
                                        )
                                        return

                    if allowed_list is not None:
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

            need_tool_filter = (filter_role != "admin") or (filter_allowed_tools_str != "*")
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
                                filter_role,
                                filter_allowed_tools_str,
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
                                    text, filter_role, filter_allowed_tools_str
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
            uname_tok = request_username_ctx.set(username)
            r_tok = request_role_ctx.set(role)
            pers_tok = request_persona_ctx.set(primary_persona)
            caps_tok = request_capabilities_ctx.set(capabilities)
            projs_tok = request_allowed_projects_ctx.set(allowed_projects_str)
            am_tok = request_auth_method_ctx.set(auth_method)
            dt_tok = request_has_default_token_ctx.set(has_default_token)
            extra_mcp_resets: List[Tuple[Any, Any]] = []
            try:
                from ..ai import mcp as mcp_mod

                role_ctx_token = mcp_mod.mcp_request_role.set(role)
                if req_project_id:
                    proj_ctx_token = mcp_mod.mcp_request_project_id.set(req_project_id)
                for attr_name, attr_val in (
                    ("mcp_request_username", username),
                    ("mcp_request_persona", primary_persona),
                    ("mcp_request_capabilities", capabilities),
                    ("mcp_request_allowed_projects", allowed_projects_str),
                    ("mcp_request_auth_method", auth_method),
                    ("mcp_request_has_default_token", has_default_token),
                ):
                    ctx_var = getattr(mcp_mod, attr_name, None)
                    if ctx_var is not None and hasattr(ctx_var, "set"):
                        extra_mcp_resets.append((ctx_var, ctx_var.set(attr_val)))
            except Exception:
                pass

            try:
                await target_app(mcp_scope, downstream_receive, wrapped_send)
            finally:
                for ctx_var, ctx_tok in reversed(extra_mcp_resets):
                    try:
                        ctx_var.reset(ctx_tok)
                    except Exception:
                        pass
                request_has_default_token_ctx.reset(dt_tok)
                request_auth_method_ctx.reset(am_tok)
                request_allowed_projects_ctx.reset(projs_tok)
                request_capabilities_ctx.reset(caps_tok)
                request_persona_ctx.reset(pers_tok)
                request_role_ctx.reset(r_tok)
                request_username_ctx.reset(uname_tok)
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


async def workflow_artifact_purge_loop(interval_seconds: int = 21600) -> None:
    """Periodic background task purging expired workflow artifacts."""
    interval = max(60, int(interval_seconds))
    while True:
        try:
            await asyncio.sleep(interval)
            deleted = await asyncio.to_thread(
                purge_expired_artifacts, env.wf_artifact_retention_days
            )
            if deleted:
                logger.info("Purged %d expired workflow artifact(s).", deleted)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Workflow artifact retention purge failed: %s", exc)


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
        enforce_startup_seal(logger)
        auth.init_auth_system()
        ensure_gateway_schema()
        upstream_registry.reload_from_db()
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

        ensure_mistake_signal_observer_registered()

        try:
            from ..graphify_engine.build_runner import get_build_runner

            recovered_jobs = get_build_runner().recover_stale_build_jobs()
            if recovered_jobs:
                logger.info(f"Recovered {recovered_jobs} stale graph build job(s) on startup.")
        except Exception as exc:
            logger.info(f"Skipped stale graph build job recovery on startup: {exc}")

        try:
            from ..graphify_engine.doc_build_runner import get_doc_build_runner

            recovered_doc_jobs = get_doc_build_runner().recover_stale_doc_build_jobs()
            if recovered_doc_jobs:
                logger.info(f"Recovered {recovered_doc_jobs} stale document build job(s) on startup.")
        except Exception as exc:
            logger.info(f"Skipped stale document build job recovery on startup: {exc}")

        try:
            from ..workflows.dag_engine import get_workflow_engine

            recovered_runs = get_workflow_engine().recover_stale_runs()
            if recovered_runs:
                logger.info(f"Recovered {recovered_runs} stale workflow run(s) on startup.")
        except Exception as exc:
            logger.info(f"Skipped stale workflow run recovery on startup: {exc}")

        logger.info(
            f"ProjectBrain Server running (database: {_redact_database_url(getattr(env, 'database_url', None))})"
        )

        purge_task = asyncio.create_task(retention_purge_loop())
        consolidate_task = asyncio.create_task(mistake_consolidation_loop())
        artifact_purge_task = asyncio.create_task(workflow_artifact_purge_loop())
        try:
            if session_mgr is not None and hasattr(session_mgr, "run"):
                async with session_mgr.run():
                    yield
            else:
                yield
        finally:
            purge_task.cancel()
            consolidate_task.cancel()
            artifact_purge_task.cancel()
            for task in (purge_task, consolidate_task, artifact_purge_task):
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    app = FastAPI(title="ProjectBrain API", version="1.2.2", lifespan=lifespan)

    @app.exception_handler(Exception)
    async def sanitized_exception_handler(request: Request, exc: Exception):
        correlation_id = uuid.uuid4().hex[:12]
        logger.exception(
            f"Unhandled exception [correlation_id={correlation_id}] on {request.method} {request.url.path}"
        )
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Internal server error.",
                "correlation_id": correlation_id,
            },
        )

    @app.middleware("http")
    async def add_sse_headers(request: Request, call_next):
        response = await call_next(request)
        content_type = (response.headers.get("content-type") or "").lower()
        if content_type.startswith("text/event-stream"):
            response.headers["X-Accel-Buffering"] = "no"
            response.headers["Cache-Control"] = "no-cache"
        elif "cache-control" not in response.headers:
            path = request.url.path
            if (
                path.startswith("/static/")
                and (
                    path.endswith(".js")
                    or path.endswith(".css")
                    or path.endswith(".html")
                )
            ) or content_type.startswith("text/html"):
                # Require ETag/Last-Modified revalidation so UI upgrades never serve stale ES modules.
                response.headers["Cache-Control"] = "no-cache"
        return response

    @app.middleware("http")
    async def rest_auth_middleware(request: Request, call_next):
        method = request.method.upper()
        if method == "OPTIONS":
            return await call_next(request)

        path = request.url.path
        normalized_path = path.rstrip("/") or "/"

        # Narrow Swagger exemption to exact standard doc endpoints (never `/docs/*`).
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
                "/auth/reset-password/confirm",
                "/docs",
                "/docs/oauth2-redirect",
                "/redoc",
                "/openapi.json",
            )
            or path.startswith("/app/")
            or path.startswith("/static/")
            or path.startswith("/dashboard")
            or path.startswith("/mcp")
            or normalized_path == "/client-kit"
            or (
                path.startswith("/client-kit/")
                and not (
                    normalized_path == "/client-kit/reports"
                    or path.startswith("/client-kit/reports/")
                )
            )
            or path.startswith("/oauth/")
            or normalized_path == "/device"
            or path.startswith("/device/")
            or (
                method == "GET"
                and (
                    normalized_path in ("/legal/info", "/legal/seal")
                    or (
                        normalized_path.startswith("/legal/document/")
                        and "/" not in normalized_path[len("/legal/document/") :]
                    )
                )
            )
        ):
            return await call_next(request)

        is_self_service_auth_route = (
            normalized_path in ("/auth/me", "/auth/me/active-persona", "/auth/change-password")
            or (method == "GET" and normalized_path == "/auth/personas")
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
            or normalized_path == "/admin/gateway"
            or path.startswith("/admin/gateway/")
        )
        is_docs_subpath = (
            (path.startswith("/docs/") and normalized_path != "/docs/oauth2-redirect")
            or path.startswith("/redoc/")
        )
        is_protected_route = (
            is_self_service_auth_route
            or is_admin_route
            or is_docs_subpath
            or any(
                normalized_path == prefix or path.startswith(prefix + "/")
                for prefix in _PROTECTED_REST_PREFIXES
            )
        )

        if not is_protected_route:
            return await call_next(request)

        # Outbound runner enrollment/callbacks authenticate via single-use
        # enrollment token or pb_cli_* Bearer + CIDR check inside workflows.py.
        if method == "POST" and any(p.match(normalized_path) for p in _WORKFLOW_RUNNER_POST_PATTERNS):
            return await call_next(request)

        # External tracker webhooks authenticate via per-project HMAC-SHA256 +
        # timestamp skew + nonce replay cache inside plugins_v3.py.
        if method == "POST" and _TRACKER_WEBHOOK_POST_RE.match(normalized_path):
            return await call_next(request)

        # Reject credential query parameters on protected REST endpoints (never leak tokens in URLs).
        if any(k in request.query_params for k in ("token", "access_token", "api_key")):
            return JSONResponse(
                status_code=400,
                content={
                    "detail": {
                        "error": "query_token_forbidden",
                        "message": "Use Authorization header instead of query token.",
                    }
                },
            )

        require_rest = auth._is_rest_auth_required()
        raw_token = auth.extract_bearer_token(request)
        account = auth.get_authenticated_account(request) if raw_token else None

        if not account:
            if require_rest:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Authentication required: Valid Bearer token required."},
                )
            return await call_next(request)

        role = account.get("role", "")
        capabilities = tuple(account.get("capabilities") or ())
        primary_persona = (account.get("primary_persona") or "developer").strip().lower()
        allowed_projects_str = (account.get("allowed_projects") or "*").strip() or "*"
        has_portal_only = (role != "admin") and (
            "portal:only" in capabilities or primary_persona == "client"
        )

        # Helper to parse small JSON body once (Starlette caches request._body).
        async def _read_json_payload() -> Optional[Dict[str, Any]]:
            if method not in ("POST", "PUT", "PATCH", "DELETE"):
                return None
            ctype = (request.headers.get("content-type") or "").lower()
            if "application/json" not in ctype:
                return None
            try:
                clen = int(request.headers.get("content-length") or 0)
                if clen > 1_048_576:
                    return None
            except ValueError:
                return None
            try:
                raw_bytes = await request.body()
                if not raw_bytes or len(raw_bytes) > 1_048_576:
                    return None
                parsed = json.loads(raw_bytes)
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None

        json_payload: Optional[Dict[str, Any]] = None

        async def _is_read_only_translate_or_template_post() -> bool:
            nonlocal json_payload
            if method != "POST":
                return False
            if _READ_ONLY_TEMPLATE_RENDER_RE.match(normalized_path):
                return True
            if normalized_path in ("/translate", "/translate/stream"):
                if json_payload is None:
                    json_payload = await _read_json_payload()
                return isinstance(json_payload, dict) and not bool(json_payload.get("save_job", False))
            if normalized_path == "/translate/dms-doc":
                if json_payload is None:
                    json_payload = await _read_json_payload()
                return (
                    isinstance(json_payload, dict)
                    and not bool(json_payload.get("save_as_doc", False))
                    and not bool(json_payload.get("save_job", False))
                )
            return False

        if has_portal_only:
            if method == "GET":
                if not _is_client_allowed_get(normalized_path):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Permission denied: Endpoint is not permitted for portal:only client accounts."},
                    )
            elif method == "POST":
                is_whitelisted_write = _is_client_allowed_write(normalized_path)
                is_allowed_scope_post = _is_client_allowed_scope_post(normalized_path)
                if (
                    not is_whitelisted_write
                    and not is_allowed_scope_post
                    and normalized_path not in _CLIENT_SELF_SERVICE_POST_PATHS
                ):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Permission denied: Mutating endpoint is not permitted for portal:only client accounts."},
                    )
                if is_whitelisted_write or (is_allowed_scope_post and normalized_path != "/dms/discover"):
                    c_limit = max(1, auth._parse_int(os.getenv("PB_CLIENT_WRITE_RATE_LIMIT"), 30))
                    c_window = max(1, auth._parse_int(os.getenv("PB_CLIENT_WRITE_WINDOW_SECONDS"), 60))
                    allowed_rate, retry_after = _client_write_rate_limiter.allow(
                        account.get("username") or "client",
                        normalized_path,
                        c_limit,
                        float(c_window),
                    )
                    if not allowed_rate:
                        return JSONResponse(
                            status_code=429,
                            content={"detail": f"Rate limit exceeded; retry after {retry_after}s"},
                            headers={"Retry-After": str(retry_after)},
                        )
                if is_whitelisted_write:
                    json_payload = await _read_json_payload()
                    if json_payload is not None:
                        if normalized_path.endswith("/comments") and isinstance(json_payload.get("body"), str):
                            if len(json_payload["body"]) > 4000:
                                return JSONResponse(
                                    status_code=400,
                                    content={"detail": "Comment body exceeds 4000 characters."},
                                )
                        elif normalized_path == "/learning/feedback" and isinstance(json_payload.get("user_correction_text"), str):
                            if len(json_payload["user_correction_text"]) > 4000:
                                return JSONResponse(
                                    status_code=400,
                                    content={"detail": "user_correction_text exceeds 4000 characters."},
                                )
                        elif normalized_path.endswith("/client-signoff") and isinstance(json_payload.get("client_signoff_notes"), str):
                            if len(json_payload["client_signoff_notes"]) > 2000:
                                return JSONResponse(
                                    status_code=400,
                                    content={"detail": "client_signoff_notes exceeds 2000 characters."},
                                )
            elif method in ("PATCH", "DELETE") and _is_client_allowed_scope_mutation(normalized_path):
                c_limit = max(1, auth._parse_int(os.getenv("PB_CLIENT_WRITE_RATE_LIMIT"), 30))
                c_window = max(1, auth._parse_int(os.getenv("PB_CLIENT_WRITE_WINDOW_SECONDS"), 60))
                allowed_rate, retry_after = _client_write_rate_limiter.allow(
                    account.get("username") or "client",
                    normalized_path,
                    c_limit,
                    float(c_window),
                )
                if not allowed_rate:
                    return JSONResponse(
                        status_code=429,
                        content={"detail": f"Rate limit exceeded; retry after {retry_after}s"},
                        headers={"Retry-After": str(retry_after)},
                    )
            else:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Permission denied: Method is not permitted for portal:only client accounts."},
                )
        else:
            if is_admin_route and role != "admin":
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Permission denied: Admin role required."},
                )

            if role == "reader" and method in ("POST", "PUT", "PATCH", "DELETE"):
                is_self_service_scope = (
                    (method == "POST" and _is_client_allowed_scope_post(normalized_path))
                    or (method in ("PATCH", "DELETE") and _is_client_allowed_scope_mutation(normalized_path))
                )
                is_ro_aux_post = await _is_read_only_translate_or_template_post()
                if (
                    not is_self_service_auth_route
                    and not is_self_service_scope
                    and not (method == "POST" and normalized_path in _READ_ONLY_POST_ROUTES)
                    and not is_ro_aux_post
                ):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Permission denied: Read-only accounts cannot perform mutating operations."},
                    )

        if allowed_projects_str != "*" and not is_self_service_auth_route:
            if allowed_projects_str == "__none__":
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Permission denied: Account has no allowed projects ('__none__')."},
                )

        if not is_self_service_auth_route:
            req_project_ids: List[str] = []

            def _add_req_project(raw_val: Any) -> None:
                if not isinstance(raw_val, str):
                    return
                cleaned = raw_val.strip()
                if not cleaned:
                    return
                if "::" in cleaned:
                    cleaned = cleaned.split("::", 1)[0].strip()
                if cleaned and cleaned not in req_project_ids:
                    req_project_ids.append(cleaned)

            _add_req_project(request.query_params.get("project_id"))
            _add_req_project(request.query_params.get("user_id"))
            _add_req_project(request.headers.get("X-PB-Project-Id"))
            _add_req_project(_extract_rest_path_project_id(normalized_path))

            if method in ("POST", "PUT", "PATCH", "DELETE"):
                if json_payload is None:
                    json_payload = await _read_json_payload()
                if isinstance(json_payload, dict):
                    _add_req_project(json_payload.get("project_id"))
                    _add_req_project(json_payload.get("user_id"))

            for cand_proj in req_project_ids:
                if allowed_projects_str != "*" and not auth.is_project_allowed(
                    cand_proj, allowed_projects_str
                ):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": f"Permission denied: Account is not authorized for project '{cand_proj}'."},
                    )

            if role != "admin" and req_project_ids and method in ("POST", "PUT", "PATCH", "DELETE"):
                is_self_service_scope = (
                    (method == "POST" and _is_client_allowed_scope_post(normalized_path))
                    or (method in ("PATCH", "DELETE") and _is_client_allowed_scope_mutation(normalized_path))
                )
                is_read_only_post = (
                    (
                        method == "POST"
                        and normalized_path in _READ_ONLY_POST_ROUTES
                        and normalized_path != "/master/hub/discover"
                    )
                    or await _is_read_only_translate_or_template_post()
                )
                if not is_self_service_scope and not is_read_only_post:
                    for cand_proj in req_project_ids:
                        m_role = resolve_membership_role(account, cand_proj)
                        if m_role is None:
                            return JSONResponse(
                                status_code=403,
                                content={"detail": f"Permission denied: Account is not authorized for project '{cand_proj}'."},
                            )
                        if m_role in ("kb_reader", "doc_reader"):
                            return JSONResponse(
                                status_code=403,
                                content={
                                    "detail": (
                                        f"Permission denied ({m_role}_restricted): Membership '{m_role}' "
                                        f"on project '{cand_proj}' cannot perform mutating operations."
                                    )
                                },
                            )

            is_project_scoped_path = (
                any(
                    normalized_path == p or path.startswith(p + "/")
                    for p in _PROJECT_SCOPED_PREFIXES
                )
                and not (
                    method == "GET"
                    and normalized_path in ("/master/topology", "/master/projects")
                )
            )
            if (
                allowed_projects_str != "*"
                and not req_project_ids
                and is_project_scoped_path
                and has_portal_only
                and method in ("POST", "PATCH", "DELETE")
            ):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Permission denied: Explicit project_id is required for project-scoped accounts."},
                )

        uname_tok = request_username_ctx.set(account.get("username"))
        r_tok = request_role_ctx.set(role)
        pers_tok = request_persona_ctx.set(primary_persona)
        caps_tok = request_capabilities_ctx.set(capabilities)
        projs_tok = request_allowed_projects_ctx.set(allowed_projects_str)
        am_tok = request_auth_method_ctx.set(account.get("auth_method"))
        dt_tok = request_has_default_token_ctx.set(bool(account.get("has_default_token")))
        try:
            return await call_next(request)
        finally:
            request_has_default_token_ctx.reset(dt_tok)
            request_auth_method_ctx.reset(am_tok)
            request_allowed_projects_ctx.reset(projs_tok)
            request_capabilities_ctx.reset(caps_tok)
            request_persona_ctx.reset(pers_tok)
            request_role_ctx.reset(r_tok)
            request_username_ctx.reset(uname_tok)

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Content-Security-Policy", _build_csp_header())
        return response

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

    # Pure-ASGI middleware added AFTER _McpAsgiMiddleware (outside all BaseHTTPMiddleware
    # layers) so /v1/* bypasses rest_auth_middleware and streams SSE without buffering.
    app.add_middleware(gateway_v1._GatewayAsgiMiddleware)

    # Pure-ASGI CORSMiddleware added LAST so it is OUTERMOST and handles preflight +
    # CORS headers (including Mcp-Session-Id and Retry-After) for all transports and routes.
    cors_origins = _resolve_cors_origins()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=("*" not in cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id", "Retry-After"],
    )

    app.include_router(health.router)
    app.include_router(legal.router)
    app.include_router(memory.router, prefix="/memory", tags=["memory"])
    app.include_router(mcp_registry.router, prefix="/memory/mcp", tags=["mcp"])
    app.include_router(codegraph.router, prefix="/codegraph", tags=["codegraph"])
    app.include_router(auth.router, prefix="/auth", tags=["auth"])
    app.include_router(project_sources.router)
    app.include_router(doc_build.router)
    app.include_router(doc_cross_project.router)
    app.include_router(sources.router)
    app.include_router(graphify.router)
    app.include_router(master_topology.router)
    app.include_router(kb.router)
    app.include_router(plugins_v3.router)
    app.include_router(pm.router, prefix="/pm", tags=["pm"])
    app.include_router(oauth_broker.router)
    app.include_router(pm_team.router)
    app.include_router(admin_gateway.router)
    app.include_router(admin_gateway.audit_router)
    app.include_router(client_kit.router)
    app.include_router(workflows.router)
    app.include_router(workflows.ws_router)
    mounted_v31 = _include_optional_v31_routers(app)
    if mounted_v31:
        logger.info(f"Mounted optional v3.1 routers: {mounted_v31}")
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
