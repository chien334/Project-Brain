"""Comprehensive unit & integration tests for TASK-V31-13:
5 TrackerBridgePlugin adapters, SSRF/HMAC/secret hardening, brain.rca multi-DB binding,
and closed-loop webhook sync-back to uat_executions.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import socket
import time
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.plugins import PluginCategory, PluginRegistry, get_default_registry, reset_default_registry
from projectbrain.plugins.builtins import get_all_builtin_plugins
from projectbrain.plugins.builtins.tracker_bridges import (
    GitHubIssuesTrackerPlugin,
    GitLabIssuesTrackerPlugin,
    JiraTrackerPlugin,
    LinearTrackerPlugin,
    OpenProjectTrackerPlugin,
    register_plugins as register_tracker_bridges,
    sync_resolved_ticket_to_uat,
    validate_tracker_ref,
)
from projectbrain.server.api import create_app
from projectbrain.server.routes.plugins_v3 import _get_registry_and_bind_db, _redact_plugin_config
from projectbrain.server.security_guards import (
    clear_webhook_nonce_cache,
    compute_hmac_webhook_signature,
    encrypt_secret,
)


@pytest.fixture
def isolated_tracker_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide isolated SQLite multi-DB workspace, registry, and nonce cache."""
    orig_db_url = env.database_url
    orig_multi_db = env.multi_db_enabled
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws)

    db_file = tmp_path / "tracker_test.db"
    monkeypatch.setenv("PB_DB_PATH", str(db_file))
    monkeypatch.setenv("OM_DB_PATH", str(db_file))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(db_file))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_SECRET_KEY", "test-tracker-master-secret-v31")
    monkeypatch.delenv("PB_ALLOW_PRIVATE_TRACKER_URLS", raising=False)
    monkeypatch.delenv("PB_WEBHOOK_SECRET", raising=False)

    env.database_url = f"sqlite:///{db_file}"
    env.multi_db_enabled = True

    tenant_manager.reset()
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.connect()
    reset_default_registry()
    clear_webhook_nonce_cache()

    yield {"workspace": ws, "db_file": db_file, "tmp_path": tmp_path}

    clear_webhook_nonce_cache()
    reset_default_registry()
    tenant_manager.reset()
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    env.database_url = orig_db_url
    env.multi_db_enabled = orig_multi_db


@pytest.fixture
def client(isolated_tracker_env: Dict[str, Any]) -> TestClient:
    return TestClient(create_app())


@pytest.fixture
def public_dns(monkeypatch: pytest.MonkeyPatch):
    def _fake_getaddrinfo(host: str, port: Any, type: Any = 0) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


# ---------------------------------------------------------------------------
# 1. Discovery & Registration of All 5 Tracker Bridges (31 Total Built-ins)
# ---------------------------------------------------------------------------
def test_discover_all_5_tracker_bridges_and_31_builtins(
    client: TestClient,
) -> None:
    builtins = get_all_builtin_plugins()
    assert len(builtins) == 31
    builtin_ids = {p.metadata.plugin_id for p in builtins}
    expected_tracker_ids = {
        "tracker.openproject",
        "tracker.jira",
        "tracker.linear",
        "tracker.github_issues",
        "tracker.gitlab_issues",
    }
    assert expected_tracker_ids.issubset(builtin_ids)

    reg = PluginRegistry()
    assert reg.discover_builtins() == 31
    # Tracker bridges are already registered by discover_builtins(), so re-registering is a no-op
    assert register_tracker_bridges(reg) == []
    # Standalone registration on an empty registry still registers all 5 adapters
    standalone_reg = PluginRegistry()
    added = register_tracker_bridges(standalone_reg)
    assert set(added) == expected_tracker_ids
    tracker_plugins = reg.resolve_all(PluginCategory.TRACKER_BRIDGE)
    assert {p.metadata.plugin_id for p in tracker_plugins} == expected_tracker_ids

    # REST /plugins exposes all 5 tracker_bridge adapters
    res = client.get("/plugins", params={"category": "tracker_bridge"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total_plugins"] == 5
    assert {p["plugin_id"] for p in body["plugins"]} == expected_tracker_ids


# ---------------------------------------------------------------------------
# 2. SSRF Blocking, follow_redirects=False & Ref Hygiene
# ---------------------------------------------------------------------------
def test_ssrf_blocking_and_redirect_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PB_ALLOW_PRIVATE_TRACKER_URLS", raising=False)

    # Blocked URLs: IMDS, loopback, http://
    for bad_url in (
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/api/v3",
        "http://93.184.216.34/api/v3",
        "https://10.0.0.1/api/v3",
    ):
        plugin = OpenProjectTrackerPlugin(
            config={"base_url": bad_url, "api_key": "secret"}
        )
        with pytest.raises(HTTPException) as exc:
            plugin.create_issue("proj1", {"title": "Test"})
        assert exc.value.status_code == 400

    # Mock DNS resolving to public IP + transport returning 302 redirect -> must reject!
    def _fake_public_dns(host: str, port: Any, type: Any = 0) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_dns)

    seen_follow_redirects: List[bool] = []

    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://169.254.169.254/latest/meta-data/"})

    # Verify AsyncClient uses follow_redirects=False and 3xx raises 502
    orig_async_client = httpx.AsyncClient

    class _SpyAsyncClient(orig_async_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen_follow_redirects.append(bool(kwargs.get("follow_redirects", True)))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _SpyAsyncClient)

    redirect_plugin = GitHubIssuesTrackerPlugin(
        config={
            "base_url": "https://api.github.com",
            "token": "ghp_test",
            "project_ref": "org/repo",
            "transport": httpx.MockTransport(_redirect_handler),
        }
    )
    with pytest.raises(HTTPException) as exc_redir:
        redirect_plugin.create_issue("proj1", {"title": "Redirect trap"})
    assert exc_redir.value.status_code == 502
    assert seen_follow_redirects == [False]


def test_tracker_ref_validation_blocks_urls_and_traversal() -> None:
    assert validate_tracker_ref("PROJ-42", "external_ref") == "PROJ-42"
    assert validate_tracker_ref("org/repo#12", "external_ref") == "org/repo#12"
    assert validate_tracker_ref("group/subproject", "project_ref") == "group/subproject"

    for bad_ref in (
        "",
        "../etc/passwd",
        "https://evil.com/steal",
        "http://127.0.0.1/x",
        "PROJ 42",
        "/leading/slash",
        "foo?bar=1",
    ):
        with pytest.raises(HTTPException) as exc:
            validate_tracker_ref(bad_ref, "ref")
        assert exc.value.status_code == 400


# ---------------------------------------------------------------------------
# 3. Secret Redaction & Encryption on Save / Decryption on Use
# ---------------------------------------------------------------------------
def test_secret_redaction_and_encryption_on_save(
    client: TestClient,
    isolated_tracker_env: Dict[str, Any],
) -> None:
    raw_cfg = {
        "signing_key": "sign-1",
        "webhook_key": "whk-2",
        "webhook_secret": "whsec-3",
        "pat": "pat-4",
        "jira_key": "jira-5",
        "linear_key": "lin_api_6",
        "openproject_key": "op-7",
        "cookie": "sid=abc",
        "session": "sess-8",
        "token": "tok-9",
        "secret": "sec-10",
        "password": "pw-11",
        "api_key": "ak-12",
        "db_path": "/tmp/safe.db",
        "pattern": "ERR_*",
        "base_url": "https://jira.example.com",
    }
    redacted = _redact_plugin_config(raw_cfg)
    for sens_key in (
        "signing_key",
        "webhook_key",
        "webhook_secret",
        "pat",
        "jira_key",
        "linear_key",
        "openproject_key",
        "cookie",
        "session",
        "token",
        "secret",
        "password",
        "api_key",
    ):
        assert redacted[sens_key] == "***", f"Expected {sens_key} to be redacted"
    assert redacted["db_path"] == "/tmp/safe.db"
    assert redacted["pattern"] == "ERR_*"
    assert redacted["base_url"] == "https://jira.example.com"

    # Saving tracker config via PUT encrypts sensitive fields via encrypt_secret()
    put_res = client.put(
        "/plugins/tracker.jira/config",
        json={
            "project_id": "proj-sec",
            "config": {
                "base_url": "https://jira.example.com",
                "jira_key": "jira_live_secret",
                "webhook_secret": "whsec_live_jira",
                "pat": "pat_secret",
                "session": "sess_secret",
            },
        },
    )
    assert put_res.status_code == 200, put_res.text
    resp_cfg = put_res.json()["config"]
    assert resp_cfg["jira_key"] == "***"
    assert resp_cfg["webhook_secret"] == "***"
    assert resp_cfg["pat"] == "***"
    assert resp_cfg["session"] == "***"

    stored = get_default_registry().get_effective_config("tracker.jira", project_id="proj-sec")
    assert stored["jira_key"].startswith("pbenc:v1:")
    assert stored["webhook_secret"].startswith("pbenc:v1:")
    assert stored["pat"].startswith("pbenc:v1:")
    assert stored["session"].startswith("pbenc:v1:")
    assert "jira_live_secret" not in stored["jira_key"]


# ---------------------------------------------------------------------------
# 4. Mock-Transport CRUD Across All 5 Tracker Adapters (Encrypted Secrets)
# ---------------------------------------------------------------------------
def test_all_5_tracker_adapters_create_and_update_issue_mock_transport(
    isolated_tracker_env: Dict[str, Any],
    public_dns: Any,
) -> None:
    captured: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        captured.append(
            {
                "method": request.method,
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "private_token": request.headers.get("private-token"),
                "body": body,
            }
        )
        url_str = str(request.url)
        if "/api/v3/projects/" in url_str:
            return httpx.Response(201, json={"id": 101, "_links": {"status": {"title": "New"}}})
        if "/api/v3/work_packages/" in url_str:
            return httpx.Response(200, json={"id": 101, "_links": {"status": {"title": "Closed"}}})
        if "/rest/api/3/issue" in url_str and request.method == "POST":
            return httpx.Response(201, json={"id": "1001", "key": "QA-42"})
        if "/rest/api/3/issue/" in url_str and request.method == "PUT":
            return httpx.Response(204)
        if url_str.endswith("/graphql"):
            q = body.get("query", "")
            if "issueCreate" in q:
                return httpx.Response(
                    200,
                    json={"data": {"issueCreate": {"success": True, "issue": {"id": "lin-1", "identifier": "ENG-77", "state": {"name": "Todo"}}}}},
                )
            return httpx.Response(
                200,
                json={"data": {"issueUpdate": {"success": True, "issue": {"id": "lin-1", "identifier": "ENG-77", "state": {"name": "Done"}}}}},
            )
        if "/repos/" in url_str:
            return httpx.Response(200, json={"number": 55, "state": "open" if request.method == "POST" else "closed"})
        if "/api/v4/projects/" in url_str:
            return httpx.Response(200, json={"iid": 88, "state": "opened" if request.method == "POST" else "closed"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)

    # 1. OpenProject (encrypted openproject_key)
    op = OpenProjectTrackerPlugin(
        config={
            "base_url": "https://op.example.com",
            "openproject_key": encrypt_secret("op-secret-key"),
            "transport": transport,
        }
    )
    op_c = op.create_issue("my-proj", {"title": "Bug 1", "description": "Details"})
    assert op_c["external_ref"] == "101"
    op_u = op.update_issue("my-proj", "101", {"title": "Bug 1 Updated"})
    assert op_u["updated"] is True

    # 2. Jira (encrypted jira_key + email Basic auth)
    jira = JiraTrackerPlugin(
        config={
            "base_url": "https://jira.example.com",
            "email": "qa@example.com",
            "jira_key": encrypt_secret("jira-secret-token"),
            "project_ref": "QA",
            "transport": transport,
        }
    )
    jr_c = jira.create_issue("my-proj", {"title": "Crash on boot"})
    assert jr_c["external_ref"] == "QA-42"
    jr_u = jira.update_issue("my-proj", "QA-42", {"title": "Crash fixed"})
    assert jr_u["updated"] is True

    # 3. Linear (encrypted linear_key)
    lin = LinearTrackerPlugin(
        config={
            "linear_key": encrypt_secret("lin_api_decrypted"),
            "project_ref": "team-eng",
            "transport": transport,
        }
    )
    ln_c = lin.create_issue("my-proj", {"title": "BLE timeout"})
    assert ln_c["external_ref"] == "ENG-77"
    ln_u = lin.update_issue("my-proj", "ENG-77", {"state_id": "state-done"})
    assert ln_u["updated"] is True

    # 4. GitHub Issues
    gh = GitHubIssuesTrackerPlugin(
        config={
            "token": encrypt_secret("ghp_decrypted"),
            "project_ref": "acme/device-fw",
            "transport": transport,
        }
    )
    gh_c = gh.create_issue("my-proj", {"title": "UART CRC error"})
    assert gh_c["external_ref"] == "55"
    gh_u = gh.update_issue("my-proj", "55", {"state": "closed"})
    assert gh_u["updated"] is True

    # 5. GitLab Issues
    gl = GitLabIssuesTrackerPlugin(
        config={
            "base_url": "https://gitlab.example.com",
            "pat": encrypt_secret("glpat-decrypted"),
            "project_ref": "acme/backend",
            "transport": transport,
        }
    )
    gl_c = gl.create_issue("my-proj", {"title": "500 on /login"})
    assert gl_c["external_ref"] == "88"
    gl_u = gl.update_issue("my-proj", "88", {"status": "closed"})
    assert gl_u["updated"] is True

    assert len(captured) == 10
    # Verify decrypted tokens were transmitted
    assert captured[4]["auth"] == "lin_api_decrypted"
    assert captured[6]["auth"] == "Bearer ghp_decrypted"
    assert captured[8]["private_token"] == "glpat-decrypted"


# ---------------------------------------------------------------------------
# 5. Webhook Parsing, HMAC + 300s Skew + Replay Rejection & UAT Sync-Back
# ---------------------------------------------------------------------------
def test_tracker_webhook_hmac_skew_replay_isolation_and_uat_sync(
    client: TestClient,
    isolated_tracker_env: Dict[str, Any],
) -> None:
    proj_id = "proj_uat_sync"
    other_proj = "proj_other"
    secret = "whsec_proj_uat_only_123"
    now_ms = int(time.time() * 1000)

    # Seed UAT execution in fail state linked to external_ticket_ref="42"
    db.execute(
        "INSERT INTO uat_cycles (id, project_id, cycle_code, title, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("cyc-1", proj_id, "UAT-R1", "Regression R1", "in_progress", now_ms, now_ms),
    )
    db.execute(
        "INSERT INTO uat_executions "
        "(id, cycle_id, project_id, title, priority, status, external_ticket_ref, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("exec-fail", "cyc-1", proj_id, "Verify BLE pairing", "P0", "fail", "42", now_ms, now_ms),
    )
    db.execute(
        "INSERT INTO uat_executions "
        "(id, cycle_id, project_id, title, priority, status, external_ticket_ref, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("exec-pass", "cyc-1", proj_id, "Already passed case", "P1", "pass", "42", now_ms, now_ms),
    )
    db.commit()

    # Configure per-project secret ONLY for proj_uat_sync (plus a global secret that MUST NOT apply to proj_other)
    assert (
        client.put(
            "/plugins/tracker.openproject/config",
            json={"config": {"webhook_secret": "global_must_not_fallback"}},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/plugins/tracker.openproject/config",
            json={"project_id": proj_id, "config": {"webhook_secret": secret}},
        ).status_code
        == 200
    )

    payload = {
        "action": "work_package:updated",
        "fix_commit_sha": "deadbeef1234",
        "work_package": {
            "id": 42,
            "_links": {"status": {"title": "Closed", "isClosed": True}},
        },
    }
    raw_body = json.dumps(payload).encode("utf-8")

    # A. Cross-tenant: proj_other has NO per-project secret -> MUST reject 401 (no global fallback)
    ts_now = str(int(time.time()))
    global_sig = compute_hmac_webhook_signature(raw_body, ts_now, "nonce-cross", "global_must_not_fallback")
    cross_res = client.post(
        f"/v3/webhooks/tracker/openproject?project_id={other_proj}",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-OpenProject-Signature": global_sig,
            "X-PB-Timestamp": ts_now,
            "X-PB-Nonce": "nonce-cross",
        },
    )
    assert cross_res.status_code == 401

    # B. Missing timestamp/nonce -> MUST reject 401
    raw_sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    no_replay_headers_res = client.post(
        f"/v3/webhooks/tracker/openproject?project_id={proj_id}",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-OpenProject-Signature": raw_sig,
        },
    )
    assert no_replay_headers_res.status_code == 401

    # C. Expired timestamp (> 300s) -> MUST reject 401
    old_ts = str(int(time.time()) - 400)
    old_sig = compute_hmac_webhook_signature(raw_body, old_ts, "nonce-expired", secret)
    expired_res = client.post(
        f"/v3/webhooks/tracker/openproject?project_id={proj_id}",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-OpenProject-Signature": old_sig,
            "X-PB-Timestamp": old_ts,
            "X-PB-Nonce": "nonce-expired",
        },
    )
    assert expired_res.status_code == 401

    # D. Valid HMAC + timestamp + fresh nonce -> 200 & updates fail -> retest_ready with fix_commit_sha
    fresh_nonce = "nonce-valid-1"
    valid_sig = compute_hmac_webhook_signature(raw_body, ts_now, fresh_nonce, secret)
    ok_res = client.post(
        f"/v3/webhooks/tracker/openproject?project_id={proj_id}",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-OpenProject-Signature": valid_sig,
            "X-PB-Timestamp": ts_now,
            "X-PB-Nonce": fresh_nonce,
        },
    )
    assert ok_res.status_code == 200, ok_res.text
    body = ok_res.json()
    assert body["event"]["provider"] == "openproject"
    assert body["event"]["external_ticket_ref"] == "42"
    assert body["event"]["is_resolved"] is True
    assert body["event"]["fix_commit_sha"] == "deadbeef1234"
    assert body["uat_sync"]["updated_count"] == 1
    assert body["uat_sync"]["updated_execution_ids"] == ["exec-fail"]

    row_fail = db.fetchone(
        "SELECT status, fix_commit_sha FROM uat_executions WHERE project_id = ? AND id = ?",
        (proj_id, "exec-fail"),
    )
    assert row_fail is not None
    assert row_fail["status"] == "retest_ready"
    assert row_fail["fix_commit_sha"] == "deadbeef1234"

    # Passed execution remains untouched
    row_pass = db.fetchone(
        "SELECT status, fix_commit_sha FROM uat_executions WHERE project_id = ? AND id = ?",
        (proj_id, "exec-pass"),
    )
    assert row_pass is not None
    assert row_pass["status"] == "pass"

    # E. Replay with same nonce -> MUST reject 401
    replay_res = client.post(
        f"/v3/webhooks/tracker/openproject?project_id={proj_id}",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-OpenProject-Signature": valid_sig,
            "X-PB-Timestamp": ts_now,
            "X-PB-Nonce": fresh_nonce,
        },
    )
    assert replay_res.status_code == 401


def test_parse_webhook_standard_shape_all_providers() -> None:
    op = OpenProjectTrackerPlugin().parse_webhook(
        {"X-OpenProject-Event": "work_package:updated"},
        {"action": "work_package:updated", "work_package": {"id": 11, "_links": {"status": {"title": "Closed"}}}},
    )
    assert op == {
        "provider": "openproject",
        "event_type": "work_package:updated",
        "external_ticket_ref": "11",
        "status": "Closed",
        "is_resolved": True,
        "fix_commit_sha": None,
    }

    jira = JiraTrackerPlugin().parse_webhook(
        {},
        {
            "webhookEvent": "jira:issue_updated",
            "issue": {"key": "ENG-99", "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}}},
            "fix_commit_sha": "abc1234",
        },
    )
    assert jira["provider"] == "jira"
    assert jira["external_ticket_ref"] == "ENG-99"
    assert jira["is_resolved"] is True
    assert jira["fix_commit_sha"] == "abc1234"

    lin = LinearTrackerPlugin().parse_webhook(
        {},
        {"type": "Issue", "action": "update", "data": {"identifier": "LIN-7", "state": {"name": "Done", "type": "completed"}}},
    )
    assert lin["provider"] == "linear"
    assert lin["external_ticket_ref"] == "LIN-7"
    assert lin["is_resolved"] is True

    gh = GitHubIssuesTrackerPlugin().parse_webhook(
        {"X-GitHub-Event": "issues"},
        {"action": "closed", "issue": {"number": 55, "state": "closed"}},
    )
    assert gh["provider"] == "github_issues"
    assert gh["external_ticket_ref"] == "55"
    assert gh["is_resolved"] is True

    gl = GitLabIssuesTrackerPlugin().parse_webhook(
        {"X-Gitlab-Event": "Issue Hook"},
        {"object_kind": "issue", "object_attributes": {"iid": 88, "state": "closed", "action": "close"}},
    )
    assert gl["provider"] == "gitlab_issues"
    assert gl["external_ticket_ref"] == "88"
    assert gl["is_resolved"] is True


# ---------------------------------------------------------------------------
# 6. brain.rca Multi-DB Binding & Direct sync_resolved_ticket_to_uat
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_brain_rca_bound_to_core_db_in_sqlite_multidb_mode(
    isolated_tracker_env: Dict[str, Any],
) -> None:
    reg = _get_registry_and_bind_db("proj_rca_multidb")
    rca = reg.get("brain.rca")
    assert rca is not None
    assert rca.config.get("db") is db

    res = await rca.execute(
        {
            "project_id": "proj_rca_multidb",
            "run_id": "run-1",
            "stacktrace_or_log": "HardFault CFSR=0x00008200 at PC=0x08001234",
        }
    )
    assert res["status"] == "ok"
    row = db.fetchone(
        "SELECT incident_id, fault_domain FROM v3_rca_incidents WHERE project_id = ? AND incident_id = ?",
        ("proj_rca_multidb", res["incident_id"]),
    )
    assert row is not None
    assert row["fault_domain"] == "Firmware"


def test_sync_resolved_ticket_to_uat_blocks_only_fail_and_blocked(
    isolated_tracker_env: Dict[str, Any],
) -> None:
    now_ms = int(time.time() * 1000)
    db.execute(
        "INSERT INTO uat_executions (id, cycle_id, project_id, title, status, external_ticket_ref, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("exec-blk", "c1", "p-sync", "Blocked test", "blocked", "BUG-9", now_ms, now_ms),
    )
    db.commit()

    sync_res = sync_resolved_ticket_to_uat("p-sync", "BUG-9", fix_commit_sha="c0ffee99")
    assert sync_res["updated_count"] == 1
    assert sync_res["updated_execution_ids"] == ["exec-blk"]
    row = db.fetchone(
        "SELECT status, fix_commit_sha FROM uat_executions WHERE project_id = ? AND id = ?",
        ("p-sync", "exec-blk"),
    )
    assert row["status"] == "retest_ready"
    assert row["fix_commit_sha"] == "c0ffee99"


def test_v3_tracker_push_endpoint_and_private_url_override(
    client: TestClient,
    isolated_tracker_env: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_ms = int(time.time() * 1000)
    proj_id = "proj-push"
    db.execute(
        "INSERT INTO uat_executions (id, cycle_id, project_id, title, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("exec-push-1", "cyc-p", proj_id, "Push defect test", "fail", now_ms, now_ms),
    )
    db.commit()

    seen_urls: List[str] = []

    def _private_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.method == "POST":
            return httpx.Response(201, json={"key": "INT-99"})
        return httpx.Response(204)

    monkeypatch.setenv("PB_ALLOW_PRIVATE_TRACKER_URLS", "true")
    reg = _get_registry_and_bind_db(proj_id)
    jira_plugin = reg.get("tracker.jira")
    assert jira_plugin is not None
    jira_plugin.on_load({"transport": httpx.MockTransport(_private_handler)})
    reg.configure(
        "tracker.jira",
        {
            "base_url": "http://10.0.0.50:8080",
            "jira_key": encrypt_secret("int_jira_secret"),
            "project_ref": "INT",
        },
        project_id=proj_id,
    )

    create_res = client.post(
        "/v3/trackers/jira/push",
        json={
            "project_id": proj_id,
            "action": "create",
            "uat_execution_id": "exec-push-1",
            "payload": {"title": "Internal defect"},
        },
    )
    assert create_res.status_code == 200, create_res.text
    assert create_res.json()["result"]["external_ref"] == "INT-99"

    linked = db.fetchone(
        "SELECT external_ticket_ref FROM uat_executions WHERE project_id = ? AND id = ?",
        (proj_id, "exec-push-1"),
    )
    assert linked is not None
    assert linked["external_ticket_ref"] == "INT-99"

    update_res = client.post(
        "/v3/trackers/tracker.jira/push",
        json={
            "project_id": proj_id,
            "action": "update",
            "external_ref": "INT-99",
            "payload": {"title": "Updated defect"},
        },
    )
    assert update_res.status_code == 200, update_res.text
    assert update_res.json()["result"]["updated"] is True
    assert seen_urls == [
        "http://10.0.0.50:8080/rest/api/3/issue",
        "http://10.0.0.50:8080/rest/api/3/issue/INT-99",
    ]

