"""End-to-end tests for ProjectBrain Local Stdio MCP Proxy (`src/projectbrain/mcp_proxy.py`).

Spawns the real standalone proxy over stdin/stdout (`mcp.client.stdio.stdio_client`)
against a real live Uvicorn ProjectBrain server, verifying:
1. URL & transport resolution (`auto`, `streamable-http`, `sse`, query/header extraction)
2. Full stdio -> Streamable HTTP tool & resource mapping (admin)
3. Full stdio -> SSE mapping with reader RBAC filtering & graceful 403 error handling
4. `--tool-prefix` and `--include-tools` local remapping
5. `GET /client-kit/mcp-proxy.py` standalone download & `--check` execution outside the repo
"""

from __future__ import annotations

import ast
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.mcp_proxy import ProxyConfig, resolve_upstream_candidates
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes

PROXY_SCRIPT = str(Path(__file__).resolve().parents[1] / "src" / "projectbrain" / "mcp_proxy.py")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def live_pb_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Boot a real Uvicorn ProjectBrain server with an isolated SQLite DB."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    temp_db = tmp_path / "stdio_proxy_test.db"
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

    port = _free_port()
    app = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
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

    # Seed restricted reader account
    r_acc = httpx.post(
        f"{base_url}/auth/accounts",
        json={
            "username": "proxy_reader",
            "token": "pb_tok_proxy_reader",
            "role": "reader",
            "allowed_tools": "projectbrain_query,projectbrain_stats,projectbrain_store",
            "allowed_projects": "desola-planning",
        },
        headers={"Authorization": "Bearer pb_tok_admin"},
        timeout=5.0,
    )
    assert r_acc.status_code == 200, r_acc.text
    r_prof = httpx.put(
        f"{base_url}/auth/personas/proxy_reader",
        json={"primary_persona": "developer", "allowed_personas": ["developer"]},
        headers={"Authorization": "Bearer pb_tok_admin"},
        timeout=5.0,
    )
    assert r_prof.status_code == 200, r_prof.text

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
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


# ============================================================================
# 1. Unit Tests: URL & Transport Candidate Resolution
# ============================================================================


def test_resolve_upstream_candidates_base_url_and_explicit_urls():
    # Base URL with auto -> streamable-http first, sse fallback
    cands, hdrs = resolve_upstream_candidates(
        ProxyConfig(
            url="http://pb.local:8080",
            token="pb_tok_abc",
            project_id="my-app",
            source_id="backend",
            transport="auto",
        )
    )
    assert [k for k, _ in cands] == ["streamable-http", "sse"]
    assert cands[0][1].startswith("http://pb.local:8080/mcp-http?")
    assert "project_id=my-app" in cands[0][1]
    assert "source_id=backend" in cands[0][1]
    assert cands[1][1].startswith("http://pb.local:8080/mcp/sse?")
    assert "token=pb_tok_abc" in cands[1][1]
    assert hdrs["Authorization"] == "Bearer pb_tok_abc"
    assert hdrs["X-PB-Project-Id"] == "my-app"
    assert hdrs["X-PB-Source-Id"] == "backend"

    # Explicit SSE URL with token in query -> sse first, token promoted to Bearer header
    cands_sse, hdrs_sse = resolve_upstream_candidates(
        ProxyConfig(url="http://pb.local:8080/mcp/sse?token=pb_tok_qs&project_id=proj1", transport="auto")
    )
    assert cands_sse[0][0] == "sse"
    assert hdrs_sse["Authorization"] == "Bearer pb_tok_qs"
    assert hdrs_sse["X-PB-Project-Id"] == "proj1"

    # Explicit --transport sse -> only sse
    cands_only_sse, _ = resolve_upstream_candidates(
        ProxyConfig(url="http://pb.local:8080", token="pb_tok_x", transport="sse")
    )
    assert len(cands_only_sse) == 1 and cands_only_sse[0][0] == "sse"

    # Alias --transport http -> streamable-http only
    cands_only_http, _ = resolve_upstream_candidates(
        ProxyConfig(url="http://pb.local:8080", token="pb_tok_x", transport="http")
    )
    assert len(cands_only_http) == 1 and cands_only_http[0][0] == "streamable-http"


# ============================================================================
# 2. Live Stdio Subprocess -> Streamable HTTP (auto) + Resources
# ============================================================================


@pytest.mark.asyncio
async def test_stdio_proxy_e2e_streamable_http_admin_tools_and_resources(live_pb_server: str):
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            PROXY_SCRIPT,
            "--url",
            live_pb_server,
            "--transport",
            "auto",
            "--project-id",
            "desola-planning",
        ],
        env={
            **os.environ,
            "PB_API_KEY": "pb_tok_admin",
        },
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init_res = await session.initialize()
            assert init_res.serverInfo.name == "projectbrain-stdio-proxy"

            # All remote tools dynamically mapped onto local stdio
            tools_res = await session.list_tools()
            tool_names = [t.name for t in tools_res.tools]
            assert len(tool_names) >= 30
            assert "projectbrain_query" in tool_names
            assert "projectbrain_stats" in tool_names
            assert "projectbrain_toggle_plugin" in tool_names

            # Real tool call forwarded through stdio -> Streamable HTTP -> ProjectBrain
            call_res = await session.call_tool("projectbrain_stats", arguments={})
            assert not call_res.isError
            assert len(call_res.content) >= 1

            # Resources mapped as well
            res_list = await session.list_resources()
            uris = [str(r.uri) for r in res_list.resources]
            assert "projectbrain://guides/agent-multi-source-setup" in uris
            read_res = await session.read_resource("projectbrain://guides/agent-multi-source-setup")
            assert len(read_res.contents) >= 1


# ============================================================================
# 3. Live Stdio Subprocess -> SSE + Reader RBAC + Graceful 403 Handling
# ============================================================================


@pytest.mark.asyncio
async def test_stdio_proxy_e2e_sse_reader_rbac_and_prefix_filter(live_pb_server: str):
    # 3a. Reader over SSE: sees ONLY allowed read-only tools & 403 write doesn't break session
    params_reader = StdioServerParameters(
        command=sys.executable,
        args=[
            PROXY_SCRIPT,
            "--url",
            live_pb_server,
            "--transport",
            "sse",
            "--token",
            "pb_tok_proxy_reader",
            "--project-id",
            "desola-planning",
        ],
    )

    async with stdio_client(params_reader) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            tools_res = await session.list_tools()
            names = {t.name for t in tools_res.tools}
            assert names == {"projectbrain_query", "projectbrain_stats"}

            # Allowed read-only tool succeeds
            ok_res = await session.call_tool("projectbrain_stats", arguments={})
            assert not ok_res.isError

            # Blocked write tool returns clean MCP error result (does NOT kill stdio proxy!)
            err_res = await session.call_tool("projectbrain_store", arguments={"content": "denied"})
            assert err_res.isError
            err_text = " ".join(getattr(c, "text", "") for c in err_res.content)
            assert "Read-only" in err_text or "Permission denied" in err_text

            # Session remains healthy after 403 rejection
            ok_after = await session.call_tool("projectbrain_stats", arguments={})
            assert not ok_after.isError

    # 3b. Local --tool-prefix and --include-tools remapping
    params_prefix = StdioServerParameters(
        command=sys.executable,
        args=[
            PROXY_SCRIPT,
            "--url",
            live_pb_server,
            "--transport",
            "streamable-http",
            "--token",
            "pb_tok_admin",
            "--tool-prefix",
            "pb_",
            "--include-tools",
            "projectbrain_stats",
        ],
    )

    async with stdio_client(params_prefix) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools_res = await session.list_tools()
            assert [t.name for t in tools_res.tools] == ["pb_projectbrain_stats"]

            mapped_call = await session.call_tool("pb_projectbrain_stats", arguments={})
            assert not mapped_call.isError


# ============================================================================
# 4. Standalone Download Endpoint & --check Mode Outside Repository
# ============================================================================


def test_client_kit_download_and_standalone_check_outside_repo(live_pb_server: str, tmp_path: Path):
    r = httpx.get(f"{live_pb_server}/client-kit/mcp-proxy.py", timeout=5.0)
    assert r.status_code == 200
    script_src = r.text
    # Must be valid Python 3.10 and have zero internal projectbrain package imports
    tree = ast.parse(script_src, filename="mcp_proxy.py", feature_version=(3, 10))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("projectbrain")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("projectbrain")

    # Copy downloaded script into isolated tmp_path and execute --check with empty PYTHONPATH
    standalone_path = tmp_path / "standalone_mcp_proxy.py"
    standalone_path.write_text(script_src, encoding="utf-8")

    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc_http = subprocess.run(
        [
            sys.executable,
            str(standalone_path),
            "--url",
            live_pb_server,
            "--token",
            "pb_tok_proxy_reader",
            "--project-id",
            "desola-planning",
            "--transport",
            "auto",
            "--check",
        ],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc_http.returncode == 0, proc_http.stderr
    report_http = json.loads(proc_http.stdout)
    assert report_http["status"] == "ok"
    assert report_http["transport"] == "streamable-http"
    assert set(report_http["tools"]) == {"projectbrain_query", "projectbrain_stats"}

    proc_sse = subprocess.run(
        [
            sys.executable,
            str(standalone_path),
            "--url",
            live_pb_server,
            "--token",
            "pb_tok_admin",
            "--transport",
            "sse",
            "--check",
        ],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc_sse.returncode == 0, proc_sse.stderr
    report_sse = json.loads(proc_sse.stdout)
    assert report_sse["status"] == "ok"
    assert report_sse["transport"] == "sse"
    assert report_sse["tools_count"] >= 30
