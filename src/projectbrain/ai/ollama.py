# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
from __future__ import annotations

import asyncio
import base64
import json
import os
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import httpx

from ..core.config import env
from .adapter import AIAdapter

_VISION_MODEL_HINTS = (
    "vl",
    "llava",
    "minicpm-v",
    "gemma3",
    "vision",
    "moondream",
    "bakllava",
    "pixtral",
    "internvl",
)


def _resolve_max_continuations(override: Optional[int] = None) -> int:
    """Resolve max automatic continuation hops when Ollama stops with `done_reason == 'length'`."""
    if override is not None:
        try:
            return max(0, min(8, int(override)))
        except (TypeError, ValueError):
            pass
    raw = (os.getenv("PB_OLLAMA_MAX_CONTINUATIONS") or os.getenv("OM_OLLAMA_MAX_CONTINUATIONS") or "3").strip()
    try:
        return max(0, min(8, int(raw)))
    except ValueError:
        return 3


def _resolve_continuation_tail_chars() -> int:
    """Resolve tail character window kept as assistant anchor for continuation turns."""
    raw = (os.getenv("PB_OLLAMA_CONTINUATION_TAIL_CHARS") or "2400").strip()
    try:
        return max(400, min(6000, int(raw)))
    except ValueError:
        return 2400


def _trim_continuation_overlap(accumulated: str, incoming: str) -> str:
    """Strip overlapping suffix/prefix seam when continuing a truncated generation."""
    if not accumulated or not incoming:
        return incoming
    tail = accumulated[-240:]
    max_probe = min(len(tail), len(incoming))
    for k in range(max_probe, 3, -1):
        if tail.endswith(incoming[:k]):
            return incoming[k:]
    # Check stripped incoming in case continuation began with a leading newline before repeating tail
    stripped = incoming.lstrip(" \t\r\n")
    if stripped and len(stripped) != len(incoming):
        max_probe_s = min(len(tail), len(stripped))
        for k in range(max_probe_s, 11, -1):
            if tail.endswith(stripped[:k]):
                return stripped[k:]
    return incoming


def _build_continuation_messages(
    base_messages: List[Dict[str, Any]],
    accumulated: str,
    tail_chars: int,
) -> List[Dict[str, Any]]:
    """Append bounded assistant tail anchor + strict continuation prompt without repeating prior output."""
    tail_anchor = accumulated[-tail_chars:] if len(accumulated) > tail_chars else accumulated
    return [
        *base_messages,
        {"role": "assistant", "content": tail_anchor},
        {
            "role": "user",
            "content": (
                "Continue directly from the exact character or line where you stopped above. "
                "Do not repeat prior headings, sentences, or preambles; output only the remaining content."
            ),
        },
    ]


class OllamaAdapter(AIAdapter):
    """Adapter for local or remote Ollama servers (chat, chat_stream, vision_chat, embeddings, health)."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        base = getattr(env, "ollama_base_url", None) or getattr(env, "ollama_url", None)
        self.base_url = (base_url or base or "http://localhost:11434").rstrip("/")
        if timeout is None:
            raw_timeout = os.getenv("PB_OLLAMA_TIMEOUT") or os.getenv("OM_OLLAMA_TIMEOUT") or "300"
            try:
                self.timeout = max(5.0, float(raw_timeout))
            except ValueError:
                self.timeout = 300.0
        else:
            self.timeout = float(timeout)
        self.transport = transport
        self.last_generation_meta: Dict[str, Any] = {}

    def _client(self, timeout: Optional[float] = None) -> httpx.AsyncClient:
        kwargs: Dict[str, Any] = {
            "timeout": self.timeout if timeout is None else float(timeout)
        }
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return httpx.AsyncClient(**kwargs)

    def _build_chat_payload(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        *,
        stream_mode: bool = False,
        **kwargs,
    ) -> Tuple[str, str, Dict[str, Any]]:
        """Build `/api/chat` model, URL, and payload honoring think/max-token env settings."""
        m = model or getattr(env, "ollama_model", None) or "llama3.2"
        url = f"{self.base_url}/api/chat"
        extra = dict(kwargs)
        extra.pop("stream", None)
        extra.pop("max_continuations", None)
        payload: Dict[str, Any] = {
            "model": m,
            "messages": messages,
            "stream": stream_mode,
            **extra,
        }
        if "think" not in payload:
            raw_think = (os.getenv("PB_OLLAMA_THINK") or os.getenv("OM_OLLAMA_THINK") or "").strip().lower()
            if raw_think in ("false", "0", "no", "off"):
                payload["think"] = False
            elif raw_think in ("true", "1", "yes", "on"):
                payload["think"] = True
        raw_max_tok = (os.getenv("PB_OLLAMA_MAX_TOKENS") or os.getenv("OM_OLLAMA_MAX_TOKENS") or "").strip()
        if raw_max_tok:
            try:
                max_tok = int(raw_max_tok)
                if max_tok > 0:
                    opts = dict(payload.get("options") or {})
                    opts.setdefault("num_predict", max_tok)
                    payload["options"] = opts
            except ValueError:
                pass
        return m, url, payload

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        **kwargs,
    ) -> str:
        """Execute `/api/chat` with automatic continuation when `done_reason == 'length'`."""
        max_continuations = _resolve_max_continuations(kwargs.get("max_continuations"))
        tail_chars = _resolve_continuation_tail_chars()
        accumulated = ""
        segments = 0
        continuations_used = 0
        last_done_reason = ""
        m = model or getattr(env, "ollama_model", None) or "llama3.2"

        self.last_generation_meta = {}
        try:
            for hop in range(max_continuations + 1):
                curr_messages = (
                    messages
                    if hop == 0
                    else _build_continuation_messages(messages, accumulated, tail_chars)
                )
                m, url, payload = self._build_chat_payload(
                    curr_messages, model=model, stream_mode=False, **kwargs
                )
                async with self._client() as client:
                    res = await client.post(url, json=payload)
                    if res.status_code != 200:
                        raise Exception(f"Ollama: {res.text}")
                    data = res.json()
                    msg = data.get("message") or {}
                    content = msg.get("content", "")
                    if not content and msg.get("thinking"):
                        content = msg.get("thinking", "")
                    done_reason = str(data.get("done_reason") or "").strip().lower()

                segments = hop + 1
                last_done_reason = done_reason
                if hop == 0:
                    accumulated = str(content or "")
                    added = accumulated
                else:
                    continuations_used = hop
                    added = _trim_continuation_overlap(accumulated, str(content or ""))
                    if added:
                        accumulated += added

                if done_reason != "length" or not added.strip() or hop >= max_continuations:
                    break

            self.last_generation_meta = {
                "segments": segments,
                "continuations_used": continuations_used,
                "done_reason": last_done_reason,
                "truncated": last_done_reason == "length",
                "output_chars": len(accumulated),
            }
            return accumulated
        except httpx.TimeoutException:
            self.last_generation_meta = {
                "segments": max(segments, 1),
                "continuations_used": continuations_used,
                "done_reason": last_done_reason or "timeout",
                "truncated": True,
                "output_chars": len(accumulated),
            }
            raise TimeoutError(
                f"Ollama request timed out after {self.timeout:.0f}s (model={m})"
            ) from None

    async def chat_stream(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        **kwargs,
    ) -> AsyncIterator[str]:
        """Stream assistant text chunks from Ollama `/api/chat`, auto-continuing on `done_reason == 'length'`."""
        max_continuations = _resolve_max_continuations(kwargs.get("max_continuations"))
        tail_chars = _resolve_continuation_tail_chars()
        accumulated = ""
        segments = 0
        continuations_used = 0
        last_done_reason = ""
        m = model or getattr(env, "ollama_model", None) or "llama3.2"

        self.last_generation_meta = {}
        try:
            for hop in range(max_continuations + 1):
                curr_messages = (
                    messages
                    if hop == 0
                    else _build_continuation_messages(messages, accumulated, tail_chars)
                )
                m, url, payload = self._build_chat_payload(
                    curr_messages, model=model, stream_mode=True, **kwargs
                )
                yielded_content = False
                thinking_parts: List[str] = []
                seg_parts: List[str] = []
                done_reason = ""
                overlap_buf = ""
                overlap_resolved = hop == 0

                async with self._client() as client:
                    async with client.stream("POST", url, json=payload) as res:
                        if res.status_code != 200:
                            err_bytes = await res.aread()
                            err_text = (
                                err_bytes.decode("utf-8", errors="replace")
                                if err_bytes
                                else (res.text or f"HTTP {res.status_code}")
                            )
                            raise Exception(f"Ollama: {err_text}")
                        async for line in res.aiter_lines():
                            raw = (line or "").strip()
                            if not raw:
                                continue
                            try:
                                chunk = json.loads(raw)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(chunk, dict):
                                continue
                            if chunk.get("error"):
                                raise Exception(f"Ollama: {chunk['error']}")
                            msg = chunk.get("message") or {}
                            if not isinstance(msg, dict):
                                msg = {}
                            content = str(msg.get("content") or "")
                            thinking = str(msg.get("thinking") or "")
                            if thinking:
                                thinking_parts.append(thinking)
                            if content:
                                if not overlap_resolved:
                                    overlap_buf += content
                                    if len(overlap_buf) >= 160 or chunk.get("done"):
                                        trimmed = _trim_continuation_overlap(accumulated, overlap_buf)
                                        overlap_buf = ""
                                        overlap_resolved = True
                                        if trimmed:
                                            yielded_content = True
                                            seg_parts.append(trimmed)
                                            yield trimmed
                                else:
                                    yielded_content = True
                                    seg_parts.append(content)
                                    yield content
                            if chunk.get("done"):
                                done_reason = str(chunk.get("done_reason") or "").strip().lower()
                                if not overlap_resolved and overlap_buf:
                                    trimmed = _trim_continuation_overlap(accumulated, overlap_buf)
                                    overlap_buf = ""
                                    overlap_resolved = True
                                    if trimmed:
                                        yielded_content = True
                                        seg_parts.append(trimmed)
                                        yield trimmed
                                if not yielded_content and thinking_parts:
                                    raw_think = "".join(thinking_parts)
                                    out_think = (
                                        _trim_continuation_overlap(accumulated, raw_think)
                                        if hop > 0
                                        else raw_think
                                    )
                                    if out_think:
                                        yielded_content = True
                                        seg_parts.append(out_think)
                                        yield out_think
                                break
                        else:
                            if not overlap_resolved and overlap_buf:
                                trimmed = _trim_continuation_overlap(accumulated, overlap_buf)
                                overlap_buf = ""
                                overlap_resolved = True
                                if trimmed:
                                    yielded_content = True
                                    seg_parts.append(trimmed)
                                    yield trimmed
                            if not yielded_content and thinking_parts:
                                raw_think = "".join(thinking_parts)
                                out_think = (
                                    _trim_continuation_overlap(accumulated, raw_think)
                                    if hop > 0
                                    else raw_think
                                )
                                if out_think:
                                    yielded_content = True
                                    seg_parts.append(out_think)
                                    yield out_think

                seg_text = "".join(seg_parts)
                accumulated += seg_text
                segments = hop + 1
                if hop > 0:
                    continuations_used = hop
                last_done_reason = done_reason
                self.last_generation_meta = {
                    "segments": segments,
                    "continuations_used": continuations_used,
                    "done_reason": last_done_reason,
                    "truncated": last_done_reason == "length",
                    "output_chars": len(accumulated),
                }

                if done_reason != "length" or not seg_text.strip() or hop >= max_continuations:
                    break
        except (asyncio.CancelledError, GeneratorExit):
            self.last_generation_meta = {
                "segments": max(segments, 1),
                "continuations_used": continuations_used,
                "done_reason": "aborted",
                "truncated": True,
                "output_chars": len(accumulated),
            }
            raise
        except httpx.TimeoutException:
            self.last_generation_meta = {
                "segments": max(segments, 1),
                "continuations_used": continuations_used,
                "done_reason": last_done_reason or "timeout",
                "truncated": True,
                "output_chars": len(accumulated),
            }
            raise TimeoutError(
                f"Ollama stream timed out after {self.timeout:.0f}s (model={m})"
            ) from None

    async def vision_chat(
        self,
        prompt: str,
        image_bytes_list: List[bytes],
        model: Optional[str] = None,
        **kwargs,
    ) -> str:
        """Send one or more raw images (base64-encoded) with a prompt to Ollama /api/chat."""
        m = model or getattr(env, "ollama_vision_model", None) or "qwen2.5vl:7b"
        encoded_images = [
            base64.b64encode(img).decode("ascii")
            for img in (image_bytes_list or [])
            if img
        ]
        message: Dict[str, Any] = {
            "role": "user",
            "content": prompt,
        }
        if encoded_images:
            message["images"] = encoded_images
        return await self.chat([message], model=m, **kwargs)

    async def check_health_and_models(self, timeout: float = 2.0) -> Dict[str, Any]:
        """Probe Ollama /api/tags and return reachability plus available/vision models."""
        url = f"{self.base_url}/api/tags"
        try:
            async with self._client(timeout=timeout) as client:
                res = await client.get(url)
                if res.status_code != 200:
                    return {
                        "reachable": False,
                        "base_url": self.base_url,
                        "models": [],
                        "vision_models": [],
                        "error": f"HTTP {res.status_code}: {res.text[:200]}",
                    }
                data = res.json() or {}
                raw_models = data.get("models") or []
                models = [
                    str(item["name"])
                    for item in raw_models
                    if isinstance(item, dict) and item.get("name")
                ]
                vision_models = [
                    name
                    for name in models
                    if any(hint in name.lower() for hint in _VISION_MODEL_HINTS)
                ]
                return {
                    "reachable": True,
                    "base_url": self.base_url,
                    "models": models,
                    "vision_models": vision_models,
                    "error": None,
                }
        except Exception as exc:
            return {
                "reachable": False,
                "base_url": self.base_url,
                "models": [],
                "vision_models": [],
                "error": str(exc),
            }

    async def embed(self, text: str, model: Optional[str] = None) -> List[float]:
        m = model or getattr(env, "ollama_embedding_model", None) or "nomic-embed-text"
        return (await self.embed_batch([text], m))[0]

    async def embed_batch(
        self,
        texts: List[str],
        model: Optional[str] = None,
        max_concurrency: int = 4,
    ) -> List[List[float]]:
        if not texts:
            return []
        m = model or getattr(env, "ollama_embedding_model", None) or "nomic-embed-text"
        url = f"{self.base_url}/api/embeddings"
        sem = asyncio.Semaphore(max(1, int(max_concurrency)))

        async with self._client() as client:
            async def _embed_one(text: str) -> List[float]:
                async with sem:
                    r = await client.post(url, json={"model": m, "prompt": text})
                    if r.status_code != 200:
                        raise Exception(f"Ollama Emb: {r.text}")
                    return r.json()["embedding"]

            return list(await asyncio.gather(*(_embed_one(t) for t in texts)))
