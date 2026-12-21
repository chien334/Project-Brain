"""GES-S5 Stage 4 QA tests: Per-User Concurrent Sessions & Anti-Spam Queue.

Covers:
1. Per-user concurrency cap without starving other users (live-sessions counts +
   immediate 2nd global slot grant to another user + FairConcurrencyQueue unit test).
2. Per-user anti-spam queue limit (HTTP 429 ``user_queue_limit_exceeded``,
   ``Retry-After``, ``spam_rejected_count`` telemetry, ``gateway_audit_logs``
   ``status='rate_limited'``, both JSON & SSE streaming + zero-queue cap).
3. Cooldown burst guard (HTTP 429 ``request_cooldown_exceeded`` via upstream and
   project policy + live ``PATCH /admin/gateway/upstreams/{id}`` reset to 0).
4. Live cancel of queued & streaming requests via admin single/user cancel and
   PM project-scoped live-sessions & cancel (zero leakage of foreign projects'
   sessions/spam counts + HTTP 403 cross-project cancel denial + audit logs).
5. 3-tier configurable limits (global settings, upstream, project policy, user
   overrides) & PM ceiling/floor enforcement (HTTP 403 ``quota_exceeds_project_ceiling``
   and HTTP 400 ``quota_bypass_attempt`` on user create and patch).

All tests run in isolated temporary SQLite environments (never mutating live PG)
with zero leaked threads or queue slots.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, Union

import pytest

from ges_helpers import (
    _clear_upstream_registry_cache,
    _reset_rate_limiters,
    login_session,
    make_ges_client,
    make_ges_env,
    rotate_admin_token,
    seed_account,
)
from ges_mock_upstream import MockLMStudioServer
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.gateway import oauth_service, upstream_pool
from projectbrain.gateway.config import get_gateway_settings
from projectbrain.gateway.db_tx import fetchall
from projectbrain.gateway.proxy import GatewayIdentity, _resolve_user_queue_limits
from projectbrain.gateway.upstream_pool import (
    FairConcurrencyQueue,
    SpamBurstError,
    UserQueueFullError,
    live_sessions,
)
from projectbrain.server.api import create_app

UPSTREAM_ID = "mock-lms-s5"
CHAT_ALIAS = "ges-s5-chat"
RAW_CHAT_MODEL = "qwen3-coder-30b-a3b-mlx"
PROJECT_ALPHA = "proj-alpha"
PROJECT_BETA = "proj-beta"

_ANTI_SPAM_ENV_VARS: Tuple[str, ...] = (
    "PB_GATEWAY_MAX_CONCURRENT_PER_USER",
    "PB_GATEWAY_MAX_QUEUED_PER_USER",
    "PB_GATEWAY_MIN_REQUEST_INTERVAL_MS",
)


# ---------------------------------------------------------------------------
# Fixtures & Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_upstream_factory():
    """Start in-process MockLMStudioServer instances and stop all cleanly on teardown."""
    servers: List[MockLMStudioServer] = []

    def _start(**kwargs: Any) -> MockLMStudioServer:
        srv = MockLMStudioServer(**kwargs)
        srv.start()
        servers.append(srv)
        return srv

    yield _start
    for srv in servers:
        with contextlib.suppress(Exception):
            srv.stop()
    dangling = [t.name for t in threading.enumerate() if t.name.startswith("mock-lmstudio-")]
    assert not dangling, f"Dangling mock upstream threads detected: {dangling!r}"


@contextmanager
def _isolated_ges_app(
    monkeypatch: Any,
    tmp_path: Union[Path, str],
    **env_kwargs: Any,
) -> Iterator[Tuple[Any, Dict[str, Any]]]:
    """Yield ``(FastAPI app, env_info)`` in a clean SQLite sandbox with single-loop ASGI use."""
    for key in _ANTI_SPAM_ENV_VARS:
        monkeypatch.delenv(key, raising=False)
    live_sessions.reset()
    env_info = make_ges_env(monkeypatch, tmp_path, **env_kwargs)
    temp_conn = env_info.get("_conn")
    app = create_app()
    try:
        yield app, env_info
    finally:
        live_sessions.reset()
        _reset_rate_limiters()
        _clear_upstream_registry_cache()
        tenant_manager.reset()
        active_conn = db.conn
        if active_conn is not None and not db.is_postgres:
            if temp_conn is None or active_conn is temp_conn:
                with contextlib.suppress(Exception):
                    active_conn.close()
                db.conn = None
        if temp_conn is not None and temp_conn is not active_conn:
            with contextlib.suppress(Exception):
                temp_conn.close()


def _bearer(token: str, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if extra:
        headers.update(extra)
    return headers


def _chat_payload(
    alias: str = CHAT_ALIAS,
    *,
    stream: bool = False,
    content: str = "Hello live sessions queue test.",
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "model": alias,
        "messages": [{"role": "user", "content": content}],
    }
    if stream:
        payload["stream"] = True
    return payload


def _seed_rotated_admin_token() -> str:
    """Seed admin with a non-default rotated token suitable for ODC local-only admin APIs."""
    info = seed_account(
        "admin",
        role_preset="admin",
        allowed_projects="*",
        rotate_seed=True,
    )
    return str(info["token"])


def _seed_gateway_user(
    username: str,
    *,
    project_id: str = PROJECT_ALPHA,
    role_preset: str = "developer",
    allowed_projects: Optional[Any] = None,
    max_concurrent_requests: Optional[int] = None,
    max_queued_requests: Optional[int] = None,
    min_request_interval_ms: Optional[int] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Seed an account with optional anti-spam user overrides and issue a ``pb_gw_*`` key."""
    eff_allowed = allowed_projects if allowed_projects is not None else [project_id]
    acct = seed_account(
        username,
        role_preset=role_preset,
        allowed_projects=eff_allowed,
        primary_project_id=project_id,
    )
    if (
        max_concurrent_requests is not None
        or max_queued_requests is not None
        or min_request_interval_ms is not None
    ):
        db.execute(
            """
            UPDATE user_llm_policies
            SET max_concurrent_requests = ?,
                max_queued_requests = ?,
                min_request_interval_ms = ?
            WHERE username = ?
            """,
            (
                max_concurrent_requests,
                max_queued_requests,
                min_request_interval_ms,
                username,
            ),
        )
        db.commit()
    gw_token, key_meta = oauth_service.issue_gateway_key(
        username,
        project_id=project_id,
        ttl_seconds=3600,
        issued_by="tests",
    )
    return gw_token, {**acct, "key": key_meta}


def _queue_snapshot(upstream_id: str = UPSTREAM_ID) -> Dict[str, Any]:
    row = upstream_pool.registry.get(upstream_id)
    assert row is not None, f"Upstream {upstream_id!r} not found in registry"
    return upstream_pool.registry.queue_for(upstream_id, row).snapshot()


async def _wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 4.0,
    interval: float = 0.01,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Timed out waiting for condition.")


# ---------------------------------------------------------------------------
# Pure single-event-loop ASGI invocation helper
# ---------------------------------------------------------------------------


def _build_asgi_scope(
    method: str,
    path: str,
    headers: Optional[Dict[str, str]] = None,
    query: str = "",
) -> Dict[str, Any]:
    raw_headers = [
        (str(k).lower().encode("latin-1"), str(v).encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query.encode("latin-1"),
        "headers": raw_headers,
        "client": ("127.0.0.1", 52345),
        "server": ("testserver", 80),
        "root_path": "",
    }


def _make_asgi_receive(body_bytes: bytes) -> Callable[[], Any]:
    delivered = False

    async def receive() -> Dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    return receive


async def _invoke_asgi(
    app: Any,
    method: str,
    path: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Any = None,
    query: str = "",
    sent: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    """Execute an HTTP request against the full ASGI app on the current event loop."""
    req_headers = dict(headers or {})
    if json_body is not None:
        raw_body = json.dumps(json_body).encode("utf-8")
        if not any(k.lower() == "content-type" for k in req_headers):
            req_headers["Content-Type"] = "application/json"
        req_headers["Content-Length"] = str(len(raw_body))
    else:
        raw_body = b""

    sent_list = sent if sent is not None else []
    scope = _build_asgi_scope(method, path, req_headers, query)
    receive = _make_asgi_receive(raw_body)

    async def send(message: Dict[str, Any]) -> None:
        sent_list.append(message)

    await app(scope, receive, send)

    start = next(
        (m for m in sent_list if m.get("type") == "http.response.start"),
        None,
    )
    assert start is not None, f"ASGI app did not send http.response.start for {method} {path}"
    resp_headers = {
        k.decode("latin-1").lower(): v.decode("latin-1")
        for k, v in (start.get("headers") or ())
    }
    resp_body = b"".join(
        m.get("body") or b""
        for m in sent_list
        if m.get("type") == "http.response.body"
    )
    return int(start["status"]), resp_headers, resp_body


async def _setup_upstream_and_model(
    app: Any,
    admin_headers: Dict[str, str],
    base_url: str,
    *,
    upstream_id: str = UPSTREAM_ID,
    alias_id: str = CHAT_ALIAS,
    max_concurrent_requests: int = 2,
    max_concurrent_per_user: int = 1,
    max_queued_per_user: int = 2,
    min_request_interval_ms: int = 0,
    max_queue_size: int = 10,
    queue_timeout_seconds: int = 10,
) -> None:
    st, _, body = await _invoke_asgi(
        app,
        "POST",
        "/admin/gateway/upstreams",
        headers=admin_headers,
        json_body={
            "upstream_id": upstream_id,
            "display_name": f"Mock Upstream {upstream_id}",
            "base_url": base_url,
            "max_concurrent_requests": max_concurrent_requests,
            "max_concurrent_per_user": max_concurrent_per_user,
            "max_queued_per_user": max_queued_per_user,
            "min_request_interval_ms": min_request_interval_ms,
            "max_queue_size": max_queue_size,
            "queue_timeout_seconds": queue_timeout_seconds,
            "request_timeout_seconds": 30,
        },
    )
    assert st == 201, f"Failed creating upstream: {st} {body!r}"

    st, _, body = await _invoke_asgi(
        app,
        "POST",
        "/admin/gateway/models",
        headers=admin_headers,
        json_body={
            "alias_id": alias_id,
            "display_name": "GES S5 Chat",
            "upstream_id": upstream_id,
            "upstream_model_name": RAW_CHAT_MODEL,
            "model_type": "chat",
            "min_role_tier": "trainee",
            "is_enabled": True,
        },
    )
    assert st == 201, f"Failed creating model alias: {st} {body!r}"


def _per_user_entry(payload: Dict[str, Any], username: str) -> Dict[str, Any]:
    for item in payload.get("per_user", []):
        if item.get("username") == username:
            return item
    raise AssertionError(
        f"User {username!r} not found in per_user: {payload.get('per_user')!r}"
    )


# ===========================================================================
# 1. Per-User Concurrency Cap Without Starving Other Users
# ===========================================================================


def test_per_user_concurrency_cap_without_starving_other_users(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """User A capped at 1 active + 1 queued while User B immediately takes the 2nd global slot."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(delay_seconds=0.55)
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)
        alice_tok, _ = _seed_gateway_user("alice", project_id=PROJECT_ALPHA)
        bob_tok, _ = _seed_gateway_user("bob", project_id=PROJECT_ALPHA)

        async def scenario() -> None:
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=2,
                max_concurrent_per_user=1,
                max_queued_per_user=2,
            )

            # User A launches 2 concurrent slow requests.
            a1 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(content="alice-1"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_active"] == 1
            )

            a2 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(content="alice-2"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_queued"] == 1
            )

            # Verify exact live-sessions telemetry for User A before User B arrives.
            st, _, raw = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
            )
            assert st == 200, raw
            snap_a = json.loads(raw)
            assert snap_a["summary"]["total_active"] == 1
            assert snap_a["summary"]["total_queued"] == 1
            assert snap_a["summary"]["total_in_flight"] == 2
            assert snap_a["summary"]["active_users"] == 1

            alice_info = _per_user_entry(snap_a, "alice")
            assert alice_info["active_count"] == 1
            assert alice_info["queued_count"] == 1
            assert alice_info["total_in_flight"] == 2
            assert alice_info["max_concurrent_limit"] == 1
            assert alice_info["max_queued_limit"] == 2
            assert {s["state"] for s in snap_a["sessions"]} == {"running", "queued"}

            # User B launches 1 slow request and MUST immediately take the 2nd global slot!
            b1 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(bob_tok),
                    json_body=_chat_payload(content="bob-1"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_active"] == 2
            )
            assert not a1.done(), "User B waited for User A instead of taking the free global slot!"

            st2, _, raw2 = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
            )
            assert st2 == 200, raw2
            snap_ab = json.loads(raw2)
            assert snap_ab["summary"]["total_active"] == 2
            assert snap_ab["summary"]["total_queued"] == 1
            assert snap_ab["summary"]["total_in_flight"] == 3
            assert snap_ab["summary"]["active_users"] == 2

            alice_now = _per_user_entry(snap_ab, "alice")
            bob_now = _per_user_entry(snap_ab, "bob")
            assert alice_now["active_count"] == 1
            assert alice_now["queued_count"] == 1
            assert alice_now["total_in_flight"] == 2
            assert bob_now["active_count"] == 1
            assert bob_now["queued_count"] == 0
            assert bob_now["total_in_flight"] == 1

            # Verify username filter on GET /admin/gateway/live-sessions.
            st_f, _, raw_f = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
                query="username=bob",
            )
            assert st_f == 200, raw_f
            snap_bob_only = json.loads(raw_f)
            assert [u["username"] for u in snap_bob_only["per_user"]] == ["bob"]
            assert len(snap_bob_only["sessions"]) == 1
            assert snap_bob_only["sessions"][0]["state"] == "running"

            # Wait for all 3 requests to complete cleanly.
            r_a1, r_a2, r_b1 = await asyncio.wait_for(
                asyncio.gather(a1, a2, b1),
                timeout=6.0,
            )
            assert r_a1[0] == 200, r_a1[2]
            assert r_a2[0] == 200, r_a2[2]
            assert r_b1[0] == 200, r_b1[2]
            assert mock.max_concurrent_observed == 2
            assert mock.request_count == 3

            # Zero leaked slots or sessions afterward.
            st_end, _, raw_end = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
            )
            assert st_end == 200
            snap_end = json.loads(raw_end)
            assert snap_end["summary"]["total_active"] == 0
            assert snap_end["summary"]["total_queued"] == 0
            assert snap_end["summary"]["total_in_flight"] == 0
            assert snap_end["sessions"] == []

            qsnap = _queue_snapshot()
            assert qsnap["active_slots"] == 0
            assert qsnap["queued_waiters"] == 0
            assert qsnap["active_by_user"] == {}
            assert qsnap["queued_by_user"] == {}

        asyncio.run(scenario())


def test_fair_queue_unit_per_user_cap_and_non_starvation():
    """Unit-verify FairConcurrencyQueue per-user cap, non-starvation, and spam errors."""

    async def scenario() -> None:
        q = FairConcurrencyQueue(
            max_concurrent=2,
            max_queue_size=10,
            queue_timeout_seconds=2.0,
            max_concurrent_per_user=1,
            max_queued_per_user=1,
            min_request_interval_ms=0,
        )
        t_a1 = await q.acquire("alice")
        assert t_a1.waited_ms == 0

        a2_task = asyncio.create_task(q.acquire("alice"))
        await asyncio.sleep(0)
        assert q.snapshot()["active_by_user"] == {"alice": 1}
        assert q.snapshot()["queued_by_user"] == {"alice": 1}

        # 3rd request from alice hits per-user queue limit immediately.
        with pytest.raises(UserQueueFullError) as exc_info:
            await q.acquire("alice")
        assert exc_info.value.code == "user_queue_limit_exceeded"
        assert q.snapshot()["spam_rejected_total"] == 1

        # Bob immediately gets the 2nd global slot without waiting for alice.
        t_b1 = await q.acquire("bob")
        assert t_b1.waited_ms == 0
        assert q.snapshot()["active_slots"] == 2
        assert q.snapshot()["active_by_user"] == {"alice": 1, "bob": 1}

        # Releasing bob must NOT promote alice's 2nd waiter while alice still holds slot 1.
        q.release(t_b1)
        await asyncio.sleep(0)
        assert not a2_task.done()
        assert q.snapshot()["active_by_user"] == {"alice": 1}

        # Releasing alice's 1st slot promotes alice's queued waiter immediately.
        q.release(t_a1)
        t_a2 = await asyncio.wait_for(a2_task, timeout=1.0)
        assert t_a2.user_key == "alice"
        q.release(t_a2)

        final = q.snapshot()
        assert final["active_slots"] == 0
        assert final["queued_waiters"] == 0
        assert final["active_by_user"] == {}
        assert final["queued_by_user"] == {}

        # Verify cooldown guard raises SpamBurstError and releases immediately when reset to 0.
        q.configure(min_request_interval_ms=800)
        t_c1 = await q.acquire("charlie")
        q.release(t_c1)
        with pytest.raises(SpamBurstError) as burst_exc:
            await q.acquire("charlie")
        assert burst_exc.value.code == "request_cooldown_exceeded"
        assert burst_exc.value.retry_after >= 1

        q.configure(min_request_interval_ms=0)
        t_c2 = await q.acquire("charlie")
        q.release(t_c2)
        assert q.snapshot()["active_slots"] == 0
        assert q.snapshot()["queued_waiters"] == 0

    asyncio.run(scenario())


# ===========================================================================
# 2. Per-User Anti-Spam Queue Limit (HTTP 429 user_queue_limit_exceeded)
# ===========================================================================


def test_per_user_anti_spam_queue_limit_429_and_audit_log(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """With max_concurrent_per_user=1, max_queued_per_user=1, 3rd concurrent call gets 429."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(delay_seconds=0.45)
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)
        alice_tok, _ = _seed_gateway_user("alice", project_id=PROJECT_ALPHA)

        async def scenario() -> None:
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=2,
                max_concurrent_per_user=1,
                max_queued_per_user=1,
                max_queue_size=10,
            )

            t1 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(content="req-1"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_active"] == 1
            )

            t2 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(content="req-2"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_queued"] == 1
            )

            # 3rd concurrent request from User A must fail immediately with HTTP 429.
            st3, hdrs3, body3 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alice_tok),
                json_body=_chat_payload(content="req-3-spam"),
            )
            assert st3 == 429, f"Expected 429, got {st3}: {body3!r}"
            assert "retry-after" in hdrs3 and int(hdrs3["retry-after"]) >= 1
            err_body = json.loads(body3)
            assert "detail" not in err_body
            assert err_body["error"]["code"] == "user_queue_limit_exceeded"
            assert err_body["error"]["type"] == "rate_limit_error"

            # Verify live-sessions telemetry reports spam_rejected_count >= 1.
            st_live, _, raw_live = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
            )
            assert st_live == 200, raw_live
            snap = json.loads(raw_live)
            assert snap["summary"]["total_spam_rejected"] >= 1
            alice_row = _per_user_entry(snap, "alice")
            assert alice_row["spam_rejected_count"] >= 1
            assert alice_row["active_count"] == 1
            assert alice_row["queued_count"] == 1

            up_entry = next(
                u for u in snap["upstreams"] if u["upstream_id"] == UPSTREAM_ID
            )
            assert up_entry["spam_rejected_total"] >= 1

            # Verify gateway_audit_logs persisted status="rate_limited" row.
            audit_rows = fetchall(
                "SELECT actor_username, project_id, status, http_status, error_message "
                "FROM gateway_audit_logs WHERE actor_username = ? AND status = 'rate_limited'",
                ("alice",),
            )
            assert len(audit_rows) >= 1
            assert audit_rows[0]["http_status"] == 429
            assert audit_rows[0]["project_id"] == PROJECT_ALPHA

            # Req 1 and Req 2 complete normally.
            r1, r2 = await asyncio.wait_for(asyncio.gather(t1, t2), timeout=5.0)
            assert r1[0] == 200, r1[2]
            assert r2[0] == 200, r2[2]
            assert mock.request_count == 2

            # Clean state afterward.
            assert _queue_snapshot()["active_slots"] == 0
            assert _queue_snapshot()["queued_waiters"] == 0
            end_snap = live_sessions.snapshot()
            assert end_snap["summary"]["total_active"] == 0
            assert end_snap["summary"]["total_queued"] == 0
            assert end_snap["summary"]["total_spam_rejected"] >= 1

        asyncio.run(scenario())


def test_per_user_zero_queue_limit_rejects_streaming_429(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """With max_queued_per_user=0, a 2nd concurrent SSE stream gets HTTP 429 before SSE commit."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(
            chunk_delay_seconds=0.15,
            stream_chunks=("part1 ", "part2 ", "part3 "),
        )
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)
        alice_tok, _ = _seed_gateway_user("alice", project_id=PROJECT_ALPHA)

        async def scenario() -> None:
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=2,
                max_concurrent_per_user=1,
                max_queued_per_user=0,
                max_queue_size=10,
            )

            sent1: List[Dict[str, Any]] = []
            s1 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(stream=True),
                    sent=sent1,
                )
            )
            await _wait_until(
                lambda: any(m.get("type") == "http.response.start" for m in sent1)
            )

            st2, hdrs2, body2 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alice_tok),
                json_body=_chat_payload(stream=True),
            )
            assert st2 == 429, f"Expected 429 for 2nd concurrent stream, got {st2}: {body2!r}"
            assert (hdrs2.get("content-type") or "").startswith("application/json")
            assert "retry-after" in hdrs2 and int(hdrs2["retry-after"]) >= 1
            err = json.loads(body2)["error"]
            assert err["code"] == "user_queue_limit_exceeded"
            assert err["type"] == "rate_limit_error"

            # Verify rate_limited audit row written for streaming path as well.
            rows = fetchall(
                "SELECT status, http_status FROM gateway_audit_logs "
                "WHERE actor_username = 'alice' AND status = 'rate_limited'"
            )
            assert len(rows) >= 1
            assert rows[0]["http_status"] == 429

            r1 = await asyncio.wait_for(s1, timeout=5.0)
            assert r1[0] == 200
            assert b"data: [DONE]" in r1[2]
            assert _queue_snapshot()["active_slots"] == 0
            assert _queue_snapshot()["queued_waiters"] == 0

        asyncio.run(scenario())


# ===========================================================================
# 3. Cooldown Burst Guard (HTTP 429 request_cooldown_exceeded)
# ===========================================================================


def test_cooldown_burst_guard_and_live_upstream_patch_reset(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """min_request_interval_ms=800 triggers 429 on rapid 2nd call; live PATCH to 0 unlocks immediately."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(delay_seconds=0.0)
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)
        alice_tok, _ = _seed_gateway_user("alice", project_id=PROJECT_ALPHA)
        bob_tok, _ = _seed_gateway_user("bob", project_id=PROJECT_ALPHA)

        async def scenario() -> None:
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=2,
                max_concurrent_per_user=2,
                max_queued_per_user=2,
                min_request_interval_ms=800,
            )

            # First call succeeds.
            st1, _, b1 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alice_tok),
                json_body=_chat_payload(content="call-1"),
            )
            assert st1 == 200, b1

            # Immediate 2nd call from same user triggers cooldown 429.
            st2, hdrs2, b2 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alice_tok),
                json_body=_chat_payload(content="call-2-burst"),
            )
            assert st2 == 429, f"Expected 429 cooldown, got {st2}: {b2!r}"
            assert "retry-after" in hdrs2 and int(hdrs2["retry-after"]) >= 1
            err2 = json.loads(b2)["error"]
            assert err2["code"] == "request_cooldown_exceeded"
            assert err2["type"] == "rate_limit_error"

            # Telemetry & audit record the cooldown rejection.
            st_live, _, raw_live = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
            )
            assert st_live == 200
            snap = json.loads(raw_live)
            assert snap["summary"]["total_spam_rejected"] >= 1
            assert _per_user_entry(snap, "alice")["spam_rejected_count"] >= 1

            audit_rows = fetchall(
                "SELECT status, http_status FROM gateway_audit_logs "
                "WHERE actor_username = 'alice' AND status = 'rate_limited'"
            )
            assert len(audit_rows) >= 1
            assert audit_rows[0]["http_status"] == 429

            # Another user is NOT impacted by alice's cooldown.
            st_bob, _, b_bob = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(bob_tok),
                json_body=_chat_payload(content="bob-ok"),
            )
            assert st_bob == 200, b_bob

            # Live PATCH upstream min_request_interval_ms=0 -> immediately allows rapid calls!
            st_patch, _, raw_patch = await _invoke_asgi(
                app,
                "PATCH",
                f"/admin/gateway/upstreams/{UPSTREAM_ID}",
                headers=admin_hdrs,
                json_body={"min_request_interval_ms": 0},
            )
            assert st_patch == 200, raw_patch
            assert json.loads(raw_patch)["upstream"]["min_request_interval_ms"] == 0

            st3, _, b3 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alice_tok),
                json_body=_chat_payload(content="call-3-after-patch"),
            )
            st4, _, b4 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alice_tok),
                json_body=_chat_payload(content="call-4-rapid-ok"),
            )
            assert st3 == 200, b3
            assert st4 == 200, b4
            assert _queue_snapshot()["active_slots"] == 0
            assert _queue_snapshot()["queued_waiters"] == 0

        asyncio.run(scenario())


def test_cooldown_burst_guard_via_project_policy(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """Project-policy min_request_interval_ms enforces cooldown even when upstream interval is 0."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(delay_seconds=0.0)
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)
        alpha_tok, _ = _seed_gateway_user("dev_alpha", project_id=PROJECT_ALPHA)
        beta_tok, _ = _seed_gateway_user("dev_beta", project_id=PROJECT_BETA)

        async def scenario() -> None:
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=2,
                max_concurrent_per_user=2,
                max_queued_per_user=2,
                min_request_interval_ms=0,
            )

            # Enforce 800ms cooldown on PROJECT_ALPHA only.
            st_pol, _, b_pol = await _invoke_asgi(
                app,
                "PUT",
                f"/admin/gateway/project-policies/{PROJECT_ALPHA}",
                headers=admin_hdrs,
                json_body={
                    "allow_all_models": True,
                    "max_concurrent_requests": 4,
                    "min_request_interval_ms": 800,
                },
            )
            assert st_pol == 200, b_pol

            # Rapid calls in PROJECT_ALPHA -> 2nd gets 429 request_cooldown_exceeded.
            st1, _, _ = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alpha_tok),
                json_body=_chat_payload(),
            )
            assert st1 == 200

            st2, hdrs2, b2 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alpha_tok),
                json_body=_chat_payload(),
            )
            assert st2 == 429, b2
            assert json.loads(b2)["error"]["code"] == "request_cooldown_exceeded"
            assert "retry-after" in hdrs2

            # Rapid calls in PROJECT_BETA (no cooldown) -> both succeed.
            sb1, _, _ = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(beta_tok),
                json_body=_chat_payload(),
            )
            sb2, _, _ = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(beta_tok),
                json_body=_chat_payload(),
            )
            assert sb1 == 200
            assert sb2 == 200

            # Updating project policy cooldown to 0 immediately re-allows rapid calls.
            st_pol2, _, _ = await _invoke_asgi(
                app,
                "PUT",
                f"/admin/gateway/project-policies/{PROJECT_ALPHA}",
                headers=admin_hdrs,
                json_body={
                    "allow_all_models": True,
                    "max_concurrent_requests": 4,
                    "min_request_interval_ms": 0,
                },
            )
            assert st_pol2 == 200

            st3, _, b3 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alpha_tok),
                json_body=_chat_payload(),
            )
            assert st3 == 200, b3

        asyncio.run(scenario())


# ===========================================================================
# 4. Live Cancel of Queued & Streaming Requests + PM Scoping & 403
# ===========================================================================


def test_admin_cancel_single_queued_and_streaming_sessions(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """Admin cancels a queued session and an active SSE stream cleanly, releasing all slots + logging audit."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(
            chunk_delay_seconds=0.25,
            stream_chunks=("chunk-1 ", "chunk-2 ", "chunk-3 ", "chunk-4 ", "chunk-5 ", "chunk-6 "),
        )
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)
        alice_tok, _ = _seed_gateway_user("alice", project_id=PROJECT_ALPHA)

        async def scenario() -> None:
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=1,
                max_concurrent_per_user=1,
                max_queued_per_user=2,
            )

            sent_stream: List[Dict[str, Any]] = []
            stream_task = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(stream=True),
                    sent=sent_stream,
                )
            )
            await _wait_until(
                lambda: any(m.get("type") == "http.response.start" for m in sent_stream)
            )

            queued_task = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(stream=False, content="queued-req"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_queued"] == 1
            )

            # Inspect live sessions to obtain both request_ids.
            st_ls, _, raw_ls = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
            )
            assert st_ls == 200
            ls_data = json.loads(raw_ls)
            running_sess = next(s for s in ls_data["sessions"] if s["state"] == "running")
            queued_sess = next(s for s in ls_data["sessions"] if s["state"] == "queued")
            assert running_sess["stream"] is True
            assert queued_sess["stream"] is False

            # Step 1: Cancel the queued session.
            st_cq, _, raw_cq = await _invoke_asgi(
                app,
                "POST",
                f"/admin/gateway/live-sessions/{queued_sess['request_id']}/cancel",
                headers=admin_hdrs,
            )
            assert st_cq == 200, raw_cq
            cq_body = json.loads(raw_cq)
            assert cq_body["cancelled"] is True
            assert cq_body["request_id"] == queued_sess["request_id"]

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(queued_task, timeout=2.0)

            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_queued"] == 0
            )
            assert live_sessions.snapshot()["summary"]["total_active"] == 1

            # Step 2: Cancel the active streaming session.
            st_cr, _, raw_cr = await _invoke_asgi(
                app,
                "POST",
                f"/admin/gateway/live-sessions/{running_sess['request_id']}/cancel",
                headers=admin_hdrs,
            )
            assert st_cr == 200, raw_cr
            cr_body = json.loads(raw_cr)
            assert cr_body["cancelled"] is True
            assert cr_body["request_id"] == running_sess["request_id"]

            # Streaming task aborts cleanly via CancelledError or early stream break without [DONE].
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(stream_task, timeout=3.0)

            stream_body = b"".join(
                m.get("body") or b""
                for m in sent_stream
                if m.get("type") == "http.response.body"
            )
            assert b"[DONE]" not in stream_body

            # Slots and live-sessions must be completely clean (0 active, 0 queued).
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_in_flight"] == 0
            )
            st_after, _, raw_after = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
            )
            assert st_after == 200
            after_data = json.loads(raw_after)
            assert after_data["summary"]["total_active"] == 0
            assert after_data["summary"]["total_queued"] == 0
            assert after_data["sessions"] == []

            qsnap = _queue_snapshot()
            assert qsnap["active_slots"] == 0
            assert qsnap["queued_waiters"] == 0

            # Audit logs record admin cancel actions and gateway cancelled rows.
            auth_audit = fetchall(
                "SELECT event_type, actor_username, target_username, status, details "
                "FROM auth_audit_logs WHERE event_type = 'gateway_session_cancelled'"
            )
            assert len(auth_audit) == 2
            logged_rids = {
                json.loads(r["details"]).get("request_id") for r in auth_audit
            }
            assert logged_rids == {
                queued_sess["request_id"],
                running_sess["request_id"],
            }

            gw_audit = fetchall(
                "SELECT trace_id, status, http_status FROM gateway_audit_logs "
                "WHERE status = 'cancelled'"
            )
            assert len(gw_audit) >= 2
            assert all(r["http_status"] == 499 for r in gw_audit)

            # Negative check: cancelling non-existent request_id returns 404.
            st_404, _, _ = await _invoke_asgi(
                app,
                "POST",
                "/admin/gateway/live-sessions/tr_nonexistent_id/cancel",
                headers=admin_hdrs,
            )
            assert st_404 == 404

            # Subsequent call succeeds (zero leaked slots).
            mock.chunk_delay_seconds = 0.0
            st_ok, _, b_ok = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(alice_tok),
                json_body=_chat_payload(stream=False),
            )
            assert st_ok == 200, b_ok

        asyncio.run(scenario())


def test_admin_cancel_user_sessions_releases_slots_without_affecting_other_users(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """POST /admin/gateway/live-sessions/user/{username}/cancel aborts all of User A's calls only."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(delay_seconds=0.7)
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)
        alice_tok, _ = _seed_gateway_user("alice", project_id=PROJECT_ALPHA)
        bob_tok, _ = _seed_gateway_user("bob", project_id=PROJECT_ALPHA)

        async def scenario() -> None:
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=2,
                max_concurrent_per_user=1,
                max_queued_per_user=2,
            )

            a1 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(content="alice-running"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_active"] == 1
            )

            a2 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(alice_tok),
                    json_body=_chat_payload(content="alice-queued"),
                )
            )
            b1 = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(bob_tok),
                    json_body=_chat_payload(content="bob-running"),
                )
            )
            await _wait_until(
                lambda: (
                    live_sessions.snapshot()["summary"]["total_active"] == 2
                    and live_sessions.snapshot()["summary"]["total_queued"] == 1
                )
            )

            # Cancel all of alice's live sessions.
            st_cu, _, raw_cu = await _invoke_asgi(
                app,
                "POST",
                "/admin/gateway/live-sessions/user/alice/cancel",
                headers=admin_hdrs,
            )
            assert st_cu == 200, raw_cu
            cu_body = json.loads(raw_cu)
            assert cu_body["username"] == "alice"
            assert cu_body["cancelled_count"] == 2

            for t in (a1, a2):
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(t, timeout=2.0)

            # Bob's request must still complete cleanly with HTTP 200!
            r_bob = await asyncio.wait_for(b1, timeout=4.0)
            assert r_bob[0] == 200, r_bob[2]

            # Queue & live sessions completely empty afterward.
            assert _queue_snapshot()["active_slots"] == 0
            assert _queue_snapshot()["queued_waiters"] == 0
            final_ls = live_sessions.snapshot()
            assert final_ls["summary"]["total_active"] == 0
            assert final_ls["summary"]["total_queued"] == 0

            # Audit log recorded the bulk user cancel.
            audit_rows = fetchall(
                "SELECT actor_username, target_username, status, details "
                "FROM auth_audit_logs WHERE event_type = 'gateway_user_sessions_cancelled'"
            )
            assert len(audit_rows) == 1
            assert audit_rows[0]["target_username"] == "alice"
            assert json.loads(audit_rows[0]["details"])["cancelled_count"] == 2

        asyncio.run(scenario())


def test_pm_live_sessions_scoping_zero_leakage_and_cross_project_cancel_403(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """PM sees ONLY allowed_projects sessions/spam counts and gets 403 cancelling foreign project."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(delay_seconds=0.8)
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)

        pm_alpha = seed_account(
            "pm_alpha",
            role_preset="pm",
            allowed_projects=[PROJECT_ALPHA],
            primary_project_id=PROJECT_ALPHA,
        )
        pm_hdrs = _bearer(pm_alpha["token"])

        dev_alpha_tok, dev_alpha_info = _seed_gateway_user(
            "dev_alpha", project_id=PROJECT_ALPHA
        )
        dev_beta_tok, _ = _seed_gateway_user("dev_beta", project_id=PROJECT_BETA)

        async def scenario() -> None:
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=2,
                max_concurrent_per_user=1,
                max_queued_per_user=0,  # 2nd concurrent call immediately triggers spam rejection
            )

            # Start slow session in PROJECT_BETA and trigger a spam rejection in PROJECT_BETA.
            beta_task = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(dev_beta_tok),
                    json_body=_chat_payload(content="beta-slow"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_active"] == 1
            )

            st_beta_spam, _, _ = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(dev_beta_tok),
                json_body=_chat_payload(content="beta-spam"),
            )
            assert st_beta_spam == 429

            # Start slow session in PROJECT_ALPHA.
            alpha_task = asyncio.create_task(
                _invoke_asgi(
                    app,
                    "POST",
                    "/v1/chat/completions",
                    headers=_bearer(dev_alpha_tok),
                    json_body=_chat_payload(content="alpha-slow"),
                )
            )
            await _wait_until(
                lambda: live_sessions.snapshot()["summary"]["total_active"] == 2
            )

            # Admin sees BOTH projects and beta's spam count.
            st_adm, _, raw_adm = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=admin_hdrs,
            )
            assert st_adm == 200
            adm_snap = json.loads(raw_adm)
            assert adm_snap["summary"]["total_active"] == 2
            assert adm_snap["summary"]["total_spam_rejected"] == 1
            alpha_rid = next(
                s["request_id"]
                for s in adm_snap["sessions"]
                if s["project_id"] == PROJECT_ALPHA
            )
            beta_rid = next(
                s["request_id"]
                for s in adm_snap["sessions"]
                if s["project_id"] == PROJECT_BETA
            )

            # PM calls GET /pm/team/live-sessions -> ZERO leakage of PROJECT_BETA or spam counts!
            st_pm, _, raw_pm = await _invoke_asgi(
                app,
                "GET",
                "/pm/team/live-sessions",
                headers=pm_hdrs,
            )
            assert st_pm == 200, raw_pm
            pm_snap = json.loads(raw_pm)
            assert pm_snap["summary"]["total_active"] == 1
            assert pm_snap["summary"]["total_queued"] == 0
            assert pm_snap["summary"]["total_in_flight"] == 1
            assert pm_snap["summary"]["active_users"] == 1
            assert pm_snap["summary"]["total_spam_rejected"] == 0
            assert [s["request_id"] for s in pm_snap["sessions"]] == [alpha_rid]
            assert [u["username"] for u in pm_snap["per_user"]] == ["dev_alpha"]
            assert "dev_beta" not in raw_pm.decode("utf-8")
            assert PROJECT_BETA not in raw_pm.decode("utf-8")
            for up in pm_snap["upstreams"]:
                assert "dev_beta" not in up.get("active_by_user", {})
                assert "dev_beta" not in up.get("queued_by_user", {})
                assert up.get("spam_rejected_total") == 0

            # PM explicitly requesting foreign project_id gets 403 (zero leakage).
            st_pm_q, _, body_pm_q = await _invoke_asgi(
                app,
                "GET",
                "/pm/team/live-sessions",
                headers=pm_hdrs,
                query=f"project_id={PROJECT_BETA}",
            )
            assert st_pm_q == 403, body_pm_q
            assert "dev_beta" not in body_pm_q.decode("utf-8")

            # PM attempting to cancel PROJECT_BETA session gets HTTP 403!
            st_forbid, hdrs_forbid, body_forbid = await _invoke_asgi(
                app,
                "POST",
                f"/pm/team/live-sessions/{beta_rid}/cancel",
                headers=pm_hdrs,
            )
            assert st_forbid == 403, body_forbid
            assert hdrs_forbid.get("x-error-code") == "pm_cross_project_denied"
            assert not beta_task.done(), "Forbidden PM cancel aborted foreign project session!"

            # PM cannot access admin-only live-sessions endpoints (403).
            st_pm_adm, _, _ = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/live-sessions",
                headers=pm_hdrs,
            )
            assert st_pm_adm == 403

            # Developer cannot access /pm/team/live-sessions (403).
            st_dev_pm, _, _ = await _invoke_asgi(
                app,
                "GET",
                "/pm/team/live-sessions",
                headers=_bearer(dev_alpha_info["token"]),
            )
            assert st_dev_pm == 403

            # PM CAN cancel PROJECT_ALPHA's session -> HTTP 200 + audit log!
            st_pm_ok, _, raw_pm_ok = await _invoke_asgi(
                app,
                "POST",
                f"/pm/team/live-sessions/{alpha_rid}/cancel",
                headers=pm_hdrs,
            )
            assert st_pm_ok == 200, raw_pm_ok
            pm_ok_body = json.loads(raw_pm_ok)
            assert pm_ok_body["cancelled"] is True
            assert pm_ok_body["request_id"] == alpha_rid

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(alpha_task, timeout=2.0)

            # Foreign project session completes cleanly with HTTP 200.
            r_beta = await asyncio.wait_for(beta_task, timeout=4.0)
            assert r_beta[0] == 200, r_beta[2]

            # Audit log records PM cancel event.
            pm_audit = fetchall(
                "SELECT actor_username, target_username, status, details "
                "FROM auth_audit_logs WHERE event_type = 'pm_gateway_session_cancelled'"
            )
            assert len(pm_audit) == 1
            assert pm_audit[0]["actor_username"] == "pm_alpha"
            assert pm_audit[0]["target_username"] == "dev_alpha"
            assert json.loads(pm_audit[0]["details"])["request_id"] == alpha_rid

            # Zero leaked slots.
            assert _queue_snapshot()["active_slots"] == 0
            assert _queue_snapshot()["queued_waiters"] == 0
            assert live_sessions.snapshot()["summary"]["total_in_flight"] == 0

        asyncio.run(scenario())


# ===========================================================================
# 5. 3-Tier Configurable Limits & PM Ceiling Enforcement
# ===========================================================================


def test_three_tier_configurable_limits_and_runtime_precedence(
    tmp_path, monkeypatch, mock_upstream_factory
):
    """Admin configures global, upstream, and project policy limits; strictest tier governs runtime."""
    with _isolated_ges_app(monkeypatch, tmp_path) as (app, _):
        mock = mock_upstream_factory(delay_seconds=0.0)
        admin_tok = _seed_rotated_admin_token()
        admin_hdrs = _bearer(admin_tok)
        user_tok, _ = _seed_gateway_user("tiered_dev", project_id=PROJECT_ALPHA)

        async def scenario() -> None:
            # Tier 1: Global settings via PUT /admin/gateway/settings.
            st_g, _, raw_g = await _invoke_asgi(
                app,
                "PUT",
                "/admin/gateway/settings",
                headers=admin_hdrs,
                json_body={
                    "default_max_concurrent_per_user": 3,
                    "default_max_queued_per_user": 4,
                    "default_min_request_interval_ms": 200,
                },
            )
            assert st_g == 200, raw_g
            g_settings = json.loads(raw_g)["settings"]
            assert g_settings["default_max_concurrent_per_user"] == 3
            assert g_settings["default_max_queued_per_user"] == 4
            assert g_settings["default_min_request_interval_ms"] == 200

            # GET /admin/gateway/settings persists and returns exact values.
            st_get, _, raw_get = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/settings",
                headers=admin_hdrs,
            )
            assert st_get == 200
            got = json.loads(raw_get)["settings"]
            assert got["default_max_concurrent_per_user"] == 3
            assert got["default_max_queued_per_user"] == 4
            assert got["default_min_request_interval_ms"] == 200

            # Negative validation on global settings bounds.
            for bad_payload in (
                {"default_max_concurrent_per_user": 0},
                {"default_max_queued_per_user": -1},
                {"default_min_request_interval_ms": 99999},
            ):
                st_bad, _, _ = await _invoke_asgi(
                    app,
                    "PUT",
                    "/admin/gateway/settings",
                    headers=admin_hdrs,
                    json_body=bad_payload,
                )
                assert st_bad == 400, f"Expected 400 for {bad_payload!r}, got {st_bad}"

            # Tier 2: Upstream settings via POST /admin/gateway/upstreams.
            await _setup_upstream_and_model(
                app,
                admin_hdrs,
                mock.base_url,
                max_concurrent_requests=4,
                max_concurrent_per_user=2,
                max_queued_per_user=3,
                min_request_interval_ms=100,
            )
            st_qs, _, raw_qs = await _invoke_asgi(
                app,
                "GET",
                "/admin/gateway/queue-status",
                headers=admin_hdrs,
            )
            assert st_qs == 200
            q_entry = next(
                q for q in json.loads(raw_qs)["queues"] if q["upstream_id"] == UPSTREAM_ID
            )
            assert q_entry["max_concurrent_requests"] == 4
            assert q_entry["max_concurrent_per_user"] == 2
            assert q_entry["max_queued_per_user"] == 3
            assert q_entry["min_request_interval_ms"] == 100

            # Tier 3: Project policy ceilings via PUT /admin/gateway/project-policies/{id}.
            st_pp, _, raw_pp = await _invoke_asgi(
                app,
                "PUT",
                f"/admin/gateway/project-policies/{PROJECT_ALPHA}",
                headers=admin_hdrs,
                json_body={
                    "allow_all_models": True,
                    "max_concurrent_requests": 4,
                    "max_concurrent_per_user": 2,
                    "max_queued_per_user": 2,
                    "min_request_interval_ms": 300,
                },
            )
            assert st_pp == 200, raw_pp
            pol = json.loads(raw_pp)["policy"]
            assert pol["max_concurrent_per_user"] == 2
            assert pol["max_queued_per_user"] == 2
            assert pol["min_request_interval_ms"] == 300

            # Verify effective 3-tier + user-tier resolution precedence.
            settings_obj = get_gateway_settings()
            up_row = upstream_pool.registry.get(UPSTREAM_ID)
            assert up_row is not None

            def _resolve_for(user_policy: Dict[str, Any]) -> Dict[str, int]:
                ident = GatewayIdentity(
                    username="tiered_dev",
                    role="collaborator",
                    persona="developer",
                    project_id=PROJECT_ALPHA,
                    key_id="k1",
                    key_alias="ka",
                    key_type="gateway_key",
                    user_policy=user_policy,
                    project_policy=pol,
                )
                return _resolve_user_queue_limits(ident, up_row, settings_obj)

            # No user override -> min(3,2,2)=2, min(4,3,2)=2, max(200,100,300)=300.
            assert _resolve_for({}) == {
                "max_concurrent_per_user": 2,
                "max_queued_per_user": 2,
                "min_request_interval_ms": 300,
            }
            # Stricter user overrides tighten further.
            assert _resolve_for(
                {
                    "max_concurrent_requests": 1,
                    "max_queued_requests": 1,
                    "min_request_interval_ms": 500,
                }
            ) == {
                "max_concurrent_per_user": 1,
                "max_queued_per_user": 1,
                "min_request_interval_ms": 500,
            }
            # Looser user overrides cannot exceed project/upstream/global ceilings.
            assert _resolve_for(
                {
                    "max_concurrent_requests": 8,
                    "max_queued_requests": 10,
                    "min_request_interval_ms": 0,
                }
            ) == {
                "max_concurrent_per_user": 2,
                "max_queued_per_user": 2,
                "min_request_interval_ms": 300,
            }

            # Global default stricter than project/upstream takes effect immediately at runtime!
            st_g2, _, _ = await _invoke_asgi(
                app,
                "PUT",
                "/admin/gateway/settings",
                headers=admin_hdrs,
                json_body={"default_min_request_interval_ms": 900},
            )
            assert st_g2 == 200

            st_c1, _, _ = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(user_tok),
                json_body=_chat_payload(),
            )
            assert st_c1 == 200
            st_c2, _, b_c2 = await _invoke_asgi(
                app,
                "POST",
                "/v1/chat/completions",
                headers=_bearer(user_tok),
                json_body=_chat_payload(),
            )
            assert st_c2 == 429, b_c2
            assert json.loads(b_c2)["error"]["code"] == "request_cooldown_exceeded"

        asyncio.run(scenario())


def test_pm_ceiling_enforcement_on_user_create_and_patch(tmp_path, monkeypatch):
    """PM creating/patching users above project ceiling or below cooldown floor gets 403 quota_exceeds_project_ceiling."""
    for key in _ANTI_SPAM_ENV_VARS:
        monkeypatch.delenv(key, raising=False)
    live_sessions.reset()

    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        seed_account("admin", role_preset="admin", rotate_seed=False)
        admin_sess = login_session(client, "admin")
        rotate_admin_token(client, admin_sess)
        admin_hdrs = _bearer(admin_sess)

        # Admin configures project ceilings & cooldown floor on proj-alpha.
        pol_resp = client.put(
            f"/admin/gateway/project-policies/{PROJECT_ALPHA}",
            headers=admin_hdrs,
            json={
                "allow_all_models": True,
                "max_concurrent_requests": 4,
                "max_concurrent_per_user": 2,
                "max_queued_per_user": 3,
                "min_request_interval_ms": 500,
            },
        )
        assert pol_resp.status_code == 200, pol_resp.text

        # Seed PM scoped strictly to proj-alpha.
        seed_account(
            "pm_alpha",
            role_preset="pm",
            allowed_projects=[PROJECT_ALPHA],
            primary_project_id=PROJECT_ALPHA,
        )
        pm_sess = login_session(client, "pm_alpha")
        pm_hdrs = _bearer(pm_sess)

        # PM presets endpoint surfaces project ceiling summary.
        presets_resp = client.get(
            f"/pm/team/presets?project_id={PROJECT_ALPHA}",
            headers=pm_hdrs,
        )
        assert presets_resp.status_code == 200, presets_resp.text
        proj_summary = presets_resp.json()["project_policy"]
        assert proj_summary["max_concurrent_per_user"] == 2
        assert proj_summary["max_queued_per_user"] == 3
        assert proj_summary["min_request_interval_ms"] == 500

        base_create = {
            "password": "Password!1234",
            "role_preset": "developer",
            "allowed_projects": [PROJECT_ALPHA],
        }

        # --- PM POST /pm/team/users violations -> 403 quota_exceeds_project_ceiling ---
        r_over_conc = client.post(
            "/pm/team/users",
            headers=pm_hdrs,
            json={**base_create, "username": "dev_over_conc", "max_concurrent_requests": 3},
        )
        assert r_over_conc.status_code == 403, r_over_conc.text
        assert r_over_conc.headers.get("x-error-code") == "quota_exceeds_project_ceiling"
        assert "quota_exceeds_project_ceiling" in r_over_conc.json()["detail"]

        r_over_queue = client.post(
            "/pm/team/users",
            headers=pm_hdrs,
            json={**base_create, "username": "dev_over_queue", "max_queued_requests": 4},
        )
        assert r_over_queue.status_code == 403, r_over_queue.text
        assert r_over_queue.headers.get("x-error-code") == "quota_exceeds_project_ceiling"
        assert "quota_exceeds_project_ceiling" in r_over_queue.json()["detail"]

        r_under_cool = client.post(
            "/pm/team/users",
            headers=pm_hdrs,
            json={**base_create, "username": "dev_under_cool", "min_request_interval_ms": 200},
        )
        assert r_under_cool.status_code == 403, r_under_cool.text
        assert r_under_cool.headers.get("x-error-code") == "quota_exceeds_project_ceiling"
        assert "quota_exceeds_project_ceiling" in r_under_cool.json()["detail"]

        # Explicit null bypass attempt rejected with 400 quota_bypass_attempt.
        r_null_bypass = client.post(
            "/pm/team/users",
            headers=pm_hdrs,
            json={**base_create, "username": "dev_null_bypass", "min_request_interval_ms": None},
        )
        assert r_null_bypass.status_code == 400, r_null_bypass.text
        assert r_null_bypass.headers.get("x-error-code") == "quota_bypass_attempt"

        # --- PM POST /pm/team/users valid within ceiling -> 201 ---
        r_ok = client.post(
            "/pm/team/users",
            headers=pm_hdrs,
            json={
                **base_create,
                "username": "dev_valid_limits",
                "max_concurrent_requests": 2,
                "max_queued_requests": 2,
                "min_request_interval_ms": 600,
            },
        )
        assert r_ok.status_code == 201, r_ok.text
        pol_created = r_ok.json()["user"]["llm_policy"]
        assert pol_created["max_concurrent_requests"] == 2
        assert pol_created["max_queued_requests"] == 2
        assert pol_created["min_request_interval_ms"] == 600

        # Omitted anti-spam fields inherit project ceiling / floor cleanly.
        r_inherit = client.post(
            "/pm/team/users",
            headers=pm_hdrs,
            json={**base_create, "username": "dev_inherit"},
        )
        assert r_inherit.status_code == 201, r_inherit.text
        pol_inh = r_inherit.json()["user"]["llm_policy"]
        assert pol_inh["max_concurrent_requests"] == 2
        assert pol_inh["max_queued_requests"] == 3
        assert pol_inh["min_request_interval_ms"] == 500

        # --- PM PATCH /pm/team/users/{username} violations -> 403 quota_exceeds_project_ceiling ---
        p_over_conc = client.patch(
            "/pm/team/users/dev_valid_limits",
            headers=pm_hdrs,
            json={"max_concurrent_requests": 3},
        )
        assert p_over_conc.status_code == 403, p_over_conc.text
        assert p_over_conc.headers.get("x-error-code") == "quota_exceeds_project_ceiling"
        assert "quota_exceeds_project_ceiling" in p_over_conc.json()["detail"]

        p_over_queue = client.patch(
            "/pm/team/users/dev_valid_limits",
            headers=pm_hdrs,
            json={"max_queued_requests": 5},
        )
        assert p_over_queue.status_code == 403, p_over_queue.text
        assert p_over_queue.headers.get("x-error-code") == "quota_exceeds_project_ceiling"
        assert "quota_exceeds_project_ceiling" in p_over_queue.json()["detail"]

        p_under_cool = client.patch(
            "/pm/team/users/dev_valid_limits",
            headers=pm_hdrs,
            json={"min_request_interval_ms": 100},
        )
        assert p_under_cool.status_code == 403, p_under_cool.text
        assert p_under_cool.headers.get("x-error-code") == "quota_exceeds_project_ceiling"
        assert "quota_exceeds_project_ceiling" in p_under_cool.json()["detail"]

        p_null_bypass = client.patch(
            "/pm/team/users/dev_valid_limits",
            headers=pm_hdrs,
            json={"max_queued_requests": None},
        )
        assert p_null_bypass.status_code == 400, p_null_bypass.text
        assert p_null_bypass.headers.get("x-error-code") == "quota_bypass_attempt"

        # --- PM PATCH /pm/team/users/{username} valid within ceiling -> 200 ---
        p_ok = client.patch(
            "/pm/team/users/dev_valid_limits",
            headers=pm_hdrs,
            json={
                "max_concurrent_requests": 1,
                "max_queued_requests": 1,
                "min_request_interval_ms": 750,
            },
        )
        assert p_ok.status_code == 200, p_ok.text
        pol_patched = p_ok.json()["user"]["llm_policy"]
        assert pol_patched["max_concurrent_requests"] == 1
        assert pol_patched["max_queued_requests"] == 1
        assert pol_patched["min_request_interval_ms"] == 750

        # Admin out-of-range validation still rejects invalid bounds with 400.
        p_admin_bad = client.patch(
            "/pm/team/users/dev_valid_limits",
            headers=admin_hdrs,
            json={"max_concurrent_requests": 99},
        )
        assert p_admin_bad.status_code == 400, p_admin_bad.text
