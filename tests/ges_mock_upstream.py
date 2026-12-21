"""In-process loopback mock LM Studio / OpenAI-compatible upstream server (GES-16).

Runs a lightweight pure-ASGI application via uvicorn on an ephemeral ``127.0.0.1``
port inside a dedicated background thread so integration tests can verify:

- ``GET /v1/models`` discovery & model sync
- ``POST /v1/chat/completions`` non-streaming JSON + SSE streaming (``data: {...}\\n\\n``,
  ``reasoning_content``, ``tool_calls``, ``usage`` chunk, ``[DONE]``)
- ``POST /v1/embeddings``
- Header anti-spoofing and alias -> upstream model rewriting via ``recorded_requests``
- Response header stripping via ``Server: LMStudio-Test`` and ``X-LMStudio-Version: 0.3``
- Concurrency queueing, mid-stream cancellation, and disconnect cleanup via
  ``delay_seconds`` / ``chunk_delay_seconds``
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import socket
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

import uvicorn

DEFAULT_MOCK_MODELS: Tuple[str, ...] = (
    "qwen3-coder-30b-a3b-mlx",
    "nomic-embed-text-v1.5",
)

DEFAULT_STREAM_CHUNKS: Tuple[str, ...] = (
    "Hello ",
    "from ",
    "LM Studio!",
)

DEFAULT_RESPONSE_HEADERS: Dict[str, str] = {
    "Server": "LMStudio-Test",
    "X-LMStudio-Version": "0.3",
    "X-Powered-By": "LMStudio-Mock",
    "Via": "1.1 lmstudio-local",
}


def _build_synthetic_embedding(text: str, dims: int = 8) -> List[float]:
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
    return [round((digest[i % len(digest)] / 255.0) * 2.0 - 1.0, 6) for i in range(dims)]


def _extract_default_tool_calls(payload: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    tools = payload.get("tools")
    if not isinstance(tools, list) or not tools:
        return None
    first = tools[0]
    fn_name = "mock_tool"
    if isinstance(first, dict):
        fn = first.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str) and fn["name"].strip():
            fn_name = fn["name"].strip()
        elif isinstance(first.get("name"), str) and first["name"].strip():
            fn_name = first["name"].strip()
    return [
        {
            "id": f"call_mock_{uuid.uuid4().hex[:8]}",
            "type": "function",
            "function": {
                "name": fn_name,
                "arguments": json.dumps({"ok": True}),
            },
        }
    ]


class MockLMStudioServer:
    """Thread-backed in-process ASGI server mimicking LM Studio Server on 127.0.0.1."""

    def __init__(
        self,
        *,
        models: Optional[Sequence[str]] = None,
        delay_seconds: float = 0.0,
        chunk_delay_seconds: float = 0.0,
        response_headers: Optional[Dict[str, str]] = None,
        stream_chunks: Optional[Sequence[str]] = None,
        reasoning_content: Optional[str] = None,
        tool_calls: Optional[List[Dict[str, Any]]] = None,
        always_send_stream_usage: bool = True,
        require_api_key: Optional[str] = None,
        error_status: Optional[int] = None,
        error_body: Optional[Dict[str, Any]] = None,
        redirect_url: Optional[str] = None,
        prompt_tokens: int = 12,
        completion_tokens: int = 8,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.models: List[str] = list(models) if models is not None else list(DEFAULT_MOCK_MODELS)
        self.delay_seconds: float = max(0.0, float(delay_seconds))
        self.chunk_delay_seconds: float = max(0.0, float(chunk_delay_seconds))
        merged_headers = dict(DEFAULT_RESPONSE_HEADERS)
        if response_headers:
            merged_headers.update({str(k): str(v) for k, v in response_headers.items()})
        self.response_headers: Dict[str, str] = merged_headers
        self.stream_chunks: List[str] = (
            list(stream_chunks) if stream_chunks is not None else list(DEFAULT_STREAM_CHUNKS)
        )
        self.reasoning_content: Optional[str] = reasoning_content
        self.tool_calls: Optional[List[Dict[str, Any]]] = tool_calls
        self.always_send_stream_usage: bool = bool(always_send_stream_usage)
        self.require_api_key: Optional[str] = require_api_key
        self.error_status: Optional[int] = error_status
        self.error_body: Optional[Dict[str, Any]] = error_body
        self.redirect_url: Optional[str] = redirect_url
        self.prompt_tokens: int = max(0, int(prompt_tokens))
        self.completion_tokens: int = max(0, int(completion_tokens))

        self._host: str = host
        self._requested_port: int = int(port)
        self._bound_port: int = 0

        self._lock = threading.Lock()
        self.recorded_requests: List[Dict[str, Any]] = []
        self.active_requests: int = 0
        self.max_concurrent_observed: int = 0
        self.cancelled_requests: int = 0

        self._socket: Optional[socket.socket] = None
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._shutdown_event: Optional[asyncio.Event] = None
        self._started_signal = threading.Event()
        self._start_error: Optional[BaseException] = None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._bound_port

    @property
    def root_url(self) -> str:
        return f"http://{self._host}:{self._bound_port}"

    @property
    def base_url(self) -> str:
        return f"http://{self._host}:{self._bound_port}/v1"

    @property
    def request_count(self) -> int:
        with self._lock:
            return len(self.recorded_requests)

    def reset(self) -> None:
        """Clear recorded requests and concurrency/cancellation counters."""
        with self._lock:
            self.recorded_requests.clear()
            self.max_concurrent_observed = 0
            self.cancelled_requests = 0

    def _encoded_extra_headers(self) -> List[Tuple[bytes, bytes]]:
        return [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in self.response_headers.items()
        ]

    async def _send_json(
        self,
        send: Any,
        status: int,
        payload: Dict[str, Any],
        extra_headers: Optional[List[Tuple[bytes, bytes]]] = None,
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        headers: List[Tuple[bytes, bytes]] = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]
        headers.extend(self._encoded_extra_headers())
        if extra_headers:
            headers.extend(extra_headers)
        await send(
            {
                "type": "http.response.start",
                "status": int(status),
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def _wait_with_cancel(
        self,
        delay: float,
        disconnect_event: asyncio.Event,
    ) -> bool:
        """Sleep up to ``delay`` seconds; return True if client disconnected or server stopping."""
        if delay <= 0:
            if disconnect_event.is_set():
                return True
            if self._shutdown_event is not None and self._shutdown_event.is_set():
                return True
            return False

        if disconnect_event.is_set():
            return True
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            return True

        sleep_task = asyncio.create_task(asyncio.sleep(delay))
        disc_task = asyncio.create_task(disconnect_event.wait())
        tasks = [sleep_task, disc_task]
        shut_task: Optional[asyncio.Task[Any]] = None
        if self._shutdown_event is not None:
            shut_task = asyncio.create_task(self._shutdown_event.wait())
            tasks.append(shut_task)

        try:
            done, pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            for t in pending:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            if disc_task in done or (shut_task is not None and shut_task in done):
                return True
            return False
        except asyncio.CancelledError:
            for t in tasks:
                if not t.done():
                    t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            raise

    async def _asgi_app(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            while True:
                message = await receive()
                msg_type = message.get("type")
                if msg_type == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg_type == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return

        if scope_type != "http":
            return

        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "/")
        query_bytes = scope.get("query_string") or b""
        query_str = query_bytes.decode("latin-1", errors="replace")

        headers_dict: Dict[str, str] = {}
        for raw_k, raw_v in scope.get("headers") or ():
            k = raw_k.decode("latin-1").lower()
            v = raw_v.decode("latin-1")
            if k in headers_dict:
                headers_dict[k] = f"{headers_dict[k]}, {v}"
            else:
                headers_dict[k] = v

        # Read full request body before watching for client disconnects.
        body_chunks: List[bytes] = []
        disconnected = False
        while True:
            msg = await receive()
            msg_type = msg.get("type")
            if msg_type == "http.disconnect":
                disconnected = True
                break
            if msg_type == "http.request":
                chunk = msg.get("body") or b""
                if chunk:
                    body_chunks.append(chunk)
                if not msg.get("more_body", False):
                    break

        if disconnected:
            with self._lock:
                self.cancelled_requests += 1
            return

        body_bytes = b"".join(body_chunks)
        json_body: Any = None
        if body_bytes:
            with contextlib.suppress(ValueError, UnicodeDecodeError):
                json_body = json.loads(body_bytes.decode("utf-8"))

        with self._lock:
            self.recorded_requests.append(
                {
                    "method": method,
                    "path": path,
                    "query": query_str,
                    "headers": headers_dict,
                    "json": json_body,
                    "raw_body": body_bytes.decode("utf-8", errors="replace"),
                    "timestamp": time.time(),
                }
            )

        if self.require_api_key is not None:
            expected_auth = f"Bearer {self.require_api_key}"
            if headers_dict.get("authorization") != expected_auth:
                await self._send_json(
                    send,
                    401,
                    {
                        "error": {
                            "message": "Invalid upstream API key.",
                            "type": "authentication_error",
                            "code": "invalid_api_key",
                        }
                    },
                )
                return

        if self.redirect_url:
            await self._send_json(
                send,
                302,
                {"redirect": self.redirect_url},
                extra_headers=[(b"location", self.redirect_url.encode("latin-1"))],
            )
            return

        if self.error_status is not None:
            err_payload = (
                dict(self.error_body)
                if self.error_body is not None
                else {
                    "error": {
                        "message": f"Mock upstream error {self.error_status}",
                        "type": "server_error",
                        "code": "mock_error",
                    }
                }
            )
            await self._send_json(send, self.error_status, err_payload)
            return

        disconnect_event = asyncio.Event()

        async def _watch_client_disconnect() -> None:
            try:
                while not disconnect_event.is_set():
                    evt = await receive()
                    if isinstance(evt, dict) and evt.get("type") == "http.disconnect":
                        disconnect_event.set()
                        return
            except asyncio.CancelledError:
                raise
            except Exception:
                disconnect_event.set()

        watcher = asyncio.create_task(_watch_client_disconnect())

        with self._lock:
            self.active_requests += 1
            if self.active_requests > self.max_concurrent_observed:
                self.max_concurrent_observed = self.active_requests

        try:
            if method == "GET" and path in ("/v1/models", "/models"):
                if await self._wait_with_cancel(self.delay_seconds, disconnect_event):
                    with self._lock:
                        self.cancelled_requests += 1
                    return
                now = int(time.time())
                await self._send_json(
                    send,
                    200,
                    {
                        "object": "list",
                        "data": [
                            {
                                "id": model_id,
                                "object": "model",
                                "created": now,
                                "owned_by": "lmstudio-local",
                            }
                            for model_id in self.models
                        ],
                    },
                )
                return

            if method == "POST" and path in ("/v1/embeddings", "/embeddings"):
                if not isinstance(json_body, dict):
                    await self._send_json(
                        send,
                        400,
                        {"error": {"message": "Invalid JSON body.", "type": "invalid_request_error"}},
                    )
                    return
                if await self._wait_with_cancel(self.delay_seconds, disconnect_event):
                    with self._lock:
                        self.cancelled_requests += 1
                    return

                req_model = str(json_body.get("model") or (self.models[-1] if self.models else "mock-embed"))
                raw_input = json_body.get("input", "")
                if isinstance(raw_input, list):
                    inputs = [str(item) for item in raw_input]
                else:
                    inputs = [str(raw_input)]
                data = [
                    {
                        "object": "embedding",
                        "index": idx,
                        "embedding": _build_synthetic_embedding(item),
                    }
                    for idx, item in enumerate(inputs)
                ]
                prompt_toks = max(1, sum(max(1, len(item) // 4) for item in inputs))
                await self._send_json(
                    send,
                    200,
                    {
                        "object": "list",
                        "data": data,
                        "model": req_model,
                        "usage": {
                            "prompt_tokens": prompt_toks,
                            "total_tokens": prompt_toks,
                        },
                    },
                )
                return

            if method == "POST" and path in ("/v1/chat/completions", "/chat/completions"):
                if not isinstance(json_body, dict):
                    await self._send_json(
                        send,
                        400,
                        {"error": {"message": "Invalid JSON body.", "type": "invalid_request_error"}},
                    )
                    return

                if await self._wait_with_cancel(self.delay_seconds, disconnect_event):
                    with self._lock:
                        self.cancelled_requests += 1
                    return

                req_model = str(
                    json_body.get("model") or (self.models[0] if self.models else "mock-chat")
                )
                now = int(time.time())
                comp_id = f"chatcmpl-mock-{uuid.uuid4().hex[:12]}"
                eff_tool_calls = (
                    self.tool_calls
                    if self.tool_calls is not None
                    else _extract_default_tool_calls(json_body)
                )
                finish_reason = "tool_calls" if eff_tool_calls else "stop"
                usage_obj = {
                    "prompt_tokens": self.prompt_tokens,
                    "completion_tokens": self.completion_tokens,
                    "total_tokens": self.prompt_tokens + self.completion_tokens,
                }

                if bool(json_body.get("stream")):
                    sse_headers: List[Tuple[bytes, bytes]] = [
                        (b"content-type", b"text/event-stream; charset=utf-8"),
                        (b"cache-control", b"no-cache"),
                        (b"x-accel-buffering", b"no"),
                    ]
                    sse_headers.extend(self._encoded_extra_headers())
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 200,
                            "headers": sse_headers,
                        }
                    )

                    async def _emit_sse(obj: Any) -> bool:
                        if disconnect_event.is_set() or (
                            self._shutdown_event is not None and self._shutdown_event.is_set()
                        ):
                            return False
                        if isinstance(obj, str):
                            frame = f"data: {obj}\n\n".encode("utf-8")
                        else:
                            frame = f"data: {json.dumps(obj)}\n\n".encode("utf-8")
                        await send(
                            {
                                "type": "http.response.body",
                                "body": frame,
                                "more_body": True,
                            }
                        )
                        return True

                    def _chunk(delta: Dict[str, Any], fin: Optional[str] = None) -> Dict[str, Any]:
                        return {
                            "id": comp_id,
                            "object": "chat.completion.chunk",
                            "created": now,
                            "model": req_model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": delta,
                                    "finish_reason": fin,
                                }
                            ],
                        }

                    # Initial role frame
                    if not await _emit_sse(_chunk({"role": "assistant"})):
                        with self._lock:
                            self.cancelled_requests += 1
                        return

                    # Optional reasoning_content frame
                    if self.reasoning_content is not None:
                        if await self._wait_with_cancel(self.chunk_delay_seconds, disconnect_event):
                            with self._lock:
                                self.cancelled_requests += 1
                            return
                        if not await _emit_sse(_chunk({"reasoning_content": self.reasoning_content})):
                            with self._lock:
                                self.cancelled_requests += 1
                            return

                    # Content chunks
                    for piece in self.stream_chunks:
                        if await self._wait_with_cancel(self.chunk_delay_seconds, disconnect_event):
                            with self._lock:
                                self.cancelled_requests += 1
                            return
                        if not await _emit_sse(_chunk({"content": piece})):
                            with self._lock:
                                self.cancelled_requests += 1
                            return

                    # Optional tool_calls delta frame
                    if eff_tool_calls:
                        if await self._wait_with_cancel(self.chunk_delay_seconds, disconnect_event):
                            with self._lock:
                                self.cancelled_requests += 1
                            return
                        indexed_calls = [
                            {"index": idx, **tc} for idx, tc in enumerate(eff_tool_calls)
                        ]
                        if not await _emit_sse(_chunk({"tool_calls": indexed_calls})):
                            with self._lock:
                                self.cancelled_requests += 1
                            return

                    # Finish frame
                    if not await _emit_sse(_chunk({}, fin=finish_reason)):
                        with self._lock:
                            self.cancelled_requests += 1
                        return

                    # Usage chunk (OpenAI stream_options.include_usage parity)
                    stream_opts = json_body.get("stream_options")
                    want_usage = self.always_send_stream_usage or (
                        isinstance(stream_opts, dict) and bool(stream_opts.get("include_usage"))
                    )
                    if want_usage:
                        if not await _emit_sse(
                            {
                                "id": comp_id,
                                "object": "chat.completion.chunk",
                                "created": now,
                                "model": req_model,
                                "choices": [],
                                "usage": usage_obj,
                            }
                        ):
                            with self._lock:
                                self.cancelled_requests += 1
                            return

                    # Terminal [DONE] frame
                    await send(
                        {
                            "type": "http.response.body",
                            "body": b"data: [DONE]\n\n",
                            "more_body": False,
                        }
                    )
                    return

                # Non-streaming JSON completion
                message: Dict[str, Any] = {
                    "role": "assistant",
                    "content": "".join(self.stream_chunks),
                }
                if self.reasoning_content is not None:
                    message["reasoning_content"] = self.reasoning_content
                if eff_tool_calls:
                    message["tool_calls"] = eff_tool_calls

                await self._send_json(
                    send,
                    200,
                    {
                        "id": comp_id,
                        "object": "chat.completion",
                        "created": now,
                        "model": req_model,
                        "choices": [
                            {
                                "index": 0,
                                "message": message,
                                "finish_reason": finish_reason,
                            }
                        ],
                        "usage": usage_obj,
                    },
                )
                return

            await self._send_json(
                send,
                404,
                {
                    "error": {
                        "message": f"Unknown mock LM Studio endpoint: {method} {path}",
                        "type": "invalid_request_error",
                        "code": "not_found",
                    }
                },
            )
        except asyncio.CancelledError:
            with self._lock:
                self.cancelled_requests += 1
            raise
        finally:
            if not watcher.done():
                watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watcher
            with self._lock:
                self.active_requests = max(0, self.active_requests - 1)

    def start(self) -> "MockLMStudioServer":
        """Bind an ephemeral loopback socket and start the background ASGI server."""
        if self._thread is not None and self._thread.is_alive():
            return self

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self._host, self._requested_port))
        sock.listen(128)
        sock.setblocking(False)
        self._socket = sock
        self._bound_port = int(sock.getsockname()[1])

        async def _asgi_entry(scope: Dict[str, Any], receive: Any, send: Any) -> None:
            await self._asgi_app(scope, receive, send)

        config = uvicorn.Config(
            app=_asgi_entry,
            host=self._host,
            port=self._bound_port,
            interface="asgi3",
            log_level="critical",
            access_log=False,
            lifespan="off",
            server_header=False,
            date_header=False,
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._server = server
        self._started_signal.clear()
        self._start_error = None

        def _run_thread() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._shutdown_event = asyncio.Event()

            async def _serve() -> None:
                # Signal readiness once uvicorn flips server.started to True.
                async def _watch_started() -> None:
                    while not server.started and not server.should_exit:
                        await asyncio.sleep(0.005)
                    self._started_signal.set()

                ready_task = asyncio.create_task(_watch_started())
                try:
                    await server.serve(sockets=[sock])
                finally:
                    self._started_signal.set()
                    if not ready_task.done():
                        ready_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await ready_task

            try:
                loop.run_until_complete(_serve())
            except BaseException as exc:  # pragma: no cover - defensive startup error path
                self._start_error = exc
                self._started_signal.set()
            finally:
                with contextlib.suppress(Exception):
                    loop.run_until_complete(loop.shutdown_asyncgens())
                with contextlib.suppress(Exception):
                    loop.close()
                self._loop = None
                self._shutdown_event = None

        thread = threading.Thread(
            target=_run_thread,
            name=f"mock-lmstudio-{self._bound_port}",
            daemon=True,
        )
        self._thread = thread
        thread.start()

        if not self._started_signal.wait(timeout=5.0):
            self.stop()
            raise RuntimeError("MockLMStudioServer failed to start within 5 seconds.")
        if self._start_error is not None:
            err = self._start_error
            self.stop()
            raise RuntimeError(f"MockLMStudioServer startup error: {err}") from err
        return self

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the background ASGI server cleanly with zero dangling threads or sockets."""
        loop = self._loop
        shutdown_event = self._shutdown_event
        if loop is not None and shutdown_event is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(shutdown_event.set)

        server = self._server
        if server is not None:
            server.should_exit = True

        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
            if thread.is_alive() and server is not None:
                server.force_exit = True
                thread.join(timeout=2.0)

        sock = self._socket
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()

        self._socket = None
        self._server = None
        self._thread = None

    def __enter__(self) -> "MockLMStudioServer":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


__all__ = [
    "DEFAULT_MOCK_MODELS",
    "DEFAULT_RESPONSE_HEADERS",
    "DEFAULT_STREAM_CHUNKS",
    "MockLMStudioServer",
]
