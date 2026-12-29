# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Pure-ASGI middleware serving OpenAI-compatible ``/v1/*`` gateway endpoints.

Implements Plan §2.12 and Spec §3.2 outside Starlette's ``BaseHTTPMiddleware``
so SSE streaming responses preserve backpressure, headers, and disconnect events.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl

from starlette.types import ASGIApp, Receive, Scope, Send

from ...gateway import dlp
from ...gateway.proxy import (
    GatewayAuthError,
    GatewayError,
    authenticate_gateway_request,
    handle_chat_completions_json,
    handle_embeddings,
    list_models,
    stream_chat_completions,
)

logger = logging.getLogger("projectbrain.gateway_v1")

_MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024  # 16 MiB
_ALLOWED_SMART_CONTEXT_HEADERS = frozenset({"enrich", "off", "no-enrich"})
_HANDLED_PATHS = frozenset(
    {
        "/v1/models",
        "/v1/chat/completions",
        "/v1/embeddings",
        "/v1/responses",
    }
)
_ALLOWED_METHODS: Dict[str, str] = {
    "/v1/models": "GET, OPTIONS",
    "/v1/chat/completions": "POST, OPTIONS",
    "/v1/embeddings": "POST, OPTIONS",
    "/v1/responses": "POST, OPTIONS",
}

_SECURITY_HEADERS: Tuple[Tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"cache-control", b"no-store"),
    (b"x-frame-options", b"DENY"),
)
_SSE_HEADERS: Tuple[Tuple[bytes, bytes], ...] = (
    (b"content-type", b"text/event-stream; charset=utf-8"),
    (b"cache-control", b"no-store"),
    (b"x-accel-buffering", b"no"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
)


def _default_error_type(status: int) -> str:
    if status == 401:
        return "authentication_error"
    if status == 403:
        return "permission_error"
    if status == 429:
        return "rate_limit_error"
    if status == 501:
        return "not_implemented_error"
    if status >= 500:
        return "server_error"
    return "invalid_request_error"


def _openai_error(
    status: int,
    code: str,
    message: str,
    *,
    error_type: Optional[str] = None,
    rules: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Build a sanitized OpenAI-compatible error envelope."""
    safe_message = dlp.redact_error_message(message) or str(code)
    err_body: Dict[str, Any] = {
        "message": safe_message,
        "type": error_type or _default_error_type(int(status)),
        "code": str(code),
    }
    if rules:
        err_body["rules"] = list(rules)
    return {"error": err_body}


async def _send_json(
    send: Send,
    status: int,
    payload: Dict[str, Any],
    *,
    extra_headers: Optional[Sequence[Tuple[bytes, bytes]]] = None,
) -> None:
    """Send a JSON response with strict gateway security headers."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers: List[Tuple[bytes, bytes]] = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
        *_SECURITY_HEADERS,
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": int(status),
            "headers": headers,
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": body,
            "more_body": False,
        }
    )


async def _send_empty(
    send: Send,
    status: int,
    *,
    extra_headers: Optional[Sequence[Tuple[bytes, bytes]]] = None,
) -> None:
    headers: List[Tuple[bytes, bytes]] = [*_SECURITY_HEADERS]
    if extra_headers:
        headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": int(status),
            "headers": headers,
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": b"",
            "more_body": False,
        }
    )


def _decode_headers(
    raw_headers: Sequence[Tuple[bytes, bytes]],
) -> Tuple[Dict[str, str], int, int]:
    """Decode ASGI headers into a lower-cased mapping and count sensitive duplicates."""
    decoded: Dict[str, str] = {}
    auth_count = 0
    project_count = 0
    for raw_k, raw_v in raw_headers:
        key = raw_k.decode("latin-1").lower()
        val = raw_v.decode("latin-1")
        if key == "authorization":
            auth_count += 1
        elif key == "x-pb-project-id":
            project_count += 1
        if key == "cookie" and key in decoded:
            decoded[key] = f"{decoded[key]}; {val}"
        else:
            decoded[key] = val
    return decoded, auth_count, project_count


def _extract_smart_context_header(headers: Dict[str, str]) -> Optional[str]:
    """Extract and allowlist-sanitize ``X-PB-Smart-Context`` (never forwarded upstream)."""
    raw = headers.get("x-pb-smart-context")
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower()
    return cleaned if cleaned in _ALLOWED_SMART_CONTEXT_HEADERS else None


def _decode_query(raw_query: bytes) -> Dict[str, str]:
    if not raw_query:
        return {}
    pairs = parse_qsl(
        raw_query.decode("latin-1"), keep_blank_values=True, strict_parsing=False
    )
    query: Dict[str, str] = {}
    for k, v in pairs:
        # Preserve presence even if duplicate/empty keys occur (e.g. ?token=).
        query[k] = v
    return query


def _is_trusted_proxy(peer_ip: Optional[str], raw_trusted: str) -> bool:
    if not peer_ip or not raw_trusted:
        return False
    entries = [item.strip() for item in raw_trusted.split(",") if item.strip()]
    if not entries:
        return False
    clean_peer = peer_ip.split("%", 1)[0].strip()
    try:
        peer_addr = ipaddress.ip_address(clean_peer)
    except ValueError:
        return clean_peer in entries
    for entry in entries:
        if entry == clean_peer:
            return True
        try:
            if "/" in entry:
                if peer_addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif peer_addr == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def _extract_client_ip(scope: Scope, headers: Dict[str, str]) -> Optional[str]:
    client = scope.get("client")
    peer_host = str(client[0])[:64] if (client and client[0]) else None
    trusted_proxies = (os.getenv("PB_TRUSTED_PROXIES") or "").strip()
    if peer_host and trusted_proxies and _is_trusted_proxy(peer_host, trusted_proxies):
        xff = (headers.get("x-forwarded-for") or "").strip()
        if xff:
            hops = [h.strip() for h in xff.split(",") if h.strip()]
            for hop in reversed(hops):
                if not _is_trusted_proxy(hop, trusted_proxies):
                    return hop[:64]
            if hops:
                return hops[0][:64]
    return peer_host


async def _read_json_body(receive: Receive) -> Dict[str, Any]:
    chunks: List[bytes] = []
    total = 0
    while True:
        message = await receive()
        msg_type = message.get("type")
        if msg_type == "http.disconnect":
            raise GatewayError(400, "client_disconnected", "Client disconnected.")
        if msg_type != "http.request":
            continue
        body = message.get("body") or b""
        total += len(body)
        if total > _MAX_REQUEST_BODY_BYTES:
            raise GatewayError(
                413,
                "payload_too_large",
                "Request body exceeds maximum allowed size.",
            )
        chunks.append(body)
        if not message.get("more_body", False):
            break

    raw_bytes = b"".join(chunks)
    if not raw_bytes:
        raise GatewayError(400, "invalid_json", "Request body must be valid JSON.")
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise GatewayError(
            400, "invalid_json", "Request body must be valid UTF-8 JSON."
        ) from exc
    if not isinstance(parsed, dict):
        raise GatewayError(
            400, "invalid_request", "Request body must be a JSON object."
        )
    return parsed


def _error_headers(
    status: int, *, retry_after: Optional[int] = None
) -> List[Tuple[bytes, bytes]]:
    headers: List[Tuple[bytes, bytes]] = []
    if status == 401:
        headers.append((b"www-authenticate", b"Bearer"))
    if retry_after is not None:
        headers.append((b"retry-after", str(max(1, int(retry_after))).encode("ascii")))
    return headers


class _GatewayAsgiMiddleware:
    """Pure-ASGI middleware handling ``/v1/*`` OpenAI-compatible gateway endpoints."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        raw_path = str(scope.get("path") or "")
        normalized = raw_path.rstrip("/") or "/"
        method = str(scope.get("method") or "GET").upper()

        if method == "OPTIONS" and raw_path.startswith("/v1/"):
            allow = _ALLOWED_METHODS.get(normalized, "GET, POST, OPTIONS")
            await _send_empty(send, 204, extra_headers=[(b"allow", allow.encode("ascii"))])
            return

        if normalized not in _HANDLED_PATHS:
            await self.app(scope, receive, send)
            return

        expected_method = "GET" if normalized == "/v1/models" else "POST"
        if method != expected_method:
            allow = _ALLOWED_METHODS[normalized]
            await _send_json(
                send,
                405,
                _openai_error(
                    405,
                    "method_not_allowed",
                    f"Method {method} is not allowed on {normalized}.",
                ),
                extra_headers=[(b"allow", allow.encode("ascii"))],
            )
            return

        headers, auth_count, project_count = _decode_headers(scope.get("headers") or ())
        query = _decode_query(scope.get("query_string") or b"")
        client_ip = _extract_client_ip(scope, headers)

        try:
            if auth_count > 1:
                raise GatewayAuthError(
                    401, "invalid_token", "Multiple Authorization headers are not allowed."
                )
            if project_count > 1:
                raise GatewayAuthError(
                    403,
                    "project_mismatch",
                    "Multiple X-PB-Project-Id headers are not allowed.",
                )

            identity = authenticate_gateway_request(headers, query)

            if normalized == "/v1/responses":
                await _send_json(
                    send,
                    501,
                    _openai_error(
                        501,
                        "not_implemented",
                        "Endpoint /v1/responses is not implemented in this phase.",
                    ),
                )
                return

            if normalized == "/v1/models":
                result = list_models(identity)
                await _send_json(send, 200, result)
                return

            payload = await _read_json_body(receive)

            if normalized == "/v1/embeddings":
                result = await handle_embeddings(
                    identity, payload, client_ip=client_ip
                )
                await _send_json(send, 200, result)
                return

            # POST /v1/chat/completions
            stream_flag = payload.get("stream", False)
            if not isinstance(stream_flag, bool):
                raise GatewayError(
                    400,
                    "invalid_request",
                    "Field 'stream' must be a boolean.",
                )

            smart_context_header = _extract_smart_context_header(headers)
            response_headers: Dict[str, str] = {}
            if not stream_flag:
                result = await handle_chat_completions_json(
                    identity,
                    payload,
                    client_ip=client_ip,
                    response_headers=response_headers,
                    smart_context_header=smart_context_header,
                )
                extra_headers = [
                    (k.lower().encode("latin-1"), str(v).encode("latin-1"))
                    for k, v in response_headers.items()
                ]
                await _send_json(
                    send, 200, result, extra_headers=extra_headers or None
                )
                return

            gen = stream_chat_completions(
                identity,
                payload,
                receive,
                client_ip=client_ip,
                response_headers=response_headers,
                smart_context_header=smart_context_header,
            )
            started_sse = False
            try:
                try:
                    first_chunk = await gen.__anext__()
                except StopAsyncIteration:
                    first_chunk = b"data: [DONE]\n\n"

                sse_headers = list(_SSE_HEADERS)
                for k, v in response_headers.items():
                    sse_headers.append(
                        (k.lower().encode("latin-1"), str(v).encode("latin-1"))
                    )
                await send(
                    {
                        "type": "http.response.start",
                        "status": 200,
                        "headers": sse_headers,
                    }
                )
                started_sse = True
                await send(
                    {
                        "type": "http.response.body",
                        "body": first_chunk,
                        "more_body": True,
                    }
                )
                async for chunk in gen:
                    await send(
                        {
                            "type": "http.response.body",
                            "body": chunk,
                            "more_body": True,
                        }
                    )
                await send(
                    {
                        "type": "http.response.body",
                        "body": b"",
                        "more_body": False,
                    }
                )
            except asyncio.CancelledError:
                raise
            except (GatewayAuthError, GatewayError):
                if not started_sse:
                    raise
                err_frame = (
                    f"data: {json.dumps(_openai_error(502, 'upstream_error', 'Upstream inference stream interrupted.'))}\n\n"
                    "data: [DONE]\n\n"
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.body",
                        "body": err_frame,
                        "more_body": False,
                    }
                )
            finally:
                await gen.aclose()
        except GatewayAuthError as exc:
            await _send_json(
                send,
                exc.status_code,
                _openai_error(exc.status_code, exc.code, exc.message),
                extra_headers=_error_headers(exc.status_code),
            )
        except GatewayError as exc:
            await _send_json(
                send,
                exc.status_code,
                _openai_error(
                    exc.status_code,
                    exc.code,
                    exc.message,
                    error_type=exc.error_type,
                    rules=exc.rules,
                ),
                extra_headers=_error_headers(
                    exc.status_code, retry_after=exc.retry_after
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unhandled error in gateway /v1 middleware for %s", normalized)
            await _send_json(
                send,
                500,
                _openai_error(500, "internal_error", "Internal gateway error."),
            )


__all__ = ["_GatewayAsgiMiddleware", "_openai_error", "_send_json"]
