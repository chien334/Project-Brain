"""GES-42 Stage 4 gateway proxy tests (INV-08, INV-09, spec §3.2).

Covers:
- INV-08 Pure-ASGI /v1/* auth isolation, model alias zero-leakage, JSON/SSE
  chat completions with tools + reasoning_content passthrough, embeddings,
  /v1/responses 501, request/response header anti-spoofing, project binding,
  and internal ``provider='gateway'`` runtime-settings dispatch.
- INV-09 FairConcurrencyQueue round-robin fairness / full / timeout, offboarding
  ``active_streams.cancel_user()`` mid-stream cancellation with zero leaked
  queue slots, RPM/TPM/user-daily/project-daily HTTP 429 quotas with
  Retry-After, and accurate ``gateway_usage_daily`` accounting.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from ges_helpers import login_session, make_ges_client, seed_account
from ges_mock_upstream import MockLMStudioServer
from projectbrain.ai import runtime_settings
from projectbrain.core.db import db
from projectbrain.gateway import oauth_service, quota, upstream_pool
from projectbrain.gateway.db_tx import fetchone
from projectbrain.gateway.offboarding import active_streams
from projectbrain.gateway.upstream_pool import (
    FairConcurrencyQueue,
    QueueFullError,
    QueueTimeoutError,
)
from projectbrain.server.routes import gateway_v1

PROJECT_ID = "proj-ges"
UPSTREAM_ID = "mock-lmstudio"
CHAT_ALIAS = "ges-coder-fast"
EMBED_ALIAS = "ges-embed-local"
RAW_CHAT_MODEL = "qwen3-coder-30b-a3b-mlx"
RAW_EMBED_MODEL = "nomic-embed-text-v1.5"

_TOOL_SPEC: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}


# ---------------------------------------------------------------------------
# Fixtures and shared helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_upstream_factory():
    """Start one or more in-process MockLMStudioServer instances and stop all on teardown."""
    servers: List[MockLMStudioServer] = []

    def _start(**kwargs: Any) -> MockLMStudioServer:
        server = MockLMStudioServer(**kwargs)
        server.start()
        servers.append(server)
        return server

    yield _start
    for server in servers:
        with contextlib.suppress(Exception):
            server.stop()


def _now() -> int:
    return int(time.time())


def _auth_headers(token: str, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if extra:
        headers.update(extra)
    return headers


def _chat_payload(
    alias: str,
    *,
    stream: bool = False,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "model": alias,
        "messages": [{"role": "user", "content": "Hello from the gateway test."}],
    }
    if stream:
        payload["stream"] = True
    if extra:
        payload.update(extra)
    return payload


def _seed_upstream(
    upstream_id: str,
    base_url: str,
    *,
    max_concurrent_requests: int = 2,
    max_queue_size: int = 20,
    queue_timeout_seconds: float = 60,
    request_timeout_seconds: float = 30,
    priority: int = 10,
    is_enabled: int = 1,
    api_key_enc: Optional[str] = None,
) -> None:
    now = _now()
    db.execute(
        """
        INSERT INTO gateway_upstreams (
            upstream_id, display_name, provider_type, base_url, api_key_enc,
            max_concurrent_requests, max_queue_size, queue_timeout_seconds,
            request_timeout_seconds, is_enabled, priority, health_status,
            last_probe_at, last_probe_error, created_at, updated_at
        ) VALUES (?, ?, 'lmstudio', ?, ?, ?, ?, ?, ?, ?, ?, 'healthy', NULL, NULL, ?, ?)
        ON CONFLICT(upstream_id) DO UPDATE SET
            display_name = excluded.display_name,
            provider_type = excluded.provider_type,
            base_url = excluded.base_url,
            api_key_enc = excluded.api_key_enc,
            max_concurrent_requests = excluded.max_concurrent_requests,
            max_queue_size = excluded.max_queue_size,
            queue_timeout_seconds = excluded.queue_timeout_seconds,
            request_timeout_seconds = excluded.request_timeout_seconds,
            is_enabled = excluded.is_enabled,
            priority = excluded.priority,
            updated_at = excluded.updated_at
        """,
        (
            upstream_id,
            f"{upstream_id} test upstream",
            base_url,
            api_key_enc,
            max_concurrent_requests,
            max_queue_size,
            queue_timeout_seconds,
            request_timeout_seconds,
            is_enabled,
            priority,
            now,
            now,
        ),
    )
    db.commit()
    upstream_pool.registry.reload_from_db()


def _seed_model(
    alias_id: str,
    upstream_id: str,
    upstream_model_name: str,
    *,
    model_type: str = "chat",
    display_name: Optional[str] = None,
    family: str = "qwen3",
    context_length: int = 32768,
    max_input_tokens: int = 8192,
    supports_tools: int = 1,
    supports_vision: int = 0,
    min_role_tier: str = "trainee",
    is_enabled: int = 1,
) -> None:
    now = _now()
    db.execute(
        """
        INSERT INTO gateway_models (
            alias_id, display_name, family, upstream_id, upstream_model_name,
            model_type, context_length, max_input_tokens, supports_tools,
            supports_vision, min_role_tier, is_enabled, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(alias_id) DO UPDATE SET
            display_name = excluded.display_name,
            family = excluded.family,
            upstream_id = excluded.upstream_id,
            upstream_model_name = excluded.upstream_model_name,
            model_type = excluded.model_type,
            context_length = excluded.context_length,
            max_input_tokens = excluded.max_input_tokens,
            supports_tools = excluded.supports_tools,
            supports_vision = excluded.supports_vision,
            min_role_tier = excluded.min_role_tier,
            is_enabled = excluded.is_enabled,
            updated_at = excluded.updated_at
        """,
        (
            alias_id,
            display_name or alias_id.replace("-", " ").title(),
            family,
            upstream_id,
            upstream_model_name,
            model_type,
            context_length,
            max_input_tokens,
            supports_tools,
            supports_vision,
            min_role_tier,
            is_enabled,
            now,
            now,
        ),
    )
    db.commit()


def _seed_project_policy(
    project_id: str,
    *,
    allow_all_models: int = 1,
    allowed_models: Optional[List[str]] = None,
    max_rpm_limit: Optional[int] = None,
    max_tpm_limit: Optional[int] = None,
    max_daily_token_limit: Optional[int] = None,
    project_daily_token_limit: Optional[int] = None,
    max_concurrent_requests: int = 2,
    block_secrets: int = 0,
    custom_dlp_patterns_json: str = "[]",
) -> None:
    now = _now()
    allowed_json = json.dumps(list(allowed_models)) if allowed_models is not None else "[]"
    db.execute(
        """
        INSERT INTO project_policies (
            project_id, display_name, allow_all_models, allowed_models_json,
            max_rpm_limit, max_tpm_limit, max_daily_token_limit, project_daily_token_limit,
            max_concurrent_requests, max_key_ttl_days, block_secrets, block_db_passwords,
            block_jwt_tokens, custom_dlp_patterns_json, updated_by, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 30, ?, 0, 0, ?, 'tests', ?, ?)
        ON CONFLICT(project_id) DO UPDATE SET
            display_name = excluded.display_name,
            allow_all_models = excluded.allow_all_models,
            allowed_models_json = excluded.allowed_models_json,
            max_rpm_limit = excluded.max_rpm_limit,
            max_tpm_limit = excluded.max_tpm_limit,
            max_daily_token_limit = excluded.max_daily_token_limit,
            project_daily_token_limit = excluded.project_daily_token_limit,
            max_concurrent_requests = excluded.max_concurrent_requests,
            block_secrets = excluded.block_secrets,
            custom_dlp_patterns_json = excluded.custom_dlp_patterns_json,
            updated_at = excluded.updated_at
        """,
        (
            project_id,
            project_id,
            allow_all_models,
            allowed_json,
            max_rpm_limit,
            max_tpm_limit,
            max_daily_token_limit,
            project_daily_token_limit,
            max_concurrent_requests,
            block_secrets,
            custom_dlp_patterns_json,
            now,
            now,
        ),
    )
    db.commit()


def _seed_user(
    username: str = "alice",
    *,
    project_id: Optional[str] = PROJECT_ID,
    role_preset: str = "developer",
    allowed_projects: Any = "*",
    allowed_models: Optional[List[str]] = None,
    llm_enabled: Optional[bool] = None,
    rpm_limit: Optional[int] = None,
    tpm_limit: Optional[int] = None,
    daily_token_limit: Optional[int] = None,
    bind_key: bool = True,
) -> Tuple[str, Dict[str, Any]]:
    """Seed an account and issue a fresh Bearer ``pb_gw_*`` gateway key for it."""
    seed_account(
        username,
        role_preset=role_preset,
        allowed_projects=allowed_projects,
        primary_project_id=project_id,
        llm_enabled=llm_enabled,
        rpm_limit=rpm_limit,
        tpm_limit=tpm_limit,
        daily_token_limit=daily_token_limit,
        allowed_models=allowed_models,
    )
    token, key_row = oauth_service.issue_gateway_key(
        username,
        project_id=project_id if bind_key else None,
        ttl_seconds=3600,
        issued_by="tests",
    )
    return token, key_row


def _parse_sse_frames(raw_text: str) -> List[Any]:
    frames: List[Any] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            frames.append("[DONE]")
        else:
            frames.append(json.loads(payload))
    return frames


def _usage_row(username: str, project_id: str, model_alias: str) -> Optional[Dict[str, Any]]:
    return fetchone(
        "SELECT * FROM gateway_usage_daily "
        "WHERE usage_date = ? AND username = ? AND project_id = ? AND model_alias = ?",
        (quota.utc_today(), username, project_id, model_alias),
    )


def _queue_snapshot(upstream_id: str = UPSTREAM_ID) -> Dict[str, int]:
    row = upstream_pool.registry.get(upstream_id)
    assert row is not None, f"Upstream {upstream_id!r} is not registered in memory"
    queue = upstream_pool.registry.queue_for(upstream_id, row)
    return queue.snapshot()


async def _wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 3.0,
    interval: float = 0.01,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Condition was not met before timeout.")


# ---------------------------------------------------------------------------
# Direct pure-ASGI middleware harness (for concurrency/cancellation tests)
# ---------------------------------------------------------------------------


async def _fallback_asgi_app(scope: Any, receive: Any, send: Any) -> None:
    await send({"type": "http.response.start", "status": 404, "headers": []})
    await send({"type": "http.response.body", "body": b"", "more_body": False})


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
        "client": ("127.0.0.1", 51234),
        "server": ("testserver", 80),
        "root_path": "",
    }


def _make_asgi_receive(json_body: Any) -> Callable[[], Any]:
    if json_body is None:
        raw_body = b""
    elif isinstance(json_body, bytes):
        raw_body = json_body
    else:
        raw_body = json.dumps(json_body).encode("utf-8")
    delivered = False

    async def receive() -> Dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    return receive


def _make_asgi_send(sent: List[Dict[str, Any]]) -> Callable[[Dict[str, Any]], Any]:
    async def send(message: Dict[str, Any]) -> None:
        sent.append(message)

    return send


def _parse_asgi_response(sent: List[Dict[str, Any]]) -> Tuple[int, Dict[str, str], bytes]:
    start: Optional[Dict[str, Any]] = None
    for message in sent:
        if message.get("type") == "http.response.start":
            start = message
            break
    assert start is not None, "ASGI app did not send http.response.start"
    headers: Dict[str, str] = {}
    for raw_k, raw_v in start.get("headers") or ():
        headers[raw_k.decode("latin-1").lower()] = raw_v.decode("latin-1")
    body = b"".join(
        message.get("body") or b""
        for message in sent
        if message.get("type") == "http.response.body"
    )
    return int(start["status"]), headers, body


async def _invoke_middleware(
    middleware: Any,
    method: str,
    path: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Any = None,
    query: str = "",
    sent: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    sent_list = sent if sent is not None else []
    scope = _build_asgi_scope(method, path, headers, query)
    receive = _make_asgi_receive(json_body)
    send = _make_asgi_send(sent_list)
    await middleware(scope, receive, send)
    return _parse_asgi_response(sent_list)


# ===========================================================================
# INV-08: Pure-ASGI /v1/* & Auth Isolation
# ===========================================================================


def test_inv08_unauthenticated_models_returns_401_openai_envelope(tmp_path, monkeypatch):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        resp = client.get("/v1/models")
        assert resp.status_code == 401
        body = resp.json()
        assert "detail" not in body, "Gateway must return OpenAI error envelope, not REST detail."
        err = body["error"]
        assert err["code"] == "invalid_token"
        assert err["type"] == "authentication_error"
        assert isinstance(err["message"], str) and err["message"]
        assert resp.headers.get("www-authenticate") == "Bearer"
        assert resp.headers.get("cache-control") == "no-store"


def test_inv08_query_and_cookie_auth_vectors_rejected_with_401(tmp_path, monkeypatch):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        token, _ = _seed_user("alice")
        session_token = login_session(client, "alice")

        probes = [
            ("query_token", {"params": {"token": token}}),
            ("query_api_key", {"params": {"api_key": token}}),
        ]
        for label, kwargs in probes:
            resp = client.get("/v1/models", **kwargs)
            assert resp.status_code == 401, f"{label} unexpectedly returned {resp.status_code}: {resp.text}"
            body = resp.json()
            assert "detail" not in body
            assert body["error"]["code"] == "invalid_token"
            assert body["error"]["type"] == "authentication_error"

        client.cookies.set("pb_session", session_token)
        try:
            cookie_resp = client.get("/v1/models")
        finally:
            with contextlib.suppress(Exception):
                client.cookies.delete("pb_session")
        assert cookie_resp.status_code == 401, cookie_resp.text
        cookie_body = cookie_resp.json()
        assert "detail" not in cookie_body
        assert cookie_body["error"]["code"] == "invalid_token"
        assert cookie_body["error"]["type"] == "authentication_error"

        # Even a valid Bearer header must not override forbidden query auth.
        resp = client.get(
            "/v1/models",
            headers=_auth_headers(token),
            params={"token": token},
        )
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "invalid_token"

        # A valid pb_session token is also not accepted as a Bearer gateway token.
        resp = client.get(
            "/v1/models",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "invalid_token"

        # Positive control: header-only Bearer works.
        ok = client.get("/v1/models", headers=_auth_headers(token))
        assert ok.status_code == 200
        assert ok.json()["object"] == "list"


def test_inv08_auditor_and_client_tokens_forbidden_403_on_models_and_chat(tmp_path, monkeypatch):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        tokens: Dict[str, str] = {}
        for username, preset in (("auditor1", "auditor"), ("client1", "client")):
            tokens[preset], _ = _seed_user(username, role_preset=preset)

        chat_body = _chat_payload(CHAT_ALIAS)
        for preset, token in tokens.items():
            models_resp = client.get("/v1/models", headers=_auth_headers(token))
            assert models_resp.status_code == 403, (
                f"{preset} GET /v1/models expected 403, got {models_resp.status_code}: {models_resp.text}"
            )
            models_err = models_resp.json()
            assert "detail" not in models_err
            assert models_err["error"]["code"] == "llm_forbidden"
            assert models_err["error"]["type"] == "permission_error"

            chat_resp = client.post(
                "/v1/chat/completions",
                headers=_auth_headers(token),
                json=chat_body,
            )
            assert chat_resp.status_code == 403, (
                f"{preset} POST /v1/chat/completions expected 403, got {chat_resp.status_code}: {chat_resp.text}"
            )
            chat_err = chat_resp.json()
            assert "detail" not in chat_err
            assert chat_err["error"]["code"] == "llm_forbidden"
            assert chat_err["error"]["type"] == "permission_error"


def test_inv08_models_lists_only_allowed_aliases_and_raw_model_rejected(tmp_path, monkeypatch):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_upstream(UPSTREAM_ID, "http://127.0.0.1:1234/v1")
        _seed_model(
            CHAT_ALIAS,
            UPSTREAM_ID,
            RAW_CHAT_MODEL,
            display_name="GES Coder Fast",
            family="qwen3",
            context_length=32768,
            max_input_tokens=8192,
            supports_tools=1,
            supports_vision=0,
        )
        _seed_model(
            EMBED_ALIAS,
            UPSTREAM_ID,
            RAW_EMBED_MODEL,
            model_type="embedding",
            display_name="GES Embed Local",
        )
        _seed_model(
            "ges-disabled-alias",
            UPSTREAM_ID,
            "qwen3-disabled-model",
            is_enabled=0,
            display_name="Disabled Alias",
        )
        _seed_project_policy(
            PROJECT_ID,
            allow_all_models=0,
            allowed_models=[CHAT_ALIAS, EMBED_ALIAS, "ges-disabled-alias"],
        )
        token, _ = _seed_user(
            "alice",
            allowed_models=[CHAT_ALIAS, "ges-disabled-alias"],
        )

        resp = client.get("/v1/models", headers=_auth_headers(token))
        assert resp.status_code == 200
        body = resp.json()
        assert body["object"] == "list"
        ids = [item["id"] for item in body["data"]]
        assert ids == [CHAT_ALIAS]
        assert RAW_CHAT_MODEL not in ids
        assert RAW_EMBED_MODEL not in ids
        assert "ges-disabled-alias" not in ids
        assert EMBED_ALIAS not in ids
        entry = body["data"][0]
        assert entry["object"] == "model"
        assert entry["owned_by"] == "projectbrain-odc"
        assert entry["name"] == "GES Coder Fast"
        assert entry["tools"] is True
        assert entry["vision"] is False

        # Direct requests using raw upstream names, upstream IDs, URLs, or
        # disallowed aliases must be rejected with 404 model_not_found.
        rejected_models = [
            RAW_CHAT_MODEL,
            RAW_EMBED_MODEL,
            UPSTREAM_ID,
            "http://127.0.0.1:1234/v1",
            EMBED_ALIAS,
            "ges-disabled-alias",
            "does-not-exist",
        ]
        for raw_model in rejected_models:
            bad = client.post(
                "/v1/chat/completions",
                headers=_auth_headers(token),
                json={
                    "model": raw_model,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            assert bad.status_code == 404, (
                f"Raw/disallowed model {raw_model!r} expected 404, got {bad.status_code}: {bad.text}"
            )
            err_body = bad.json()
            assert "detail" not in err_body
            assert err_body["error"]["code"] == "model_not_found"
            assert err_body["error"]["type"] == "invalid_request_error"


def test_inv08_chat_completions_json_alias_rewrite_and_tools_reasoning_passthrough(
    tmp_path, monkeypatch, mock_upstream_factory
):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory(
            reasoning_content="We should call the weather tool.",
            stream_chunks=("Hello ", "from ", "LM Studio!"),
        )
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice")

        request_payload = _chat_payload(
            CHAT_ALIAS,
            extra={
                "tools": [_TOOL_SPEC],
                "tool_choice": "auto",
                "parallel_tool_calls": False,
                "response_format": {"type": "json_object"},
            },
        )
        resp = client.post(
            "/v1/chat/completions",
            headers=_auth_headers(token),
            json=request_payload,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["model"] == CHAT_ALIAS
        assert body["model"] != RAW_CHAT_MODEL
        assert RAW_CHAT_MODEL not in resp.text

        choice = body["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        message = choice["message"]
        assert message["content"] == "Hello from LM Studio!"
        assert message["reasoning_content"] == "We should call the weather tool."
        tool_calls = message["tool_calls"]
        assert isinstance(tool_calls, list) and len(tool_calls) == 1
        tc = tool_calls[0]
        assert tc["type"] == "function"
        assert tc["function"]["name"] == "get_weather"
        assert json.loads(tc["function"]["arguments"]) == {"ok": True}
        assert body["usage"]["total_tokens"] == 20

        assert mock.request_count == 1
        recorded = mock.recorded_requests[0]
        assert recorded["path"] == "/v1/chat/completions"
        upstream_json = recorded["json"]
        assert upstream_json["model"] == RAW_CHAT_MODEL
        assert upstream_json["stream"] is False
        assert upstream_json["tools"] == [_TOOL_SPEC]
        assert upstream_json["tool_choice"] == "auto"
        assert upstream_json["parallel_tool_calls"] is False
        assert upstream_json["response_format"] == {"type": "json_object"}
        assert upstream_json["messages"][0]["content"] == "Hello from the gateway test."
        assert upstream_json["user"]


def test_inv08_chat_completions_sse_headers_alias_rewrite_and_passthrough(
    tmp_path, monkeypatch, mock_upstream_factory
):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory(
            reasoning_content="Reasoning in stream.",
            stream_chunks=("Hello ", "stream ", "world!"),
        )
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice")

        request_payload = _chat_payload(
            CHAT_ALIAS,
            stream=True,
            extra={
                "tools": [_TOOL_SPEC],
                "tool_choice": "auto",
                "parallel_tool_calls": True,
                "response_format": {"type": "json_object"},
            },
        )
        resp = client.post(
            "/v1/chat/completions",
            headers=_auth_headers(token),
            json=request_payload,
        )
        assert resp.status_code == 200, resp.text

        content_type = (resp.headers.get("content-type") or "").lower()
        assert content_type.startswith("text/event-stream")
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.headers.get("x-accel-buffering") == "no"
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("x-frame-options") == "DENY"

        assert RAW_CHAT_MODEL not in resp.text
        frames = _parse_sse_frames(resp.text)
        assert frames, "SSE response contained no data frames"
        assert frames[-1] == "[DONE]"
        assert "[DONE]" in frames
        chunk_objs = [frame for frame in frames if isinstance(frame, dict)]
        assert chunk_objs, "SSE response contained no JSON chunks"
        assert all(chunk.get("model") == CHAT_ALIAS for chunk in chunk_objs)
        assert all(chunk.get("model") != RAW_CHAT_MODEL for chunk in chunk_objs)

        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        tool_deltas: List[Dict[str, Any]] = []
        finish_reasons: List[str] = []
        usage_objs: List[Dict[str, Any]] = []
        for chunk in chunk_objs:
            if isinstance(chunk.get("usage"), dict):
                usage_objs.append(chunk["usage"])
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if isinstance(delta.get("content"), str):
                    content_parts.append(delta["content"])
                if isinstance(delta.get("reasoning_content"), str):
                    reasoning_parts.append(delta["reasoning_content"])
                if delta.get("tool_calls"):
                    tool_deltas.extend(delta["tool_calls"])
                if choice.get("finish_reason") is not None:
                    finish_reasons.append(str(choice["finish_reason"]))

        assert "".join(content_parts) == "Hello stream world!"
        assert "".join(reasoning_parts) == "Reasoning in stream."
        assert tool_deltas and tool_deltas[0]["function"]["name"] == "get_weather"
        assert "tool_calls" in finish_reasons
        assert usage_objs and usage_objs[-1]["total_tokens"] == 20

        assert mock.request_count == 1
        recorded = mock.recorded_requests[0]
        upstream_json = recorded["json"]
        assert upstream_json["model"] == RAW_CHAT_MODEL
        assert upstream_json["stream"] is True
        assert upstream_json["stream_options"] == {"include_usage": True}
        assert upstream_json["tools"] == [_TOOL_SPEC]
        assert upstream_json["tool_choice"] == "auto"
        assert upstream_json["parallel_tool_calls"] is True
        assert upstream_json["response_format"] == {"type": "json_object"}
        assert recorded["headers"].get("accept") == "text/event-stream"


def test_inv08_embeddings_and_responses_501(tmp_path, monkeypatch, mock_upstream_factory):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory()
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(
            EMBED_ALIAS,
            UPSTREAM_ID,
            RAW_EMBED_MODEL,
            model_type="embedding",
            display_name="GES Embed Local",
        )
        token, _ = _seed_user("alice")

        emb_resp = client.post(
            "/v1/embeddings",
            headers=_auth_headers(token),
            json={
                "model": EMBED_ALIAS,
                "input": ["hello world", "second input"],
            },
        )
        assert emb_resp.status_code == 200, emb_resp.text
        emb_body = emb_resp.json()
        assert emb_body["model"] == EMBED_ALIAS
        assert RAW_EMBED_MODEL not in emb_resp.text
        assert emb_body["object"] == "list"
        items = emb_body["data"]
        assert len(items) == 2
        assert [item["index"] for item in items] == [0, 1]
        for item in items:
            assert item["object"] == "embedding"
            assert isinstance(item["embedding"], list) and len(item["embedding"]) == 8
            assert all(isinstance(v, (int, float)) for v in item["embedding"])
        assert emb_body["usage"]["total_tokens"] > 0

        assert mock.request_count == 1
        recorded = mock.recorded_requests[0]
        assert recorded["path"] == "/v1/embeddings"
        assert recorded["json"]["model"] == RAW_EMBED_MODEL
        assert recorded["json"]["input"] == ["hello world", "second input"]

        responses_resp = client.post(
            "/v1/responses",
            headers=_auth_headers(token),
            json={"model": CHAT_ALIAS, "input": "hello"},
        )
        assert responses_resp.status_code == 501
        body = responses_resp.json()
        assert "detail" not in body
        assert body["error"]["code"] == "not_implemented"
        assert body["error"]["type"] == "not_implemented_error"
        assert mock.request_count == 1  # /v1/responses never dispatches upstream


def test_inv08_request_spoof_headers_stripped_before_upstream(
    tmp_path, monkeypatch, mock_upstream_factory
):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory()
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice")

        spoofed = {
            "X-User-Id": "spoof-admin",
            "X-Team-Id": "spoof-team",
            "X-PB-User": "root",
            "X-LiteLLM-User-Id": "spoof-litellm-user",
            "X-PB-Project-Id": PROJECT_ID,
            "X-Forwarded-User": "spoof-forwarded",
            "X-User-Email": "spoof@example.com",
        }
        resp = client.post(
            "/v1/chat/completions",
            headers=_auth_headers(token, spoofed),
            json=_chat_payload(CHAT_ALIAS),
        )
        assert resp.status_code == 200, resp.text
        assert mock.request_count == 1
        upstream_headers = mock.recorded_requests[0]["headers"]

        for forbidden in (
            "x-user-id",
            "x-user-email",
            "x-team-id",
            "x-pb-user",
            "x-pb-project-id",
            "x-litellm-user-id",
            "x-forwarded-user",
            "cookie",
        ):
            assert forbidden not in upstream_headers, (
                f"Spoofed header {forbidden!r} reached upstream: {upstream_headers!r}"
            )
        assert upstream_headers.get("authorization") != f"Bearer {token}"
        assert "spoof-admin" not in json.dumps(upstream_headers)


def test_inv08_response_fingerprint_headers_stripped(tmp_path, monkeypatch, mock_upstream_factory):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory()
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice")

        # Non-streaming JSON response.
        json_resp = client.post(
            "/v1/chat/completions",
            headers=_auth_headers(token),
            json=_chat_payload(CHAT_ALIAS),
        )
        assert json_resp.status_code == 200, json_resp.text

        # Streaming SSE response.
        sse_resp = client.post(
            "/v1/chat/completions",
            headers=_auth_headers(token),
            json=_chat_payload(CHAT_ALIAS, stream=True),
        )
        assert sse_resp.status_code == 200, sse_resp.text

        for label, resp in (("json", json_resp), ("sse", sse_resp)):
            headers = resp.headers
            assert headers.get("server", "") != "LMStudio-Test", f"{label} leaked Server header"
            assert "LMStudio-Test" not in str(headers), f"{label} leaked upstream Server value"
            assert "x-lmstudio-version" not in headers, f"{label} leaked X-LMStudio-Version"
            assert "via" not in headers, f"{label} leaked Via header"
            assert "x-powered-by" not in headers, f"{label} leaked X-Powered-By header"
            assert "0.3" not in str(headers.get("x-lmstudio-version", ""))


def test_inv08_mismatched_project_header_403_and_matching_project_ok(
    tmp_path, monkeypatch, mock_upstream_factory
):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory()
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice", project_id="proj-alpha")

        bad_models = client.get(
            "/v1/models",
            headers=_auth_headers(token, {"X-PB-Project-Id": "proj-beta"}),
        )
        assert bad_models.status_code == 403
        assert bad_models.json()["error"]["code"] == "project_mismatch"
        assert bad_models.json()["error"]["type"] == "permission_error"

        bad_chat = client.post(
            "/v1/chat/completions",
            headers=_auth_headers(token, {"X-PB-Project-Id": "proj-beta"}),
            json=_chat_payload(CHAT_ALIAS),
        )
        assert bad_chat.status_code == 403
        assert "detail" not in bad_chat.json()
        assert bad_chat.json()["error"]["code"] == "project_mismatch"
        assert mock.request_count == 0

        ok = client.post(
            "/v1/chat/completions",
            headers=_auth_headers(token, {"X-PB-Project-Id": "proj-alpha"}),
            json=_chat_payload(CHAT_ALIAS),
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["model"] == CHAT_ALIAS
        assert mock.request_count == 1


def test_inv08_internal_gateway_provider_runtime_settings_hook(
    tmp_path, monkeypatch, mock_upstream_factory
):
    with make_ges_client(monkeypatch, tmp_path) as (_client, _):
        mock = mock_upstream_factory(stream_chunks=("Hello ", "from ", "LM Studio!"))
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)

        overrides = {"provider": "gateway", "gateway_model": CHAT_ALIAS}
        eff = runtime_settings.get_effective_ai_settings(overrides=overrides)
        assert eff["provider"] == "gateway"
        assert eff["gateway_model"] == CHAT_ALIAS

        result = asyncio.run(runtime_settings.test_ai_provider(overrides))
        assert result["ok"] is True, result
        assert result["provider_used"] == "gateway"
        assert result["model_used"] == CHAT_ALIAS
        assert "Hello from LM Studio!" in result["reply"]
        assert result["error"] is None

        assert mock.request_count == 1
        recorded = mock.recorded_requests[0]
        assert recorded["path"] == "/v1/chat/completions"
        assert recorded["json"]["model"] == RAW_CHAT_MODEL
        assert recorded["json"]["messages"][0]["role"] == "user"


# ===========================================================================
# INV-09: Fair Concurrency Queue, Cancellation & Quotas
# ===========================================================================


def test_inv09_fair_queue_round_robin_between_two_users():
    async def scenario() -> None:
        queue = FairConcurrencyQueue(
            max_concurrent=1,
            max_queue_size=10,
            queue_timeout_seconds=1.0,
        )
        holder = await queue.acquire("holder")
        order: List[str] = []

        async def waiter(label: str, user: str):
            ticket = await queue.acquire(user)
            order.append(label)
            return ticket

        alice_1 = asyncio.create_task(waiter("alice-1", "alice"))
        alice_2 = asyncio.create_task(waiter("alice-2", "alice"))
        bob_1 = asyncio.create_task(waiter("bob-1", "bob"))
        await asyncio.sleep(0)
        snap = queue.snapshot()
        assert snap["queued_waiters"] == 3
        assert snap["users_waiting"] == 2
        assert snap["active_slots"] == 1

        queue.release(holder)
        t1 = await alice_1
        assert t1.user_key == "alice"
        assert order == ["alice-1"]

        queue.release(t1)
        t_bob = await bob_1
        assert t_bob.user_key == "bob"
        assert order == ["alice-1", "bob-1"]

        queue.release(t_bob)
        t2 = await alice_2
        assert t2.user_key == "alice"
        assert order == ["alice-1", "bob-1", "alice-2"]

        queue.release(t2)
        final = queue.snapshot()
        assert final["active_slots"] == 0
        assert final["queued_waiters"] == 0
        assert final["users_waiting"] == 0

    asyncio.run(scenario())


def test_inv09_fair_queue_full_error():
    async def scenario() -> None:
        queue = FairConcurrencyQueue(
            max_concurrent=1,
            max_queue_size=1,
            queue_timeout_seconds=1.0,
        )
        holder = await queue.acquire("alice")

        async def waiter():
            return await queue.acquire("bob")

        queued = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        assert queue.snapshot()["queued_waiters"] == 1

        with pytest.raises(QueueFullError):
            await queue.acquire("charlie")

        queue.release(holder)
        ticket = await queued
        queue.release(ticket)
        final = queue.snapshot()
        assert final["active_slots"] == 0
        assert final["queued_waiters"] == 0

    asyncio.run(scenario())


def test_inv09_fair_queue_timeout_error():
    async def scenario() -> None:
        queue = FairConcurrencyQueue(
            max_concurrent=1,
            max_queue_size=5,
            queue_timeout_seconds=0.05,
        )
        holder = await queue.acquire("alice")
        with pytest.raises(QueueTimeoutError):
            await queue.acquire("bob")
        queue.release(holder)
        final = queue.snapshot()
        assert final["active_slots"] == 0
        assert final["queued_waiters"] == 0
        assert final["users_waiting"] == 0

    asyncio.run(scenario())


def test_inv09_queue_full_http_429_with_retry_after(
    tmp_path, monkeypatch, mock_upstream_factory
):
    with make_ges_client(monkeypatch, tmp_path) as (_client, _):
        mock = mock_upstream_factory(delay_seconds=0.3)
        _seed_upstream(
            UPSTREAM_ID,
            mock.base_url,
            max_concurrent_requests=1,
            max_queue_size=1,
            queue_timeout_seconds=5,
        )
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice")
        middleware = gateway_v1._GatewayAsgiMiddleware(_fallback_asgi_app)
        headers = _auth_headers(token)
        payload = _chat_payload(CHAT_ALIAS)

        async def scenario() -> None:
            t1 = asyncio.create_task(
                _invoke_middleware(
                    middleware,
                    "POST",
                    "/v1/chat/completions",
                    headers=headers,
                    json_body=payload,
                )
            )
            await _wait_until(lambda: _queue_snapshot()["active_slots"] == 1)
            t2 = asyncio.create_task(
                _invoke_middleware(
                    middleware,
                    "POST",
                    "/v1/chat/completions",
                    headers=headers,
                    json_body=payload,
                )
            )
            await _wait_until(lambda: _queue_snapshot()["queued_waiters"] == 1)

            status3, hdrs3, body3 = await _invoke_middleware(
                middleware,
                "POST",
                "/v1/chat/completions",
                headers=headers,
                json_body=payload,
            )
            assert status3 == 429
            assert hdrs3.get("retry-after") == "5"
            err3 = json.loads(body3)["error"]
            assert err3["code"] == "queue_full"
            assert err3["type"] == "rate_limit_error"

            r1 = await asyncio.wait_for(t1, timeout=5.0)
            r2 = await asyncio.wait_for(t2, timeout=5.0)
            assert r1[0] == 200
            assert r2[0] == 200
            snap = _queue_snapshot()
            assert snap["active_slots"] == 0
            assert snap["queued_waiters"] == 0
            assert mock.request_count == 2

        asyncio.run(scenario())


def test_inv09_queue_timeout_http_504(tmp_path, monkeypatch, mock_upstream_factory):
    with make_ges_client(monkeypatch, tmp_path) as (_client, _):
        mock = mock_upstream_factory(delay_seconds=0.35)
        _seed_upstream(
            UPSTREAM_ID,
            mock.base_url,
            max_concurrent_requests=1,
            max_queue_size=5,
            queue_timeout_seconds=0.1,
        )
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice")
        middleware = gateway_v1._GatewayAsgiMiddleware(_fallback_asgi_app)
        headers = _auth_headers(token)
        payload = _chat_payload(CHAT_ALIAS)

        async def scenario() -> None:
            t1 = asyncio.create_task(
                _invoke_middleware(
                    middleware,
                    "POST",
                    "/v1/chat/completions",
                    headers=headers,
                    json_body=payload,
                )
            )
            await _wait_until(lambda: _queue_snapshot()["active_slots"] == 1)

            status2, hdrs2, body2 = await _invoke_middleware(
                middleware,
                "POST",
                "/v1/chat/completions",
                headers=headers,
                json_body=payload,
            )
            assert status2 == 504
            assert (hdrs2.get("content-type") or "").startswith("application/json")
            err2 = json.loads(body2)["error"]
            assert err2["code"] == "queue_timeout"
            assert err2["type"] == "server_error"

            r1 = await asyncio.wait_for(t1, timeout=5.0)
            assert r1[0] == 200
            snap = _queue_snapshot()
            assert snap["active_slots"] == 0
            assert snap["queued_waiters"] == 0
            assert mock.request_count == 1

        asyncio.run(scenario())


def test_inv09_offboarding_cancel_user_aborts_slow_sse_stream_and_releases_slot(
    tmp_path, monkeypatch, mock_upstream_factory
):
    with make_ges_client(monkeypatch, tmp_path) as (_client, _):
        mock = mock_upstream_factory(
            chunk_delay_seconds=0.2,
            stream_chunks=("one ", "two ", "three ", "four ", "five "),
        )
        _seed_upstream(
            UPSTREAM_ID,
            mock.base_url,
            max_concurrent_requests=1,
            max_queue_size=2,
            queue_timeout_seconds=5,
        )
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice")
        middleware = gateway_v1._GatewayAsgiMiddleware(_fallback_asgi_app)
        headers = _auth_headers(token)
        payload = _chat_payload(CHAT_ALIAS, stream=True)

        async def scenario() -> None:
            sent: List[Dict[str, Any]] = []
            task = asyncio.create_task(
                _invoke_middleware(
                    middleware,
                    "POST",
                    "/v1/chat/completions",
                    headers=headers,
                    json_body=payload,
                    sent=sent,
                )
            )
            try:
                await _wait_until(
                    lambda: any(m.get("type") == "http.response.start" for m in sent)
                )
                assert not task.done(), "Slow SSE stream finished before cancellation."
                snap_before = _queue_snapshot()
                assert snap_before["active_slots"] == 1
                assert snap_before["queued_waiters"] == 0

                cancelled = active_streams.cancel_user("alice")
                assert cancelled == 1

                with pytest.raises(asyncio.CancelledError):
                    await task
                assert task.cancelled()
            finally:
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task

            snap_after = _queue_snapshot()
            assert snap_after["active_slots"] == 0, "Cancelled stream leaked queue slot."
            assert snap_after["queued_waiters"] == 0

            sent_body = b"".join(
                m.get("body") or b""
                for m in sent
                if m.get("type") == "http.response.body"
            )
            assert b"[DONE]" not in sent_body

            # Registry entry is gone after cancellation/unregister.
            assert active_streams.cancel_user("alice") == 0

            # Upstream also observes cancellation/disconnect promptly.
            await _wait_until(lambda: mock.cancelled_requests >= 1, timeout=2.0)

        asyncio.run(scenario())


def test_inv09_rpm_limit_429_retry_after_and_usage_accuracy(
    tmp_path, monkeypatch, mock_upstream_factory
):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory()
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice", rpm_limit=1)
        headers = _auth_headers(token)
        payload = _chat_payload(CHAT_ALIAS)

        first = client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200, first.text
        assert first.json()["model"] == CHAT_ALIAS

        second = client.post("/v1/chat/completions", headers=headers, json=payload)
        assert second.status_code == 429
        retry_after = second.headers.get("retry-after")
        assert retry_after is not None and int(retry_after) >= 1
        err = second.json()
        assert "detail" not in err
        assert err["error"]["code"] == "rpm_limit"
        assert err["error"]["type"] == "rate_limit_error"
        assert mock.request_count == 1

        row = _usage_row("alice", PROJECT_ID, CHAT_ALIAS)
        assert row is not None
        assert row["request_count"] == 2
        assert row["blocked_count"] == 1
        assert row["error_count"] == 0
        assert row["prompt_tokens"] == 12
        assert row["completion_tokens"] == 8
        assert row["total_tokens"] == 20


def test_inv09_tpm_limit_429_retry_after(tmp_path, monkeypatch, mock_upstream_factory):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory()
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice", tpm_limit=1)
        headers = _auth_headers(token)
        payload = _chat_payload(CHAT_ALIAS)

        resp = client.post("/v1/chat/completions", headers=headers, json=payload)
        assert resp.status_code == 429
        retry_after = resp.headers.get("retry-after")
        assert retry_after is not None and int(retry_after) >= 1
        body = resp.json()
        assert "detail" not in body
        assert body["error"]["code"] == "tpm_limit"
        assert body["error"]["type"] == "rate_limit_error"
        assert mock.request_count == 0

        row = _usage_row("alice", PROJECT_ID, CHAT_ALIAS)
        assert row is not None
        assert row["request_count"] == 1
        assert row["blocked_count"] == 1
        assert row["error_count"] == 0
        assert row["prompt_tokens"] == 0
        assert row["completion_tokens"] == 0
        assert row["total_tokens"] == 0


def test_inv09_user_daily_token_limit_429_retry_after(tmp_path, monkeypatch, mock_upstream_factory):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        mock = mock_upstream_factory()
        _seed_upstream(UPSTREAM_ID, mock.base_url)
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice", daily_token_limit=1000)
        headers = _auth_headers(token)
        payload = _chat_payload(CHAT_ALIAS)

        quota.record_usage(
            quota.utc_today(),
            "alice",
            PROJECT_ID,
            CHAT_ALIAS,
            prompt_tokens=600,
            completion_tokens=400,
            total_tokens=1000,
            status="ok",
        )

        resp = client.post("/v1/chat/completions", headers=headers, json=payload)
        assert resp.status_code == 429
        retry_after = resp.headers.get("retry-after")
        assert retry_after is not None and int(retry_after) >= 1
        body = resp.json()
        assert "detail" not in body
        assert body["error"]["code"] == "daily_token_limit"
        assert body["error"]["type"] == "rate_limit_error"
        assert mock.request_count == 0
        assert quota.tokens_used_today("alice", PROJECT_ID) == 1000

        row = _usage_row("alice", PROJECT_ID, CHAT_ALIAS)
        assert row is not None
        assert row["request_count"] == 2
        assert row["blocked_count"] == 1
        assert row["error_count"] == 0
        assert row["prompt_tokens"] == 600
        assert row["completion_tokens"] == 400
        assert row["total_tokens"] == 1000


def test_inv09_project_aggregate_daily_limit_429_retry_after(tmp_path, monkeypatch):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        _seed_project_policy(
            PROJECT_ID,
            allow_all_models=1,
            project_daily_token_limit=1000,
        )
        # No mock server needed: quota rejects before any upstream connect.
        _seed_upstream(UPSTREAM_ID, "http://127.0.0.1:1234/v1")
        _seed_model(CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL)
        token, _ = _seed_user("alice")
        headers = _auth_headers(token)
        payload = _chat_payload(CHAT_ALIAS)

        quota.record_usage(
            quota.utc_today(),
            "teammate",
            PROJECT_ID,
            CHAT_ALIAS,
            prompt_tokens=700,
            completion_tokens=300,
            total_tokens=1000,
            status="ok",
        )
        assert quota.project_tokens_today(PROJECT_ID) == 1000

        resp = client.post("/v1/chat/completions", headers=headers, json=payload)
        assert resp.status_code == 429
        retry_after = resp.headers.get("retry-after")
        assert retry_after is not None and int(retry_after) >= 1
        body = resp.json()
        assert "detail" not in body
        assert body["error"]["code"] == "project_quota_exceeded"
        assert body["error"]["type"] == "rate_limit_error"
        assert quota.project_tokens_today(PROJECT_ID) == 1000

        row = _usage_row("alice", PROJECT_ID, CHAT_ALIAS)
        assert row is not None
        assert row["request_count"] == 1
        assert row["blocked_count"] == 1
        assert row["error_count"] == 0
        assert row["prompt_tokens"] == 0
        assert row["completion_tokens"] == 0
        assert row["total_tokens"] == 0


def test_inv09_record_usage_increments_gateway_usage_daily_accurately(tmp_path, monkeypatch):
    with make_ges_client(monkeypatch, tmp_path) as (_client, _):
        usage_date = quota.utc_today()
        quota.record_usage(
            usage_date,
            "alice",
            "proj-usage",
            "alias-a",
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            status="ok",
        )
        quota.record_usage(
            usage_date,
            "alice",
            "proj-usage",
            "alias-a",
            prompt_tokens=20,
            completion_tokens=7,
            total_tokens=27,
            status="ok",
        )
        quota.record_usage(
            usage_date,
            "alice",
            "proj-usage",
            "alias-a",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            status="rate_limited",
        )
        quota.record_usage(
            usage_date,
            "alice",
            "proj-usage",
            "alias-a",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            status="upstream_error",
        )
        row = fetchone(
            "SELECT * FROM gateway_usage_daily "
            "WHERE usage_date = ? AND username = ? AND project_id = ? AND model_alias = ?",
            (usage_date, "alice", "proj-usage", "alias-a"),
        )
        assert row is not None
        assert row["request_count"] == 4
        assert row["blocked_count"] == 1
        assert row["error_count"] == 1
        assert row["prompt_tokens"] == 30
        assert row["completion_tokens"] == 12
        assert row["total_tokens"] == 42
        assert quota.tokens_used_today("alice", "proj-usage") == 42
        assert quota.project_tokens_today("proj-usage") == 42
