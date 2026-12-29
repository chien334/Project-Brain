# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Zero-dependency 4-stage local LLM context compactor for Project-Brain Gateway.

Keeps chat completion payloads safely within local inference context limits
(for example Mac Mini 64k / 65,536-token windows) while preserving core intent,
leading system/developer instructions, the initial user goal, the active recent
tail, and strict OpenAI ``assistant(tool_calls)`` <-> ``tool(tool_call_id)``
pairing invariants.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import math
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit

_TRUTHY_STRS = frozenset({"1", "true", "yes", "on"})
_FALSY_STRS = frozenset({"0", "false", "no", "off"})

DEFAULT_LOCAL_MAX_CONTEXT = 60000
DEFAULT_RESERVE_OUTPUT_TOKENS = 4096
HARD_LOCAL_CONTEXT_CAP = 64000
MIN_OUTPUT_TOKENS = 512
MIN_INPUT_BUDGET = 8000
DEFAULT_KEEP_TAIL = 6

_FIRST_USER_MAX_CHARS = 12000
_FIRST_USER_HEAD_CHARS = 7000
_FIRST_USER_TAIL_CHARS = 4000

_OLD_TOOL_MAX_CHARS = 1200
_OLD_TOOL_HEAD_CHARS = 550
_OLD_TOOL_TAIL_CHARS = 350

_MIDDLE_TURN_MAX_CHARS = 1800
_MIDDLE_TURN_HEAD_CHARS = 900
_MIDDLE_TURN_TAIL_CHARS = 450

_MAX_DIGEST_TOOLS = 12
_MAX_DIGEST_TOPICS = 4
_MAX_TOPIC_SNIPPET_CHARS = 64

_SCHEMA_FIELDS: Tuple[str, ...] = (
    "tools",
    "tool_choice",
    "functions",
    "function_call",
    "response_format",
)

_OPEN_THINK = "<think>"
_CLOSE_THINK = "</think>"
_OPEN_THINK_LEN = len(_OPEN_THINK)
_CLOSE_THINK_LEN = len(_CLOSE_THINK)
_ASCII_LOWER_TABLE = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
)
_INTERNAL_TLDS = frozenset({"local", "internal", "lan"})


@dataclass(frozen=True)
class CompactionResult:
    """Summary metadata describing whether and how a payload was compacted."""

    compacted: bool
    stage: int
    before_tokens: int
    after_tokens: int
    trimmed_tools: int
    folded_turns: int
    clamped_max_tokens: Optional[int]


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    low = raw.strip().lower()
    if low in _TRUTHY_STRS:
        return True
    if low in _FALSY_STRS:
        return False
    return default


def _parse_int_env(name: str, default: int, *, min_val: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    return max(min_val, val)


def _to_positive_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        iv = int(value)
    except (TypeError, ValueError):
        return None
    return iv if iv > 0 else None


def is_auto_compact_enabled() -> bool:
    """Return True when ``PB_GATEWAY_AUTO_COMPACT`` is enabled (default True)."""
    return _parse_bool_env("PB_GATEWAY_AUTO_COMPACT", True)


def get_local_max_context() -> int:
    """Return ``PB_GATEWAY_LOCAL_MAX_CONTEXT`` (default 60000)."""
    return _parse_int_env(
        "PB_GATEWAY_LOCAL_MAX_CONTEXT", DEFAULT_LOCAL_MAX_CONTEXT, min_val=1024
    )


def get_compact_reserve_output() -> int:
    """Return ``PB_GATEWAY_COMPACT_RESERVE_OUTPUT`` (default 4096)."""
    return _parse_int_env(
        "PB_GATEWAY_COMPACT_RESERVE_OUTPUT",
        DEFAULT_RESERVE_OUTPUT_TOKENS,
        min_val=MIN_OUTPUT_TOKENS,
    )


def is_local_upstream(base_url: str, *, local_only: bool = False) -> bool:
    """Return True if ``local_only`` is active or ``base_url`` targets loopback/LAN."""
    if local_only:
        return True
    if not base_url or not isinstance(base_url, str):
        return False
    try:
        host = (urlsplit(base_url.strip()).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or "." not in host:
        return True
    tld = host.rsplit(".", 1)[-1]
    if tld in _INTERNAL_TLDS:
        return True
    try:
        addr = ipaddress.ip_address(host.split("%", 1)[0])
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return bool(addr.is_loopback or addr.is_private)
    except ValueError:
        return False


def resolve_max_context_tokens(
    alias_context_length: Any,
    *,
    upstream_base_url: str = "",
    local_only: bool = False,
) -> int:
    """Resolve effective context limit for an upstream chat request.

    Uses ``alias_context_length`` when positive and ``<= 64000``. Otherwise,
    when the upstream is local/LAN (or ``local_only`` is True), caps at
    ``min(alias_context_length or local_cap, local_cap)`` where ``local_cap``
    comes from ``PB_GATEWAY_LOCAL_MAX_CONTEXT`` (default 60000).
    """
    raw_ctx = _to_positive_int(alias_context_length)
    local_cap = get_local_max_context()
    if raw_ctx is not None and raw_ctx <= HARD_LOCAL_CONTEXT_CAP:
        return raw_ctx
    if is_local_upstream(upstream_base_url, local_only=local_only):
        return min(raw_ctx, local_cap) if raw_ctx is not None else local_cap
    return raw_ctx if raw_ctx is not None else local_cap


def compaction_headers(result: CompactionResult) -> Dict[str, str]:
    """Return non-sensitive ``X-PB-Context-*`` response headers when compacted."""
    if not result.compacted:
        return {}
    return {
        "X-PB-Context-Compacted": "true",
        "X-PB-Context-Tokens-Before": str(int(result.before_tokens)),
        "X-PB-Context-Tokens-After": str(int(result.after_tokens)),
        "X-PB-Context-Stage": str(int(result.stage)),
    }


def _safe_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def estimate_tokens(text: Any) -> int:
    """Conservative token estimate (``ceil(len(str) / 3.2)``) for text/JSON."""
    if text is None:
        return 0
    if isinstance(text, str):
        raw = text
    else:
        raw = _safe_json(text)
    if not raw:
        return 0
    return math.ceil(len(raw) / 3.2)


def _estimate_message_tokens(msg: Mapping[str, Any]) -> int:
    if not isinstance(msg, Mapping):
        return 4 + estimate_tokens(msg)
    tokens = 4
    content = msg.get("content")
    if isinstance(content, str):
        tokens += estimate_tokens(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                tokens += estimate_tokens(part)
            elif isinstance(part, Mapping):
                ptype = str(part.get("type") or "")
                if ptype == "text" and isinstance(part.get("text"), str):
                    tokens += estimate_tokens(part["text"])
                else:
                    tokens += estimate_tokens(part)
            else:
                tokens += estimate_tokens(part)
    elif content is not None:
        tokens += estimate_tokens(content)

    for key in ("reasoning_content", "refusal", "name", "tool_call_id"):
        val = msg.get(key)
        if val:
            tokens += estimate_tokens(val)
    for key in ("tool_calls", "function_call"):
        val = msg.get(key)
        if val:
            tokens += estimate_tokens(val)
    return tokens


def _estimate_schema_tokens(payload: Mapping[str, Any]) -> int:
    tokens = 0
    for key in _SCHEMA_FIELDS:
        if key in payload and payload[key] is not None:
            tokens += estimate_tokens(payload[key])
    return tokens


def estimate_payload_tokens(payload: Mapping[str, Any]) -> int:
    """Conservatively estimate total prompt tokens including tool schemas."""
    if not isinstance(payload, Mapping):
        return 0
    tokens = _estimate_schema_tokens(payload)
    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            tokens += _estimate_message_tokens(msg)
    return tokens


def _extract_tool_call_ids(msg: Mapping[str, Any]) -> List[str]:
    ids: List[str] = []
    if str(msg.get("role") or "") != "assistant":
        return ids
    tool_calls = msg.get("tool_calls")
    if not isinstance(tool_calls, list):
        return ids
    for tc in tool_calls:
        if isinstance(tc, Mapping):
            tc_id = tc.get("id")
            if isinstance(tc_id, str) and tc_id:
                ids.append(tc_id)
    return ids


def _extract_tool_call_names(msg: Mapping[str, Any]) -> List[str]:
    names: List[str] = []
    tool_calls = msg.get("tool_calls")
    if isinstance(tool_calls, list):
        for tc in tool_calls:
            if not isinstance(tc, Mapping):
                continue
            fn = tc.get("function")
            if isinstance(fn, Mapping) and isinstance(fn.get("name"), str) and fn["name"].strip():
                names.append(fn["name"].strip())
    return names


def _find_anchors(messages: Sequence[Mapping[str, Any]], keep_tail: int = DEFAULT_KEEP_TAIL) -> Tuple[int, Optional[int], int]:
    """Return ``(lead_end, first_user_idx, tail_start)`` honoring tool-call atomicity."""
    n = len(messages)
    lead_end = 0
    while lead_end < n and str(messages[lead_end].get("role") or "") in ("system", "developer"):
        lead_end += 1

    first_user_idx: Optional[int] = None
    for idx in range(lead_end, n):
        if str(messages[idx].get("role") or "") == "user":
            first_user_idx = idx
            break

    # Map tool_call_id -> declaring assistant message index for backward tail expansion.
    decl_index_by_id: Dict[str, int] = {}
    for idx, msg in enumerate(messages):
        for tc_id in _extract_tool_call_ids(msg):
            decl_index_by_id.setdefault(tc_id, idx)

    tail_start = max(lead_end, n - max(0, keep_tail))

    # Expand tail_start backward so no tail tool response loses its declaring assistant,
    # and no legacy role=="function" message is split from its preceding assistant call.
    changed = True
    while changed and tail_start > lead_end:
        changed = False
        for idx in range(tail_start, n):
            msg = messages[idx]
            role = str(msg.get("role") or "")
            if role == "tool":
                tc_id = msg.get("tool_call_id")
                if isinstance(tc_id, str) and tc_id in decl_index_by_id:
                    decl_idx = decl_index_by_id[tc_id]
                    if decl_idx >= lead_end and decl_idx < tail_start:
                        tail_start = decl_idx
                        changed = True
            elif role == "function" and idx > lead_end:
                prev_idx = idx - 1
                while prev_idx >= lead_end and str(messages[prev_idx].get("role") or "") == "function":
                    prev_idx -= 1
                if (
                    prev_idx >= lead_end
                    and prev_idx < tail_start
                    and str(messages[prev_idx].get("role") or "") == "assistant"
                    and messages[prev_idx].get("function_call")
                ):
                    tail_start = prev_idx
                    changed = True

    return lead_end, first_user_idx, tail_start


def _compact_str(text: str, head_chars: int, tail_chars: int, label: str) -> str:
    omitted = len(text) - head_chars - tail_chars
    if omitted <= 0:
        return text
    return (
        f"{text[:head_chars]}"
        f"\n... [Project-Brain compacted {omitted} chars of {label}] ...\n"
        f"{text[-tail_chars:]}"
    )


def _compact_content_value(
    content: Any,
    *,
    max_chars: int,
    head_chars: int,
    tail_chars: int,
    label: str,
) -> Tuple[Any, bool]:
    if isinstance(content, str):
        if len(content) > max_chars:
            return _compact_str(content, head_chars, tail_chars, label), True
        return content, False
    if isinstance(content, list):
        text_indices = [
            i
            for i, part in enumerate(content)
            if isinstance(part, Mapping)
            and str(part.get("type") or "") == "text"
            and isinstance(part.get("text"), str)
        ]
        if not text_indices:
            return content, False
        combined = "".join(str(content[i]["text"]) for i in text_indices)
        if len(combined) <= max_chars:
            return content, False
        new_parts = [dict(p) if isinstance(p, Mapping) else p for p in content]
        compacted_text = _compact_str(combined, head_chars, tail_chars, label)
        new_parts[text_indices[0]]["text"] = compacted_text
        for idx in reversed(text_indices[1:]):
            del new_parts[idx]
        return new_parts, True
    return content, False


def _strip_think_blocks(text: str) -> str:
    """Strip ``<think>...</think>`` blocks in guaranteed O(n) time (no regex backtracking)."""
    if not text:
        return text
    folded = text.translate(_ASCII_LOWER_TABLE)
    if _OPEN_THINK not in folded:
        return text
    parts: List[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        start = folded.find(_OPEN_THINK, pos)
        if start == -1:
            parts.append(text[pos:])
            break
        end = folded.find(_CLOSE_THINK, start + _OPEN_THINK_LEN)
        if end == -1:
            # Preserve unclosed tail cleanly without quadratic scanning.
            parts.append(text[pos:])
            break
        if start > pos:
            parts.append(text[pos:start])
        after_close = end + _CLOSE_THINK_LEN
        while after_close < n and text[after_close].isspace():
            after_close += 1
        pos = after_close
    return "".join(parts)


def _strip_think_from_content(content: Any) -> Tuple[Any, bool]:
    if isinstance(content, str):
        if _OPEN_THINK not in content.translate(_ASCII_LOWER_TABLE):
            return content, False
        cleaned = _strip_think_blocks(content).strip()
        if cleaned != content.strip():
            return cleaned, True
        return content, False
    if isinstance(content, list):
        changed = False
        new_parts = []
        for part in content:
            if (
                isinstance(part, Mapping)
                and str(part.get("type") or "") == "text"
                and isinstance(part.get("text"), str)
                and _OPEN_THINK in part["text"].translate(_ASCII_LOWER_TABLE)
            ):
                cleaned = _strip_think_blocks(part["text"]).strip()
                if cleaned != part["text"].strip():
                    updated = dict(part)
                    updated["text"] = cleaned
                    new_parts.append(updated)
                    changed = True
                    continue
            new_parts.append(part)
        return (new_parts if changed else content), changed
    return content, False


def _extract_plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(p["text"])
            for p in content
            if isinstance(p, Mapping)
            and str(p.get("type") or "") == "text"
            and isinstance(p.get("text"), str)
        )
    return ""


def _build_turn_groups(
    messages: Sequence[Mapping[str, Any]],
    lead_end: int,
    tail_start: int,
) -> List[List[int]]:
    """Group middle indices atomically so tool calls and responses stay together."""
    if tail_start <= lead_end:
        return []

    parent: Dict[int, int] = {i: i for i in range(lead_end, tail_start)}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    decl_by_id: Dict[str, int] = {}
    for idx in range(lead_end, tail_start):
        msg = messages[idx]
        for tc_id in _extract_tool_call_ids(msg):
            decl_by_id.setdefault(tc_id, idx)

    for idx in range(lead_end, tail_start):
        msg = messages[idx]
        role = str(msg.get("role") or "")
        if role == "tool":
            tc_id = msg.get("tool_call_id")
            if isinstance(tc_id, str) and tc_id in decl_by_id:
                union(decl_by_id[tc_id], idx)
        elif role == "function" and idx > lead_end:
            prev_idx = idx - 1
            while prev_idx >= lead_end and str(messages[prev_idx].get("role") or "") == "function":
                prev_idx -= 1
            if (
                prev_idx >= lead_end
                and str(messages[prev_idx].get("role") or "") == "assistant"
                and messages[prev_idx].get("function_call")
            ):
                union(prev_idx, idx)

    grouped: Dict[int, List[int]] = {}
    for idx in range(lead_end, tail_start):
        root = find(idx)
        grouped.setdefault(root, []).append(idx)

    groups = list(grouped.values())
    groups.sort(key=lambda g: g[0])
    return groups


def _update_digest_stats(
    msg: Mapping[str, Any],
    tools_seen: List[str],
    tools_set: Set[str],
    topics_seen: List[str],
) -> None:
    if len(tools_seen) < _MAX_DIGEST_TOOLS:
        for name in _extract_tool_call_names(msg):
            if name not in tools_set:
                tools_set.add(name)
                tools_seen.append(name)
                if len(tools_seen) >= _MAX_DIGEST_TOOLS:
                    break
        msg_role = str(msg.get("role") or "")
        if msg_role in ("tool", "function") and len(tools_seen) < _MAX_DIGEST_TOOLS:
            tname = msg.get("name")
            if isinstance(tname, str) and tname.strip() and tname.strip() not in tools_set:
                clean_name = tname.strip()
                tools_set.add(clean_name)
                tools_seen.append(clean_name)

    if len(topics_seen) < _MAX_DIGEST_TOPICS and str(msg.get("role") or "") == "user":
        raw_txt = " ".join(_extract_plain_text(msg.get("content")).split())
        if raw_txt:
            snippet = raw_txt[:_MAX_TOPIC_SNIPPET_CHARS]
            if len(raw_txt) > _MAX_TOPIC_SNIPPET_CHARS:
                snippet += "..."
            topics_seen.append(snippet)


def _format_digest_message(
    folded_count: int,
    max_context_tokens: int,
    tools_seen: Sequence[str],
    topics_seen: Sequence[str],
) -> Dict[str, Any]:
    parts: List[str] = []
    if tools_seen:
        parts.append("tools=" + ", ".join(tools_seen))
    if topics_seen:
        parts.append("topics=" + "; ".join(topics_seen))
    detail = " | ".join(parts) if parts else "earlier conversation turns"
    return {
        "role": "user",
        "content": (
            f"[Project-Brain Context Summary — {folded_count} earlier turns compacted "
            f"to stay within {max_context_tokens}-token local LLM limit. "
            f"Key tools/topics touched: {detail}]"
        ),
    }


def _requested_max_tokens(payload: Mapping[str, Any]) -> Tuple[Optional[int], List[str]]:
    present_keys: List[str] = []
    vals: List[int] = []
    for key in ("max_completion_tokens", "max_tokens"):
        if key in payload:
            iv = _to_positive_int(payload.get(key))
            if iv is not None:
                present_keys.append(key)
                vals.append(iv)
    return (max(vals) if vals else None), present_keys


def _apply_stage4_clamp(
    payload: Dict[str, Any],
    *,
    after_tokens: int,
    max_context_tokens: int,
) -> Optional[int]:
    requested, keys = _requested_max_tokens(payload)
    if requested is None or not keys:
        return None
    if after_tokens + requested <= max_context_tokens:
        return None
    allowed = max(MIN_OUTPUT_TOKENS, max_context_tokens - after_tokens)
    if requested <= allowed:
        return None
    for key in keys:
        iv = _to_positive_int(payload.get(key))
        if iv is not None and iv > allowed:
            payload[key] = allowed
    return allowed


def _compute_input_budget(
    max_context_tokens: int,
    reserve_output_tokens: int,
    requested_max_tokens: Optional[int],
) -> int:
    effective_reserve = max(MIN_OUTPUT_TOKENS, int(reserve_output_tokens))
    if requested_max_tokens is not None:
        # Honor larger requested outputs up to a bounded share so Stage 4 can
        # clamp extreme client defaults (e.g. 32k) instead of prematurely folding.
        cap_reserve = max(effective_reserve, min(8192, max_context_tokens // 4))
        effective_reserve = min(max(effective_reserve, requested_max_tokens), cap_reserve)
    if max_context_tokens <= MIN_INPUT_BUDGET + MIN_OUTPUT_TOKENS:
        return max(MIN_OUTPUT_TOKENS, max_context_tokens - min(effective_reserve, max_context_tokens // 2))
    return max(MIN_INPUT_BUDGET, max_context_tokens - effective_reserve)


def compact_chat_payload(
    payload: Mapping[str, Any],
    *,
    max_context_tokens: int = DEFAULT_LOCAL_MAX_CONTEXT,
    reserve_output_tokens: int = DEFAULT_RESERVE_OUTPUT_TOKENS,
    keep_tail: int = DEFAULT_KEEP_TAIL,
) -> Tuple[Dict[str, Any], CompactionResult]:
    """Deterministically compact an OpenAI chat payload to fit ``max_context_tokens``.

    Never mutates the caller's ``payload`` object. Preserves leading
    ``system``/``developer`` messages, the initial ``user`` message (trimmed
    only above 12,000 chars when compacting), the protected recent tail, and
    strict ``assistant(tool_calls)`` <-> ``tool(tool_call_id)`` pairing.
    """
    eff_max_ctx = max(1024, int(max_context_tokens))
    eff_reserve = max(MIN_OUTPUT_TOKENS, int(reserve_output_tokens))
    before_tokens = estimate_payload_tokens(payload)
    requested_max, _ = _requested_max_tokens(payload)
    input_budget = _compute_input_budget(eff_max_ctx, eff_reserve, requested_max)

    # Stage 0: Under input budget — do not mutate messages; only apply Stage 4 clamp if needed.
    messages = payload.get("messages")
    if before_tokens <= input_budget or not isinstance(messages, list) or not messages:
        working = dict(payload)
        clamped = _apply_stage4_clamp(
            working, after_tokens=before_tokens, max_context_tokens=eff_max_ctx
        )
        if clamped is not None:
            return working, CompactionResult(
                compacted=True,
                stage=4,
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                trimmed_tools=0,
                folded_turns=0,
                clamped_max_tokens=clamped,
            )
        return working, CompactionResult(
            compacted=False,
            stage=0,
            before_tokens=before_tokens,
            after_tokens=before_tokens,
            trimmed_tools=0,
            folded_turns=0,
            clamped_max_tokens=None,
        )

    working = copy.deepcopy(dict(payload))
    msgs: List[Dict[str, Any]] = working["messages"]
    schema_tokens = _estimate_schema_tokens(working)
    msg_tokens: List[int] = [_estimate_message_tokens(m) for m in msgs]
    current_tokens = schema_tokens + sum(msg_tokens)

    lead_end, first_user_idx, tail_start = _find_anchors(msgs, keep_tail=keep_tail)

    trimmed_tools = 0
    folded_turns = 0
    highest_stage = 0

    # Stage 1: Prune old tool-result fluff outside the protected recent tail
    # (and cap an individually massive initial user prompt > 12,000 chars).
    stage1_mutated = False
    if first_user_idx is not None and first_user_idx < tail_start:
        fu_msg = msgs[first_user_idx]
        new_content, changed = _compact_content_value(
            fu_msg.get("content"),
            max_chars=_FIRST_USER_MAX_CHARS,
            head_chars=_FIRST_USER_HEAD_CHARS,
            tail_chars=_FIRST_USER_TAIL_CHARS,
            label="initial prompt",
        )
        if changed:
            fu_msg["content"] = new_content
            new_tok = _estimate_message_tokens(fu_msg)
            current_tokens += new_tok - msg_tokens[first_user_idx]
            msg_tokens[first_user_idx] = new_tok
            stage1_mutated = True

    for idx in range(lead_end, tail_start):
        msg = msgs[idx]
        if str(msg.get("role") or "") != "tool":
            continue
        new_content, changed = _compact_content_value(
            msg.get("content"),
            max_chars=_OLD_TOOL_MAX_CHARS,
            head_chars=_OLD_TOOL_HEAD_CHARS,
            tail_chars=_OLD_TOOL_TAIL_CHARS,
            label="earlier tool output",
        )
        if changed:
            msg["content"] = new_content
            new_tok = _estimate_message_tokens(msg)
            current_tokens += new_tok - msg_tokens[idx]
            msg_tokens[idx] = new_tok
            trimmed_tools += 1
            stage1_mutated = True

    if stage1_mutated:
        highest_stage = 1

    # Stage 2: Strip old reasoning blocks & trim verbose middle user/assistant turns.
    if current_tokens > input_budget:
        stage2_mutated = False
        for idx in range(lead_end, tail_start):
            if idx == first_user_idx:
                continue
            msg = msgs[idx]
            role = str(msg.get("role") or "")
            if role not in ("assistant", "user"):
                continue
            mutated_this = False
            if role == "assistant":
                if msg.get("reasoning_content"):
                    msg.pop("reasoning_content", None)
                    mutated_this = True
                new_content, think_stripped = _strip_think_from_content(msg.get("content"))
                if think_stripped:
                    if isinstance(new_content, str) and not new_content and not msg.get("tool_calls"):
                        new_content = "[reasoning omitted]"
                    msg["content"] = new_content
                    mutated_this = True
            new_content, trimmed = _compact_content_value(
                msg.get("content"),
                max_chars=_MIDDLE_TURN_MAX_CHARS,
                head_chars=_MIDDLE_TURN_HEAD_CHARS,
                tail_chars=_MIDDLE_TURN_TAIL_CHARS,
                label="earlier turn",
            )
            if trimmed:
                msg["content"] = new_content
                mutated_this = True
            if mutated_this:
                new_tok = _estimate_message_tokens(msg)
                current_tokens += new_tok - msg_tokens[idx]
                msg_tokens[idx] = new_tok
                stage2_mutated = True
        if stage2_mutated:
            highest_stage = 2

    # Stage 3: Iteratively fold oldest middle turn-groups into 1 crisp digest message.
    if current_tokens > input_budget and tail_start > lead_end:
        groups = _build_turn_groups(msgs, lead_end, tail_start)
        foldable_groups = [
            g for g in groups if first_user_idx is None or first_user_idx not in g
        ]
        if foldable_groups:
            pre_stage3_tokens = current_tokens
            removed_indices: Set[int] = set()
            tools_seen: List[str] = []
            tools_set: Set[str] = set()
            topics_seen: List[str] = []
            digest_tokens = 0
            folded_count = 0

            for group in foldable_groups:
                if current_tokens <= input_budget:
                    break
                group_removed_tok = 0
                for idx in group:
                    removed_indices.add(idx)
                    group_removed_tok += msg_tokens[idx]
                    _update_digest_stats(msgs[idx], tools_seen, tools_set, topics_seen)
                folded_count += len(group)
                digest_msg = _format_digest_message(
                    folded_count, eff_max_ctx, tools_seen, topics_seen
                )
                new_digest_tok = _estimate_message_tokens(digest_msg)
                current_tokens = current_tokens - group_removed_tok - digest_tokens + new_digest_tok
                digest_tokens = new_digest_tok

            if folded_count > 0 and (folded_count >= 2 or current_tokens < pre_stage3_tokens):
                digest_msg = _format_digest_message(
                    folded_count, eff_max_ctx, tools_seen, topics_seen
                )
                insert_after = (
                    first_user_idx
                    if first_user_idx is not None and first_user_idx < tail_start
                    else None
                )
                rebuilt: List[Dict[str, Any]] = []
                digest_inserted = False
                for idx in range(len(msgs)):
                    if idx in removed_indices:
                        continue
                    if not digest_inserted and insert_after is None and idx == lead_end:
                        rebuilt.append(digest_msg)
                        digest_inserted = True
                    rebuilt.append(msgs[idx])
                    if not digest_inserted and insert_after is not None and idx == insert_after:
                        rebuilt.append(digest_msg)
                        digest_inserted = True
                if not digest_inserted:
                    rebuilt.insert(min(lead_end, len(rebuilt)), digest_msg)
                working["messages"] = rebuilt
                folded_turns = folded_count
                highest_stage = 3

    after_tokens = estimate_payload_tokens(working)

    # Stage 4: Ensure after_tokens + max_tokens <= max_context_tokens.
    clamped = _apply_stage4_clamp(
        working, after_tokens=after_tokens, max_context_tokens=eff_max_ctx
    )
    if highest_stage > 0:
        final_stage = highest_stage
        compacted = True
    elif clamped is not None:
        final_stage = 4
        compacted = True
    else:
        final_stage = 0
        compacted = False

    return working, CompactionResult(
        compacted=compacted,
        stage=final_stage,
        before_tokens=before_tokens,
        after_tokens=after_tokens,
        trimmed_tools=trimmed_tools,
        folded_turns=folded_turns,
        clamped_max_tokens=clamped,
    )


__all__ = [
    "CompactionResult",
    "DEFAULT_KEEP_TAIL",
    "DEFAULT_LOCAL_MAX_CONTEXT",
    "DEFAULT_RESERVE_OUTPUT_TOKENS",
    "HARD_LOCAL_CONTEXT_CAP",
    "MIN_INPUT_BUDGET",
    "MIN_OUTPUT_TOKENS",
    "compact_chat_payload",
    "compaction_headers",
    "estimate_payload_tokens",
    "estimate_tokens",
    "get_compact_reserve_output",
    "get_local_max_context",
    "is_auto_compact_enabled",
    "is_local_upstream",
    "resolve_max_context_tokens",
]
