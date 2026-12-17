import pytest
import os
import json
from unittest.mock import patch, MagicMock
from pathlib import Path
from projectbrain.ai.mcp import projectbrain_query, projectbrain_store
from projectbrain.server.routes.mcp_registry import (
    get_mcp_status, register_mcp, unregister_mcp, get_external_mcp_servers, RegisterMCPRequest
)

# Test environment fallback logic
@pytest.mark.asyncio
@patch("projectbrain.ai.mcp.mem.search")
async def test_mcp_env_fallbacks_query(mock_search):
    mock_search.return_value = []
    
    import shutil
    import subprocess
    git_bin = shutil.which("git")
    expected_branch = ""
    if git_bin and os.path.exists(".git"):
        res = subprocess.run([git_bin, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True)
        if res.returncode == 0:
            expected_branch = res.stdout.strip()
    suffix = f":{expected_branch}" if expected_branch and expected_branch != "HEAD" else ""
    
    # Test 1: Using PB_DEFAULT_USER_ID
    with patch.dict(os.environ, {"PB_DEFAULT_USER_ID": "pb-user", "OM_DEFAULT_USER_ID": "om-user"}, clear=True):
        await projectbrain_query("test query")
        mock_search.assert_called_with("test query", user_id=f"pb-user{suffix}", limit=10)
        
    # Test 2: Using OM_DEFAULT_USER_ID as fallback
    with patch.dict(os.environ, {"OM_DEFAULT_USER_ID": "om-user"}, clear=True):
        await projectbrain_query("test query")
        mock_search.assert_called_with("test query", user_id=f"om-user{suffix}", limit=10)

@pytest.mark.asyncio
@patch("projectbrain.ai.mcp.mem.add")
async def test_mcp_env_fallbacks_store(mock_add):
    mock_add.return_value = {"id": "123", "primary_sector": "test"}
    
    import shutil
    import subprocess
    git_bin = shutil.which("git")
    expected_branch = ""
    if git_bin and os.path.exists(".git"):
        res = subprocess.run([git_bin, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True)
        if res.returncode == 0:
            expected_branch = res.stdout.strip()
    suffix = f":{expected_branch}" if expected_branch and expected_branch != "HEAD" else ""
    
    # Test 1: Using PB_DEFAULT_TAGS and PB_DEFAULT_USER_ID
    with patch.dict(os.environ, {"PB_DEFAULT_USER_ID": "pb-user", "PB_DEFAULT_TAGS": "pb-tag,other-tag"}, clear=True):
        await projectbrain_store("content to store")
        
        # Extract metadata and tags from mock call
        args, kwargs = mock_add.call_args
        assert kwargs["user_id"] == f"pb-user{suffix}"
        assert "pb-tag" in kwargs["tags"]
        assert "other-tag" in kwargs["tags"]

# Test registry compat routes
def test_registry_compat_status_openmemory_only(tmp_path):
    mock_config = tmp_path / "claude_config.json"
    
    # Setup openmemory only
    config_data = {
        "mcpServers": {
            "openmemory": {
                "command": "python3",
                "args": ["-m", "openmemory.main", "mcp"],
                "env": {"OM_DEFAULT_USER_ID": "user1"}
            }
        }
    }
    mock_config.write_text(json.dumps(config_data), encoding="utf-8")
    
    with patch("projectbrain.server.routes.mcp_registry.get_claude_config_path", return_value=mock_config):
        status = get_mcp_status()
        assert status["registered"] is True
        assert status["server_config"]["command"] == "python3"
        assert "openmemory" in status["server_config"]["args"][1]

def test_registry_compat_register_migrates_openmemory(tmp_path):
    mock_config = tmp_path / "claude_config.json"
    
    # Setup openmemory only
    config_data = {
        "mcpServers": {
            "openmemory": {
                "command": "python3",
                "args": ["-m", "openmemory.main", "mcp"]
            },
            "other-server": {
                "command": "node"
            }
        }
    }
    mock_config.write_text(json.dumps(config_data), encoding="utf-8")
    
    with patch("projectbrain.server.routes.mcp_registry.get_claude_config_path", return_value=mock_config):
        req = RegisterMCPRequest(transport_type="stdio", user_id="new-user", tags="new-tag")
        res = register_mcp(req)
        
        assert res["success"] is True
        
        # Read back config file
        saved_config = json.loads(mock_config.read_text(encoding="utf-8"))
        mcp_servers = saved_config.get("mcpServers", {})
        
        assert "openmemory" not in mcp_servers
        assert "projectbrain" in mcp_servers
        assert "other-server" in mcp_servers
        assert mcp_servers["projectbrain"]["env"]["PB_DEFAULT_USER_ID"] == "new-user"

def test_registry_compat_unregister_deletes_both(tmp_path):
    mock_config = tmp_path / "claude_config.json"
    
    # Setup both projectbrain and openmemory
    config_data = {
        "mcpServers": {
            "openmemory": {"command": "python3"},
            "projectbrain": {"command": "python3"}
        }
    }
    mock_config.write_text(json.dumps(config_data), encoding="utf-8")
    
    with patch("projectbrain.server.routes.mcp_registry.get_claude_config_path", return_value=mock_config):
        res = unregister_mcp()
        assert res["success"] is True
        
        saved_config = json.loads(mock_config.read_text(encoding="utf-8"))
        mcp_servers = saved_config.get("mcpServers", {})
        assert "openmemory" not in mcp_servers
        assert "projectbrain" not in mcp_servers

def test_registry_compat_external_filters_openmemory(tmp_path):
    mock_config = tmp_path / "claude_config.json"
    
    # Setup config with openmemory, projectbrain, and other servers
    config_data = {
        "mcpServers": {
            "openmemory": {"command": "python3"},
            "projectbrain": {"command": "python3"},
            "my-external-server": {"command": "node"}
        }
    }
    mock_config.write_text(json.dumps(config_data), encoding="utf-8")
    
    with patch("projectbrain.server.routes.mcp_registry.get_claude_config_path", return_value=mock_config):
        res = get_external_mcp_servers()
        servers = res["servers"]
        
        assert "openmemory" not in servers
        assert "projectbrain" not in servers
        assert "my-external-server" in servers

def test_sse_headers_and_cors():
    from fastapi import Response
    from fastapi.testclient import TestClient
    from projectbrain.server.api import create_app
    
    app = create_app()

    @app.get("/_test/sse-headers")
    async def _test_sse_headers():
        return Response(content=b"data: ping\n\n", headers={"content-type": "text/event-stream"})

    client = TestClient(app, base_url="http://localhost")
    
    # 1. Verify CORS exposes Mcp-Session-Id header on actual request
    response = client.get("/memory/stats", headers={
        "Origin": "http://localhost:3000"
    })
    assert "access-control-expose-headers" in response.headers
    assert "mcp-session-id" in response.headers["access-control-expose-headers"].lower()

    # 2. Verify SSE middleware injects X-Accel-Buffering and Cache-Control headers on text/event-stream
    response_sse = client.get("/_test/sse-headers")
    assert response_sse.status_code == 200
    assert response_sse.headers.get("x-accel-buffering") == "no"
    assert response_sse.headers.get("cache-control") == "no-cache"

@pytest.mark.asyncio
async def test_remote_codegraph_sync_validation():
    from projectbrain.ai.mcp import projectbrain_sync_codegraph
    # 1. Sync with a nonexistent path should return a clear error
    res = await projectbrain_sync_codegraph(project_id="test-proj", project_path="/nonexistent/directory/path/123")
    assert "Error" in res
    assert "does not exist" in res

    # 2. Sync with no path when CWD is the server directory should block and prompt to run locally
    res_cwd = await projectbrain_sync_codegraph(project_id="test-proj")
    assert "Error" in res_cwd
    assert "remote server" in res_cwd
    assert "codegraph-sync" in res_cwd

def test_codegraph_upload_db(tmp_path):
    import sqlite3
    from fastapi.testclient import TestClient
    from projectbrain.server.api import create_app

    # 1. Create a dummy sqlite database representing local .codegraph/codegraph.db
    db_file = tmp_path / "codegraph_temp.db"
    conn = sqlite3.connect(str(db_file))
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE nodes (
            id TEXT PRIMARY KEY,
            kind TEXT,
            name TEXT,
            qualified_name TEXT,
            file_path TEXT,
            language TEXT,
            start_line INTEGER,
            end_line INTEGER,
            docstring TEXT,
            signature TEXT,
            updated_at INTEGER
        );
    """)
    cursor.execute("""
        CREATE TABLE edges (
            id TEXT PRIMARY KEY,
            source TEXT,
            target TEXT,
            kind TEXT,
            metadata TEXT,
            line INTEGER,
            col INTEGER
        );
    """)
    cursor.execute("""
        INSERT INTO nodes VALUES (
            'n1', 'function', 'test_func', 'test_func', 'main.py', 'python', 1, 10, 'doc', 'def test_func()', 12345
        );
    """)
    cursor.execute("""
        INSERT INTO edges VALUES (
            'e1', 'n1', 'n2', 'calls', '{}', 5, 2
        );
    """)
    conn.commit()
    conn.close()

    # 2. Upload the dummy database file via TestClient
    app = create_app()
    client = TestClient(app)
    with open(db_file, "rb") as f:
        response = client.post(
            "/codegraph/upload-db",
            files={"file": ("codegraph.db", f, "application/octet-stream")},
            data={
                "project_id": "test-upload-project",
                "project_name": "test-upload-project",
                "author": "tester",
                "project_path": "/mock/path"
            }
        )

    assert response.status_code == 200
    res_data = response.json()
    assert res_data["status"] == "success"
    assert res_data["nodes_synced"] == 1
    assert res_data["edges_synced"] == 1


