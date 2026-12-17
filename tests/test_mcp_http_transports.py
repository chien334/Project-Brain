"""End-to-end regression tests for ProjectBrain HTTP MCP transports (/mcp SSE & /mcp-http Streamable HTTP).

Covers all 6 production deployment failures:
1. BaseHTTPMiddleware + StreamingResponse 500 crash on initialize / SSE streaming
2. Sub-app ASGI2Middleware incompatibility (pure-ASGI middleware + FastAPI lifespan instead)
3. Pure-ASGI MCP middleware routing /mcp and /mcp-http with CORS + headers + ContextVars
4. /mcp-http and /mcp-http/ path mapping to FastMCP's streamable_http_path (/mcp) (no 404)
5. StreamableHTTPSessionManager lifespan initialization (no TaskGroup 500) + multi-lifespan safety
6. CRLF-preserving, chunk-safe tools/list filtering & full RBAC enforcement on both SSE and Streamable HTTP
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.server.api import SSEFilter, create_app
from projectbrain.server.routes import auth as auth_routes


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _parse_sse_data_events(raw_text: str) -> List[Dict[str, Any]]:
    """Extract parsed JSON objects from SSE `data:` lines (handling both CRLF and LF)."""
    events: List[Dict[str, Any]] = []
    for line in raw_text.splitlines():
        if line.startswith("data:"):
            payload_str = line[5:].strip()
            if payload_str.startswith("{") and payload_str.endswith("}"):
                events.append(json.loads(payload_str))
    return events


@pytest.fixture
def isolated_mcp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite auth DB for live MCP transport tests."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    temp_db = tmp_path / "mcp_http_transports.db"
    monkeypatch.setenv("PB_DB_PATH", str(temp_db))
    monkeypatch.setenv("OM_DB_PATH", str(temp_db))
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setattr(env, "database_url", f"sqlite:///{temp_db}")
    monkeypatch.setattr(env, "db_path", str(temp_db))

    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    auth_routes.init_auth_system()

    try:
        yield temp_db
    finally:
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


@pytest.fixture
def live_server_url(isolated_mcp_db):
    """Boot a real Uvicorn server (with ASGI lifespan) on an ephemeral localhost port."""
    port = _free_port()
    app = create_app()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="on",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 15.0
    started = False
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=0.5)
            if r.status_code == 200:
                started = True
                break
        except Exception:
            time.sleep(0.05)

    assert started, "Live Uvicorn server failed to start within 15s"

    # Seed restricted reader account similar to production deployment (e.g. desola-planning)
    res_acc = httpx.post(
        f"{base_url}/auth/accounts",
        json={
            "username": "desola_reader",
            "token": "pb_tok_desola_reader",
            "role": "reader",
            "allowed_tools": "projectbrain_query,projectbrain_stats,projectbrain_store,projectbrain_toggle_plugin",
            "allowed_projects": "desola-planning",
        },
        headers={"Authorization": "Bearer pb_tok_admin"},
        timeout=5.0,
    )
    assert res_acc.status_code == 200, res_acc.text
    res_prof = httpx.put(
        f"{base_url}/auth/personas/desola_reader",
        json={"primary_persona": "developer", "allowed_personas": ["developer"]},
        headers={"Authorization": "Bearer pb_tok_admin"},
        timeout=5.0,
    )
    assert res_prof.status_code == 200, res_prof.text

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


# ============================================================================
# 1. Unit Tests: CRLF-Preserving & Multi-Chunk SSEFilter
# ============================================================================


def test_sse_filter_preserves_crlf_and_filters_tools():
    sse_filter = SSEFilter(
        "reader",
        "projectbrain_query,projectbrain_stats,projectbrain_store",
        inject_token="pb_tok_test_123",
        inject_project_id="acme/app",
    )

    # 1. Endpoint event with CRLF line endings -> token & project_id injected, CRLF preserved
    endpoint_chunk = b"event: endpoint\r\ndata: /mcp/messages/?session_id=abc123def456\r\n\r\n"
    out_ep = sse_filter.process_chunk(endpoint_chunk)
    assert out_ep == (
        b"event: endpoint\r\n"
        b"data: /mcp/messages/?session_id=abc123def456&token=pb_tok_test_123&project_id=acme/app\r\n"
        b"\r\n"
    )

    # 2. tools/list event with CRLF line endings -> filters write tool + unlisted tool, preserves CRLF
    tools_payload = {
        "jsonrpc": "2.0",
        "id": 2,
        "result": {
            "tools": [
                {"name": "projectbrain_query", "description": "Read"},
                {"name": "projectbrain_stats", "description": "Stats"},
                {"name": "projectbrain_store", "description": "Write"},
                {"name": "projectbrain_list_sources", "description": "Unlisted read"},
                {"name": "projectbrain_toggle_plugin", "description": "Admin"},
            ]
        },
    }
    raw_tools = (
        "event: message\r\n"
        f"data: {json.dumps(tools_payload)}\r\n"
        "\r\n"
    ).encode("utf-8")
    out_tools = sse_filter.process_chunk(raw_tools)
    assert b"\r\n" in out_tools
    # Every line ending must remain CRLF (no bare LF mixed in)
    assert out_tools.replace(b"\r\n", b"").find(b"\n") == -1

    parsed = _parse_sse_data_events(out_tools.decode("utf-8"))
    assert len(parsed) == 1
    names = [t["name"] for t in parsed[0]["result"]["tools"]]
    assert names == ["projectbrain_query", "projectbrain_stats"]


def test_sse_filter_feed_handles_split_chunks_across_json_line():
    sse_filter = SSEFilter("reader", "projectbrain_query")
    tools_payload = {
        "jsonrpc": "2.0",
        "id": 9,
        "result": {
            "tools": [
                {"name": "projectbrain_query", "description": "Read"},
                {"name": "projectbrain_store", "description": "Write"},
                {"name": "projectbrain_delete", "description": "Delete"},
            ]
        },
    }
    full_frame = (
        "event: message\r\n"
        f"data: {json.dumps(tools_payload)}\r\n"
        "\r\n"
    ).encode("utf-8")

    # Split directly through the middle of the JSON `data:` line across 3 chunks
    c1 = full_frame[:35]
    c2 = full_frame[35:90]
    c3 = full_frame[90:]

    out = bytearray()
    out.extend(sse_filter.feed(c1, more_body=True))
    out.extend(sse_filter.feed(c2, more_body=True))
    out.extend(sse_filter.feed(c3, more_body=True))
    out.extend(sse_filter.feed(b"", more_body=False))

    parsed = _parse_sse_data_events(out.decode("utf-8"))
    assert len(parsed) == 1
    assert [t["name"] for t in parsed[0]["result"]["tools"]] == ["projectbrain_query"]


# ============================================================================
# 2. Live Uvicorn End-to-End: SSE Transport (/mcp/sse + /mcp/messages/)
# ============================================================================


@pytest.mark.asyncio
async def test_live_sse_transport_admin_and_reader_filtering(live_server_url: str):
    async def run_sse_session(
        token: str,
        *,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        qs = f"token={token}"
        if project_id:
            qs += f"&project_id={project_id}"

        async with httpx.AsyncClient(base_url=live_server_url, timeout=15.0) as client:
            async with client.stream("GET", f"/mcp/sse?{qs}") as sse_resp:
                assert sse_resp.status_code == 200
                assert "text/event-stream" in sse_resp.headers.get("content-type", "")
                assert sse_resp.headers.get("x-accel-buffering") == "no"
                assert "no-cache" in sse_resp.headers.get("cache-control", "")

                lines_iter = sse_resp.aiter_lines()

                async def next_event_data() -> str:
                    event_name = ""
                    while True:
                        line = await asyncio.wait_for(lines_iter.__anext__(), timeout=10.0)
                        if line.startswith("event:"):
                            event_name = line[6:].strip()
                        elif line.startswith("data:"):
                            return f"{event_name}|{line[5:].strip()}"

                # 1. Receive `event: endpoint` with injected token
                ep_evt = await next_event_data()
                evt_type, endpoint_uri = ep_evt.split("|", 1)
                assert evt_type == "endpoint"
                assert "/mcp/messages/?session_id=" in endpoint_uri
                assert f"token={token}" in endpoint_uri

                # 2. POST initialize (using ONLY the injected token in endpoint_uri!)
                init_res = await client.post(
                    endpoint_uri,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {},
                            "clientInfo": {"name": "pytest-sse", "version": "1.0"},
                        },
                    },
                )
                assert init_res.status_code == 202, init_res.text

                init_msg_raw = await next_event_data()
                init_msg = json.loads(init_msg_raw.split("|", 1)[1])
                assert init_msg["id"] == 1
                assert "result" in init_msg

                # 3. POST notifications/initialized
                notif_res = await client.post(
                    endpoint_uri,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
                assert notif_res.status_code == 202, notif_res.text

                # 4. POST tools/list
                list_res = await client.post(
                    endpoint_uri,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
                assert list_res.status_code == 202, list_res.text

                tools_msg_raw = await next_event_data()
                tools_msg = json.loads(tools_msg_raw.split("|", 1)[1])
                assert tools_msg["id"] == 2
                tools = tools_msg["result"]["tools"]

                # 5. POST allowed read-only tools/call (verifies tool execution & ContextVar)
                call_res = await client.post(
                    endpoint_uri,
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "projectbrain_stats", "arguments": {}},
                    },
                )
                assert call_res.status_code == 202, call_res.text
                call_msg_raw = await next_event_data()
                call_msg = json.loads(call_msg_raw.split("|", 1)[1])
                assert call_msg["id"] == 3
                assert "result" in call_msg

                return {
                    "endpoint_uri": endpoint_uri,
                    "tools": tools,
                    "tool_names": [t["name"] for t in tools],
                    "stats_result": call_msg["result"],
                }

    # Admin sees full tool catalog (no 500 crash!)
    admin_session = await run_sse_session("pb_tok_admin")
    assert len(admin_session["tool_names"]) >= 30
    assert "projectbrain_query" in admin_session["tool_names"]
    assert "projectbrain_store" in admin_session["tool_names"]
    assert "projectbrain_toggle_plugin" in admin_session["tool_names"]

    # Reader sees ONLY allowed read-only tools (Bug 6 fixed: CRLF SSE filtered!)
    reader_session = await run_sse_session("pb_tok_desola_reader", project_id="desola-planning")
    assert "project_id=desola-planning" in reader_session["endpoint_uri"]
    assert set(reader_session["tool_names"]) == {"projectbrain_query", "projectbrain_stats"}

    # Reader attempting write tool or unauthorized project/tool is blocked with 403
    async with httpx.AsyncClient(base_url=live_server_url, timeout=10.0) as client:
        r_write = await client.post(
            reader_session["endpoint_uri"],
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "projectbrain_store", "arguments": {"content": "hack"}},
            },
        )
        assert r_write.status_code == 403
        assert "Read-only accounts cannot execute modifying tool" in r_write.json()["error"]["message"]

        r_unlisted = await client.post(
            reader_session["endpoint_uri"],
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "projectbrain_list_sources", "arguments": {}},
            },
        )
        assert r_unlisted.status_code == 403
        assert "not authorized to call tool" in r_unlisted.json()["error"]["message"]

        r_wrong_proj = await client.post(
            reader_session["endpoint_uri"],
            json={
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "projectbrain_query", "arguments": {"project_id": "other-project", "query": "hi"}},
            },
        )
        assert r_wrong_proj.status_code == 403
        assert "not authorized for project" in r_wrong_proj.json()["error"]["message"]

        # Accidental POST to /mcp/sse without session_id returns 400 (never 500!)
        r_bad_post = await client.post(
            "/mcp/sse",
            json={"jsonrpc": "2.0", "id": 6, "method": "initialize", "params": {}},
            headers={"Authorization": "Bearer pb_tok_admin"},
        )
        assert r_bad_post.status_code == 400


# ============================================================================
# 3. Live Uvicorn End-to-End: Streamable HTTP Transport (/mcp-http)
# ============================================================================


@pytest.mark.asyncio
async def test_live_streamable_http_transport_admin_and_reader(live_server_url: str):
    async with httpx.AsyncClient(base_url=live_server_url, timeout=15.0) as client:
        # 0. CORS preflight on /mcp-http succeeds (CORSMiddleware outermost)
        r_opt = await client.options(
            "/mcp-http",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type, Mcp-Session-Id",
            },
        )
        assert r_opt.status_code == 200
        assert r_opt.headers.get("access-control-allow-origin") == "*"

        # 1. Missing token -> 403 JSON-RPC error
        r_noauth = await client.post(
            "/mcp-http",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert r_noauth.status_code == 403
        assert r_noauth.json()["error"]["code"] == -32001

        # 2. Admin initialize on /mcp-http (Fixes Bug 4 404 & Bug 5 TaskGroup 500!)
        admin_headers = {
            "Authorization": "Bearer pb_tok_admin",
            "Accept": "application/json, text/event-stream",
            "Origin": "http://localhost:3000",
        }
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-http", "version": "1.0"},
            },
        }
        r_init = await client.post("/mcp-http", json=init_payload, headers=admin_headers)
        assert r_init.status_code == 200, r_init.text
        assert "Mcp-Session-Id" in r_init.headers.get("access-control-expose-headers", "")
        session_id = r_init.headers.get("mcp-session-id")
        assert session_id, f"Missing Mcp-Session-Id header: {dict(r_init.headers)}"
        assert r_init.headers.get("x-accel-buffering") == "no"

        init_events = _parse_sse_data_events(r_init.text)
        assert any(e.get("id") == 1 and "result" in e for e in init_events)

        # 3. Trailing slash /mcp-http/ also maps cleanly to /mcp
        sess_headers = {**admin_headers, "Mcp-Session-Id": session_id}
        r_notif = await client.post(
            "/mcp-http/",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=sess_headers,
        )
        assert r_notif.status_code == 202, r_notif.text

        # 4. Admin tools/list returns full tool catalog
        r_list = await client.post(
            "/mcp-http",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=sess_headers,
        )
        assert r_list.status_code == 200, r_list.text
        admin_tools_events = _parse_sse_data_events(r_list.text)
        admin_tools = admin_tools_events[0]["result"]["tools"]
        assert len(admin_tools) >= 30

        # 5. Reader Streamable HTTP session: tools/list is filtered & write tools blocked!
        reader_headers = {
            "Authorization": "Bearer pb_tok_desola_reader",
            "Accept": "application/json, text/event-stream",
        }
        r_r_init = await client.post("/mcp-http", json=init_payload, headers=reader_headers)
        assert r_r_init.status_code == 200, r_r_init.text
        reader_sid = r_r_init.headers.get("mcp-session-id")
        assert reader_sid
        reader_sess_headers = {**reader_headers, "Mcp-Session-Id": reader_sid}

        r_r_notif = await client.post(
            "/mcp-http",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=reader_sess_headers,
        )
        assert r_r_notif.status_code == 202

        r_r_list = await client.post(
            "/mcp-http",
            json={"jsonrpc": "2.0", "id": 10, "method": "tools/list", "params": {}},
            headers=reader_sess_headers,
        )
        assert r_r_list.status_code == 200, r_r_list.text
        reader_tools_events = _parse_sse_data_events(r_r_list.text)
        reader_tool_names = [t["name"] for t in reader_tools_events[0]["result"]["tools"]]
        assert set(reader_tool_names) == {"projectbrain_query", "projectbrain_stats"}

        # Write tool blocked with 403 on /mcp-http too!
        r_r_write = await client.post(
            "/mcp-http",
            json={
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "projectbrain_store",
                    "arguments": {"content": "blocked", "project_id": "desola-planning"},
                },
            },
            headers=reader_sess_headers,
        )
        assert r_r_write.status_code == 403
        assert "Read-only accounts cannot execute modifying tool" in r_r_write.json()["error"]["message"]

        # Allowed read tool succeeds on /mcp-http
        r_r_call = await client.post(
            "/mcp-http",
            json={
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "projectbrain_stats", "arguments": {"project_id": "desola-planning"}},
            },
            headers=reader_sess_headers,
        )
        assert r_r_call.status_code == 200, r_r_call.text
        call_events = _parse_sse_data_events(r_r_call.text)
        assert any(e.get("id") == 12 and "result" in e for e in call_events)

        # Session teardown via DELETE /mcp-http succeeds
        r_del = await client.delete("/mcp-http", headers=reader_sess_headers)
        assert r_del.status_code == 200, r_del.text

        # Health & REST endpoints unaffected
        r_health = await client.get("/health")
        assert r_health.status_code == 200


# ============================================================================
# 4. Lifespan Restart Safety (Multiple TestClient contexts on same/new apps)
# ============================================================================


def test_lifespan_can_restart_cleanly_across_multiple_testclient_contexts(isolated_mcp_db):
    app = create_app()
    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest-restart", "version": "1.0"},
        },
    }
    headers = {
        "Authorization": "Bearer pb_tok_admin",
        "Accept": "application/json, text/event-stream",
    }

    # Enter lifespan twice on the exact same app instance — must not raise RuntimeError
    with TestClient(app) as c1:
        assert c1.get("/health").status_code == 200
        r1 = c1.post("/mcp-http", json=init_payload, headers=headers)
        assert r1.status_code == 200, r1.text

    with TestClient(app) as c2:
        assert c2.get("/health").status_code == 200
        r2 = c2.post("/mcp-http", json=init_payload, headers=headers)
        assert r2.status_code == 200, r2.text
