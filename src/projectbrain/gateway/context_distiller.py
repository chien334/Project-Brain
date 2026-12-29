# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Zero-LLM-call, pure-CPU 4-stage Smart Context Distillation engine for GES Gateway.

Optimizes outbound OpenAI ``/v1/chat/completions`` payloads for weak / low-VRAM
air-gapped local LLMs (e.g., 8GB-16GB VRAM running 8k-24k context windows)
strictly *after* DLP preflight and *before* the 60k/64k ``context_compactor``
safety net:

- **Stage 0 (Noise & Boilerplate Stripping):** ANSI CSI/OSC escape codes,
  carriage-return (``\\r``) progress bar overwrite spam, consecutive identical
  log lines (``>= 3`` repeats), stale ``<think>...</think>`` blocks &
  ``reasoning_content`` in assistant turns outside the protected recent tail,
  and runs of ``>= 4`` consecutive blank lines.
- **Stage 1 (Duplicate Tool / File Read Deduplication):** Correlates each
  ``role == "tool"`` message via ``tool_call_id`` to its declaring
  ``assistant.tool_calls[]`` signature ``(name, canonical_args_json)`` (with
  fallback to ``(tool_name, sha256(normalized_content))``). Retains ONLY the
  latest occurrence verbatim and collapses earlier duplicates to a compact
  placeholder while preserving 100% of ``assistant(tool_calls)`` <->
  ``tool(tool_call_id)`` pairing invariants (``INV-CTX-01``).
- **Stage 2 (Query-Aware Lexical + Symbol Relevance Pruning):** Runs when
  estimated tokens exceed the profile's ``target_input_tokens``. Protects
  leading ``system``/``developer`` messages, initial user goal, and the active
  recent tail (``keep_tail = 4``, expanded backward for tool-call atomicity),
  retaining ``±3`` line windows around matched lexical/symbol lines in older
  middle outputs and collapsing unrelated boilerplate until under budget.
- **Stage 3 (Opt-In Project-Brain KB Auto-Enrichment):** Disabled by default.
  Enforces strict ACL eligibility (blocking ``portal:only``, ``client``,
  ``auditor``, missing ``project_id``, and callers lacking knowledge read
  capabilities), 250ms timeout fail-open execution, delimiter stripping,
  mandatory ``dlp.mask_text`` sanitization, and strict token budget capping
  (``250..2500`` tokens).
"""

from __future__ import annotations

import concurrent.futures
import copy
import hashlib
import json
import logging
import os
import re
import threading
import unicodedata
from dataclasses import dataclass
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

from .context_compactor import (
    _estimate_message_tokens,
    _estimate_schema_tokens,
    _extract_plain_text,
    _extract_tool_call_ids,
    _find_anchors,
    _strip_think_from_content,
    estimate_payload_tokens,
    estimate_tokens,
)
from .dlp import CustomPattern, mask_text

logger = logging.getLogger("gateway.context_distiller")

# =====================================================================
# Public Constants & Profiles
# =====================================================================

VALID_PROFILES: frozenset[str] = frozenset({"off", "balanced", "weak_local", "custom"})
PROFILE_ALIASES: Dict[str, str] = {"low_vram": "weak_local"}

MIN_TARGET_TOKENS: int = 4000
MAX_TARGET_TOKENS: int = 60000
DEFAULT_CUSTOM_TARGET_TOKENS: int = 12000

MIN_ENRICH_MAX_TOKENS: int = 250
MAX_ENRICH_MAX_TOKENS: int = 2500
DEFAULT_ENRICH_MAX_TOKENS: int = 1500
DEFAULT_KEEP_TAIL: int = 4
DEFAULT_ENRICH_TIMEOUT_MS: int = 250

PROFILE_DEFAULT_TARGETS: Dict[str, Optional[int]] = {
    "off": None,
    "balanced": 24000,
    "weak_local": 12000,
    "custom": DEFAULT_CUSTOM_TARGET_TOKENS,
}
PROFILE_TARGET_TOKENS: Dict[str, Optional[int]] = PROFILE_DEFAULT_TARGETS

ENRICH_ALLOWED_CAPABILITIES: frozenset[str] = frozenset(
    {"doc:read", "doc:read_approved", "code:read", "copilot:ask"}
)
ENRICH_BLOCKED_ROLES: frozenset[str] = frozenset({"client", "auditor"})

_TRUTHY_STRS: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY_STRS: frozenset[str] = frozenset({"0", "false", "no", "off"})

# =====================================================================
# Compiled Linear-Time Regexes (ReDoS-Safe)
# =====================================================================

_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_EXCESS_BLANK_LINES_RE = re.compile(r"(?:[ \t]*\n){4,}")

_FILENAME_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])/?[A-Za-z0-9_.-]{1,80}(?:/[A-Za-z0-9_.-]{1,80}){0,8}\.(?:py|js|ts|tsx|jsx|go|rs|java|kt|sql|md|json|yaml|yml|toml|html|css|sh|c|cpp|h|hpp)\b"
)
_SNAKE_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*_[A-Za-z0-9_]+\b")
_CAMEL_IDENT_RE = re.compile(
    r"\b(?:[a-z]+[A-Z][A-Za-z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)\b"
)
_BACKTICK_TOKEN_RE = re.compile(r"`([^`\n]{2,80})`")
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_WORD_TOKEN_RE = re.compile(r"[a-z0-9\u00c0-\u024f\u1e00-\u1eff]{3,}", re.UNICODE)

_DELIMITER_MAX_PASSES: int = 8
_DELIMITER_TAG_RE = re.compile(
    r"</?\s{0,8}(?:pb_[A-Za-z0-9_:-]{0,64}|system|developer|assistant|tool|user|prompt)(?![A-Za-z0-9])[^<>\n]{0,120}>",
    re.IGNORECASE,
)
_FORBIDDEN_TAG_PREFIX_RE = re.compile(
    r"<(/?\s{0,8}(?:pb_|system|developer|assistant|tool|user|prompt)[^<>\n]{0,120})(>?)",
    re.IGNORECASE,
)
_SAFE_ATTR_RE = re.compile(r"[^A-Za-z0-9._:/-]+")

_SUPERSEDED_PREFIX = "[Project-Brain distilled: superseded by newer tool output at turn #"
_DISTILLED_OMIT_MARKER = "[Project-Brain distilled:"

_STOPWORDS: frozenset[str] = frozenset(
    {
        # English
        "the", "and", "for", "that", "with", "this", "from", "are", "was",
        "were", "have", "has", "had", "not", "but", "you", "your", "can",
        "could", "would", "should", "will", "into", "about", "there", "their",
        "them", "then", "than", "what", "when", "where", "which", "while",
        "how", "why", "who", "all", "any", "some", "more", "most", "just",
        "only", "also", "very", "please", "help", "need", "want", "make",
        "check", "look", "see", "get", "set", "use", "using", "used",
        # Vietnamese (diacritic-folded)
        "cho", "cua", "cac", "voi", "nhung", "trong", "duoc", "khong", "mot",
        "nay", "khi", "neu", "hay", "giup", "toi", "ban", "anh", "chi",
        "nhu", "the", "nao", "tai", "sao", "day", "lam", "xem", "kiem",
        "tra", "can", "phai", "dang", "roi", "nhe", "nha",
    }
)

# Bounded shared daemon executor for Stage 3 timeout isolation (never blocks
# callers when a slow KB call exceeds 250ms).
_ENRICH_EXECUTOR_LOCK = threading.Lock()
_ENRICH_EXECUTOR: Optional[concurrent.futures.ThreadPoolExecutor] = None


def _get_enrich_executor() -> concurrent.futures.ThreadPoolExecutor:
    global _ENRICH_EXECUTOR
    if _ENRICH_EXECUTOR is None:
        with _ENRICH_EXECUTOR_LOCK:
            if _ENRICH_EXECUTOR is None:
                _ENRICH_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
                    max_workers=4,
                    thread_name_prefix="pb-ctx-enrich",
                )
    return _ENRICH_EXECUTOR


# =====================================================================
# Data Contract & Profile Helpers
# =====================================================================


@dataclass(frozen=True)
class DistillationResult:
    """Telemetry and status summary for a Smart Context Distillation pass."""

    distilled: bool
    profile: str  # "off" | "balanced" | "weak_local" | "custom"
    target_tokens: Optional[int]
    before_tokens: int
    after_tokens: int
    saved_pct: float  # 0.0..100.0 rounded to 1 decimal
    deduped_tools: int
    pruned_messages: int
    noise_chars_removed: int
    enriched: bool
    enriched_tokens: int
    enrich_skipped_reason: Optional[str] = None


def normalize_profile(profile: Optional[str]) -> str:
    """Canonicalize profile string; map ``low_vram`` -> ``weak_local``, invalid -> ``off``."""
    raw = str(profile or "").strip().lower()
    if not raw:
        return "off"
    mapped = PROFILE_ALIASES.get(raw, raw)
    return mapped if mapped in VALID_PROFILES else "off"


def _parse_int_optional(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def resolve_profile_target_tokens(
    profile: Optional[str],
    target_input_tokens: Optional[int] = None,
) -> Optional[int]:
    """Return effective target input token budget for a profile.

    - ``off`` -> ``None``
    - ``balanced`` -> ``24000``
    - ``weak_local`` (alias ``low_vram``) -> ``12000``
    - ``custom`` -> ``target_input_tokens`` clamped to ``4000..60000``
      (defaults to ``12000`` when unspecified/invalid).
    """
    canon = normalize_profile(profile)
    if canon == "off":
        return None
    if canon == "balanced":
        return PROFILE_DEFAULT_TARGETS["balanced"]
    if canon == "weak_local":
        return PROFILE_DEFAULT_TARGETS["weak_local"]
    # canon == "custom"
    parsed = _parse_int_optional(target_input_tokens)
    if parsed is None:
        return DEFAULT_CUSTOM_TARGET_TOKENS
    return max(MIN_TARGET_TOKENS, min(MAX_TARGET_TOKENS, parsed))


def clamp_enrich_max_tokens(value: Any) -> int:
    """Clamp Stage 3 KB enrichment budget strictly to ``250..2500`` tokens."""
    parsed = _parse_int_optional(value)
    if parsed is None:
        return DEFAULT_ENRICH_MAX_TOKENS
    return max(MIN_ENRICH_MAX_TOKENS, min(MAX_ENRICH_MAX_TOKENS, parsed))


def distillation_headers(result: DistillationResult) -> Dict[str, str]:
    """Build the 7 non-sensitive ``X-PB-Context-*`` HTTP response headers."""
    saved = max(0.0, min(100.0, float(result.saved_pct)))
    return {
        "X-PB-Context-Distilled": "true" if result.distilled else "false",
        "X-PB-Context-Profile": normalize_profile(result.profile),
        "X-PB-Context-Tokens-Before": str(max(0, int(result.before_tokens))),
        "X-PB-Context-Tokens-After": str(max(0, int(result.after_tokens))),
        "X-PB-Context-Saved-Pct": f"{saved:.1f}",
        "X-PB-Context-Deduped-Tools": str(max(0, int(result.deduped_tools))),
        "X-PB-Context-Enriched": "true" if result.enriched else "false",
    }


def _compute_saved_pct(before_tokens: int, after_tokens: int) -> float:
    if before_tokens <= 0 or after_tokens >= before_tokens:
        return 0.0
    pct = ((before_tokens - after_tokens) / before_tokens) * 100.0
    return round(max(0.0, min(100.0, pct)), 1)


# =====================================================================
# Stage 0: Noise & Boilerplate Stripping
# =====================================================================


def _clean_text_stage0(text: str) -> Tuple[str, int]:
    """Strip ANSI/OSC escapes, CR progress spam, >=3 repeated lines, >=4 blank lines."""
    if not text:
        return text, 0

    orig_len = len(text)
    cleaned = text

    # 1. Strip ANSI OSC & CSI escape codes.
    if "\x1b" in cleaned:
        cleaned = _ANSI_OSC_RE.sub("", cleaned)
        cleaned = _ANSI_CSI_RE.sub("", cleaned)

    # 2. Normalize CRLF, then resolve carriage-return progress overwrite spam.
    if "\r" in cleaned:
        cleaned = cleaned.replace("\r\n", "\n")
        if "\r" in cleaned:
            cr_lines: List[str] = []
            for raw_line in cleaned.split("\n"):
                if "\r" in raw_line:
                    segments = [seg for seg in raw_line.split("\r") if seg]
                    cr_lines.append(segments[-1] if segments else "")
                else:
                    cr_lines.append(raw_line)
            cleaned = "\n".join(cr_lines)

    # 3. Collapse consecutive identical non-empty lines (>= 3 repeats).
    if "\n" in cleaned:
        lines = cleaned.split("\n")
        if len(lines) >= 3:
            out_lines: List[str] = []
            idx = 0
            total_lines = len(lines)
            while idx < total_lines:
                line = lines[idx]
                key = line.rstrip()
                if key:
                    run_end = idx + 1
                    while run_end < total_lines and lines[run_end].rstrip() == key:
                        run_end += 1
                    run_len = run_end - idx
                    if run_len >= 3:
                        out_lines.append(line)
                        out_lines.append(f"... [repeated {run_len - 1} lines]")
                        idx = run_end
                        continue
                out_lines.append(line)
                idx += 1
            cleaned = "\n".join(out_lines)

    # 4. Collapse runs of >= 4 consecutive blank lines (newlines) into "\n\n".
    if "\n\n\n\n" in cleaned or "\n " in cleaned or "\n\t" in cleaned:
        cleaned = _EXCESS_BLANK_LINES_RE.sub("\n\n", cleaned)

    removed = max(0, orig_len - len(cleaned))
    if cleaned == text:
        return text, 0
    return cleaned, removed


def _apply_stage0_to_content(content: Any) -> Tuple[Any, int, bool]:
    """Apply Stage 0 cleaning safely to string or OpenAI multi-part content."""
    if isinstance(content, str):
        cleaned, removed = _clean_text_stage0(content)
        return cleaned, removed, (cleaned != content)
    if isinstance(content, list):
        changed = False
        total_removed = 0
        new_parts: List[Any] = []
        for part in content:
            if (
                isinstance(part, Mapping)
                and str(part.get("type") or "") == "text"
                and isinstance(part.get("text"), str)
            ):
                cleaned, removed = _clean_text_stage0(part["text"])
                if cleaned != part["text"]:
                    updated = dict(part)
                    updated["text"] = cleaned
                    new_parts.append(updated)
                    total_removed += removed
                    changed = True
                    continue
            new_parts.append(part)
        return (new_parts if changed else content), total_removed, changed
    return content, 0, False


def _run_stage0(
    msgs: List[Dict[str, Any]],
    lead_end: int,
    tail_start: int,
) -> Tuple[int, bool]:
    """Run Stage 0 across non-system messages; strip stale reasoning outside tail."""
    noise_removed = 0
    mutated = False

    for idx in range(lead_end, len(msgs)):
        msg = msgs[idx]
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        if role in ("system", "developer"):
            continue

        # Strip stale <think>...</think> and reasoning_content on non-tail assistant turns.
        if role == "assistant" and idx < tail_start:
            rc = msg.get("reasoning_content")
            if rc:
                noise_removed += len(str(rc))
                msg.pop("reasoning_content", None)
                mutated = True

            before_plain_len = len(_extract_plain_text(msg.get("content")))
            new_content, think_stripped = _strip_think_from_content(msg.get("content"))
            if think_stripped:
                if isinstance(new_content, str) and not new_content and not msg.get("tool_calls"):
                    new_content = "[reasoning omitted]"
                msg["content"] = new_content
                after_plain_len = len(_extract_plain_text(new_content))
                noise_removed += max(0, before_plain_len - after_plain_len)
                mutated = True

        # Strip ANSI, CR progress spam, repeated log lines, and excessive blank lines.
        new_content, removed_chars, changed = _apply_stage0_to_content(msg.get("content"))
        if changed:
            msg["content"] = new_content
            noise_removed += removed_chars
            mutated = True

    return noise_removed, mutated


# =====================================================================
# Stage 1: Duplicate Tool / File Read Deduplication
# =====================================================================


def _canonicalize_tool_args(raw_args: Any) -> str:
    if raw_args is None:
        return ""
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return ""
        try:
            parsed = json.loads(stripped)
            return json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        except ValueError:
            return " ".join(stripped.split())
    try:
        return json.dumps(
            raw_args,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
    except Exception:
        return str(raw_args)


def _replace_message_text_content(content: Any, replacement: str) -> Any:
    """Replace textual content cleanly while preserving non-text parts in multi-part lists."""
    if isinstance(content, list):
        non_text = [
            part
            for part in content
            if not (
                isinstance(part, Mapping)
                and str(part.get("type") or "") == "text"
                and isinstance(part.get("text"), str)
            )
        ]
        if non_text:
            return [{"type": "text", "text": replacement}, *non_text]
        return [{"type": "text", "text": replacement}]
    return replacement


def _run_stage1_dedup_tools(msgs: List[Dict[str, Any]]) -> Tuple[int, bool]:
    """Deduplicate repeated tool / file reads while keeping latest occurrence verbatim.

    Preserves 100% of ``role == "tool"`` messages and ``tool_call_id`` bindings.
    """
    # Map tool_call_id -> (function_name, canonical_args_json) from assistant.tool_calls
    call_sig_by_id: Dict[str, Tuple[str, str]] = {}
    for msg in msgs:
        if not isinstance(msg, Mapping) or str(msg.get("role") or "") != "assistant":
            continue
        tool_calls = msg.get("tool_calls")
        if not isinstance(tool_calls, list):
            continue
        for tc in tool_calls:
            if not isinstance(tc, Mapping):
                continue
            tc_id = tc.get("id")
            if not isinstance(tc_id, str) or not tc_id:
                continue
            fn = tc.get("function")
            if not isinstance(fn, Mapping):
                continue
            fn_name = str(fn.get("name") or "").strip()
            if not fn_name:
                continue
            canon_args = _canonicalize_tool_args(fn.get("arguments"))
            call_sig_by_id[tc_id] = (fn_name, canon_args)

    # Track occurrences by signature: primary (call sig) and secondary (content hash)
    call_occurrences: Dict[Tuple[str, str], List[int]] = {}
    hash_occurrences: Dict[Tuple[str, str], List[int]] = {}
    tool_plain_by_idx: Dict[int, str] = {}

    for idx, msg in enumerate(msgs):
        if not isinstance(msg, Mapping) or str(msg.get("role") or "") != "tool":
            continue
        plain = _extract_plain_text(msg.get("content"))
        tool_plain_by_idx[idx] = plain
        if plain.strip().startswith(_SUPERSEDED_PREFIX):
            continue

        tc_id = msg.get("tool_call_id")
        resolved_sig = call_sig_by_id.get(tc_id) if isinstance(tc_id, str) else None
        tool_name = (
            resolved_sig[0]
            if resolved_sig is not None
            else str(msg.get("name") or "").strip()
        )

        if resolved_sig is not None:
            call_occurrences.setdefault(resolved_sig, []).append(idx)

        # Fallback / identical-output signature: (tool_name, sha256(normalized_content)).
        # Always used when call args are unavailable; also catches identical substantial
        # outputs (e.g. repeated git diff / grep after Stage 0 cleanup) while ignoring
        # short generic acks like "ok" / "success" across distinct tool calls.
        norm_text = " ".join(plain.split())
        is_substantial_output = len(norm_text) >= 64 or (
            "\n" in plain and len(norm_text) >= 40
        )
        if norm_text and (resolved_sig is None or is_substantial_output):
            digest = hashlib.sha256(norm_text.encode("utf-8", errors="ignore")).hexdigest()
            hash_occurrences.setdefault((tool_name, digest), []).append(idx)

    # Determine which earlier indices are superseded by which latest index.
    superseded_by: Dict[int, int] = {}

    for occ_list in call_occurrences.values():
        if len(occ_list) < 2:
            continue
        latest_idx = occ_list[-1]
        for earlier_idx in occ_list[:-1]:
            if earlier_idx < latest_idx:
                prev = superseded_by.get(earlier_idx, -1)
                if latest_idx > prev:
                    superseded_by[earlier_idx] = latest_idx

    for occ_list in hash_occurrences.values():
        if len(occ_list) < 2:
            continue
        latest_idx = occ_list[-1]
        for earlier_idx in occ_list[:-1]:
            if earlier_idx < latest_idx:
                prev = superseded_by.get(earlier_idx, -1)
                if latest_idx > prev:
                    superseded_by[earlier_idx] = latest_idx

    deduped_tools = 0
    for earlier_idx, latest_idx in sorted(superseded_by.items()):
        msg = msgs[earlier_idx]
        if not isinstance(msg, dict):
            continue
        stub = f"[Project-Brain distilled: superseded by newer tool output at turn #{latest_idx + 1}]"
        if tool_plain_by_idx.get(earlier_idx, "") == stub:
            continue
        msg["content"] = _replace_message_text_content(msg.get("content"), stub)
        deduped_tools += 1

    return deduped_tools, (deduped_tools > 0)


# =====================================================================
# Stage 2: Query-Aware Lexical + Symbol Relevance Pruning
# =====================================================================


def _fold_diacritics(text: str) -> str:
    """Fold Latin/Vietnamese diacritics for accent-tolerant matching."""
    mapped = text.replace("đ", "d").replace("Đ", "d")
    decomposed = unicodedata.normalize("NFD", mapped)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _extract_query_terms(
    msgs: Sequence[Mapping[str, Any]],
    first_user_idx: Optional[int],
) -> Tuple[Set[str], Set[str]]:
    """Extract (symbol_terms, lexical_terms) from latest user turn and initial goal."""
    latest_user_idx: Optional[int] = None
    for idx in range(len(msgs) - 1, -1, -1):
        if str(msgs[idx].get("role") or "") == "user":
            latest_user_idx = idx
            break

    source_texts: List[str] = []
    if latest_user_idx is not None:
        source_texts.append(_extract_plain_text(msgs[latest_user_idx].get("content"))[:4000])
    if first_user_idx is not None and first_user_idx != latest_user_idx:
        source_texts.append(_extract_plain_text(msgs[first_user_idx].get("content"))[:2000])

    combined = "\n".join(t for t in source_texts if t)
    if not combined.strip():
        return set(), set()

    symbol_terms: Set[str] = set()
    lexical_terms: Set[str] = set()

    for m in _FILENAME_RE.finditer(combined):
        raw = m.group(0).strip().lower()
        if len(raw) >= 3:
            symbol_terms.add(raw)
            base = raw.rsplit("/", 1)[-1]
            if len(base) >= 3:
                symbol_terms.add(base)

    for m in _SNAKE_IDENT_RE.finditer(combined):
        tok = m.group(0).strip().lower()
        if len(tok) >= 3:
            symbol_terms.add(tok)

    for m in _CAMEL_IDENT_RE.finditer(combined):
        tok = m.group(0).strip().lower()
        if len(tok) >= 3:
            symbol_terms.add(tok)

    for m in _BACKTICK_TOKEN_RE.finditer(combined):
        tok = m.group(1).strip().lower()
        if len(tok) >= 3 and " " not in tok:
            symbol_terms.add(tok)

    # Split camelCase and underscores so symbols also yield component lexical terms.
    split_text = _CAMEL_SPLIT_RE.sub(r"\1 \2", combined).replace("_", " ").replace("/", " ")
    norm_text = _fold_diacritics(unicodedata.normalize("NFKC", split_text).lower())
    for m in _WORD_TOKEN_RE.finditer(norm_text):
        tok = m.group(0)
        if tok not in _STOPWORDS:
            lexical_terms.add(tok)

    # Cap sets to keep per-line scoring strictly bounded in O(1) wall time.
    if len(symbol_terms) > 48:
        symbol_terms = set(sorted(symbol_terms, key=len, reverse=True)[:48])
    if len(lexical_terms) > 64:
        lexical_terms = set(sorted(lexical_terms, key=len, reverse=True)[:64])

    return symbol_terms, lexical_terms


def _score_line(
    line: str,
    symbol_terms: Set[str],
    lexical_terms: Set[str],
) -> int:
    if not line.strip():
        return 0
    low = line.lower()
    score = 0
    if symbol_terms:
        for sym in symbol_terms:
            if sym in low:
                score += 3
    if lexical_terms:
        split_camel = _CAMEL_SPLIT_RE.sub(r"\1 \2", line).lower()
        folded = _fold_diacritics(unicodedata.normalize("NFKC", split_camel))
        line_words = set(_WORD_TOKEN_RE.findall(folded))
        hits = line_words.intersection(lexical_terms)
        if hits:
            score += len(hits)
    return score


def _extract_relevant_windows(
    text: str,
    symbol_terms: Set[str],
    lexical_terms: Set[str],
    *,
    radius: int = 3,
    keep_head_lines: int = 2,
    keep_tail_lines: int = 2,
    max_output_chars: Optional[int] = None,
) -> Tuple[Optional[str], int]:
    """Return ``(windowed_text, matched_line_count)`` preserving ``±radius`` windows.

    Returns ``(None, 0)`` when zero lines match query terms.
    """
    if not symbol_terms and not lexical_terms:
        return None, 0

    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        return None, 0

    scored: List[Tuple[int, int]] = []
    for i, line in enumerate(lines):
        sc = _score_line(line, symbol_terms, lexical_terms)
        if sc > 0:
            scored.append((i, sc))

    if not scored:
        return None, 0

    # If a massive output matches hundreds of lines and max_output_chars is set,
    # prioritize the highest-scoring matched lines first so budget stays bounded.
    selected_indices: List[int]
    if max_output_chars is not None and len(scored) > 24:
        top_scored = sorted(scored, key=lambda pair: (-pair[1], pair[0]))[:24]
        selected_indices = sorted(idx for idx, _ in top_scored)
    else:
        selected_indices = [idx for idx, _ in scored]

    intervals: List[Tuple[int, int]] = []
    if keep_head_lines > 0:
        intervals.append((0, min(total - 1, keep_head_lines - 1)))
    if keep_tail_lines > 0:
        intervals.append((max(0, total - keep_tail_lines), total - 1))
    for idx in selected_indices:
        intervals.append((max(0, idx - radius), min(total - 1, idx + radius)))

    intervals.sort()
    merged: List[Tuple[int, int]] = []
    for start, end in intervals:
        if not merged:
            merged.append((start, end))
        else:
            prev_s, prev_e = merged[-1]
            # Merge overlapping, adjacent, or 1-line-gap intervals.
            if start <= prev_e + 2:
                merged[-1] = (prev_s, max(prev_e, end))
            else:
                merged.append((start, end))

    parts: List[str] = []
    prev_end = -1
    for start, end in merged:
        if prev_end >= 0 and start > prev_end + 1:
            omitted = start - prev_end - 1
            parts.append(f"... [Project-Brain distilled: {omitted} unrelated lines omitted] ...")
        parts.extend(lines[start : end + 1])
        prev_end = end

    result = "\n".join(parts)
    if max_output_chars is not None and len(result) > max_output_chars:
        result = _compact_head_tail(result, max_chars=max_output_chars, label="matched excerpt")
    if len(result) >= len(text):
        return text, len(scored)
    return result, len(scored)


def _compact_head_tail(text: str, *, max_chars: int, label: str) -> str:
    if len(text) <= max_chars:
        return text
    marker_budget = 72
    usable = max(64, max_chars - marker_budget)
    head_len = max(32, int(usable * 0.6))
    tail_len = max(24, usable - head_len)
    omitted = len(text) - head_len - tail_len
    if omitted <= 0:
        return text
    return (
        f"{text[:head_len]}"
        f"\n... [Project-Brain distilled: {omitted} chars of {label} omitted] ...\n"
        f"{text[-tail_len:]}"
    )


def _run_stage2_relevance_prune(
    msgs: List[Dict[str, Any]],
    *,
    profile: str,
    target_tokens: int,
    schema_tokens: int,
    lead_end: int,
    first_user_idx: Optional[int],
    tail_start: int,
) -> Tuple[int, bool]:
    """Prune middle messages oldest-first using query-aware lexical+symbol scoring."""
    msg_tokens: List[int] = [_estimate_message_tokens(m) for m in msgs]
    current_tokens = schema_tokens + sum(msg_tokens)
    if current_tokens <= target_tokens:
        return 0, False

    symbol_terms, lexical_terms = _extract_query_terms(msgs, first_user_idx)
    is_weak = profile == "weak_local"

    large_tool_chars = 1200
    unmatched_tool_max = 320 if is_weak else 640
    verbose_turn_chars = 600 if is_weak else 1200
    unmatched_turn_max = 280 if is_weak else 500

    pruned_indices: Set[int] = set()
    matched_indices: Set[int] = set()

    def _update_msg(idx: int, new_text: str) -> bool:
        nonlocal current_tokens
        msg = msgs[idx]
        old_plain = _extract_plain_text(msg.get("content"))
        if new_text == old_plain or len(new_text) >= len(old_plain):
            return False
        msg["content"] = _replace_message_text_content(msg.get("content"), new_text)
        new_tok = _estimate_message_tokens(msg)
        current_tokens += new_tok - msg_tokens[idx]
        msg_tokens[idx] = new_tok
        pruned_indices.add(idx)
        return True

    # Pass 2A: Relevance windowing (±3 lines) on large tool outputs and verbose middle turns.
    for idx in range(lead_end, tail_start):
        if current_tokens <= target_tokens:
            break
        if idx == first_user_idx:
            continue
        msg = msgs[idx]
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        plain = _extract_plain_text(msg.get("content"))
        if not plain or plain.strip().startswith(_SUPERSEDED_PREFIX):
            continue

        if role == "tool":
            if len(plain) > large_tool_chars:
                windowed, match_count = _extract_relevant_windows(
                    plain,
                    symbol_terms,
                    lexical_terms,
                    radius=3,
                    keep_head_lines=2,
                    keep_tail_lines=2,
                )
                if match_count > 0 and windowed is not None:
                    matched_indices.add(idx)
                    _update_msg(idx, windowed)
                else:
                    compact = _compact_head_tail(
                        plain, max_chars=unmatched_tool_max, label="unrelated tool output"
                    )
                    _update_msg(idx, compact)
        elif role in ("assistant", "user"):
            if len(plain) > verbose_turn_chars:
                windowed, match_count = _extract_relevant_windows(
                    plain,
                    symbol_terms,
                    lexical_terms,
                    radius=3,
                    keep_head_lines=2,
                    keep_tail_lines=2,
                )
                if match_count > 0 and windowed is not None:
                    matched_indices.add(idx)
                    _update_msg(idx, windowed)
                else:
                    compact = _compact_head_tail(
                        plain, max_chars=unmatched_turn_max, label="earlier turn"
                    )
                    _update_msg(idx, compact)

    # Pass 2B: Trim oversized initial user goal only if individually > target_tokens // 3.
    if (
        current_tokens > target_tokens
        and first_user_idx is not None
        and first_user_idx < tail_start
    ):
        max_fu_tokens = max(256, target_tokens // 3)
        if msg_tokens[first_user_idx] > max_fu_tokens:
            fu_plain = _extract_plain_text(msgs[first_user_idx].get("content"))
            fu_max_chars = max(512, int(max_fu_tokens * 3))
            if len(fu_plain) > fu_max_chars:
                compact_fu = _compact_head_tail(
                    fu_plain, max_chars=fu_max_chars, label="initial user goal"
                )
                _update_msg(first_user_idx, compact_fu)

    # Pass 2C: If still over target_tokens, tighten unmatched middle turns & cap matched ones.
    if current_tokens > target_tokens:
        matched_cap = 960 if is_weak else 1800
        for idx in range(lead_end, tail_start):
            if current_tokens <= target_tokens:
                break
            if idx == first_user_idx:
                continue
            msg = msgs[idx]
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            plain = _extract_plain_text(msg.get("content"))
            if not plain or plain.strip().startswith(_SUPERSEDED_PREFIX):
                continue

            if role == "tool":
                if idx in matched_indices:
                    if len(plain) > matched_cap:
                        windowed, mc = _extract_relevant_windows(
                            plain,
                            symbol_terms,
                            lexical_terms,
                            radius=1,
                            keep_head_lines=1,
                            keep_tail_lines=1,
                            max_output_chars=matched_cap,
                        )
                        if mc > 0 and windowed is not None:
                            _update_msg(idx, windowed)
                        else:
                            _update_msg(
                                idx,
                                _compact_head_tail(
                                    plain, max_chars=matched_cap, label="tool excerpt"
                                ),
                            )
                elif len(plain) > 120:
                    stub = f"[Project-Brain distilled: unrelated tool output omitted ({len(plain)} chars)]"
                    _update_msg(idx, stub)
            elif role in ("assistant", "user"):
                if idx in matched_indices:
                    if len(plain) > matched_cap:
                        _update_msg(
                            idx,
                            _compact_head_tail(
                                plain, max_chars=matched_cap, label="earlier turn"
                            ),
                        )
                elif len(plain) > 180:
                    head_snip = plain[:120].rstrip()
                    stub = (
                        f"{head_snip}... "
                        f"[Project-Brain distilled: earlier {role} turn condensed]"
                    )
                    _update_msg(idx, stub)

    # Pass 2D: Final aggressive tightening on remaining large matched middle messages if
    # still over target_tokens (protected lead_end, first_user_idx, and tail_start remain safe).
    if current_tokens > target_tokens:
        hard_mid_cap = 320 if is_weak else 640
        for idx in range(lead_end, tail_start):
            if current_tokens <= target_tokens:
                break
            if idx == first_user_idx:
                continue
            msg = msgs[idx]
            if not isinstance(msg, dict):
                continue
            plain = _extract_plain_text(msg.get("content"))
            if len(plain) > hard_mid_cap and not plain.strip().startswith(_SUPERSEDED_PREFIX):
                _update_msg(
                    idx,
                    _compact_head_tail(plain, max_chars=hard_mid_cap, label="earlier context"),
                )

    return len(pruned_indices), (len(pruned_indices) > 0)


# =====================================================================
# Stage 3: Opt-In ACL + DLP Safe Project-Brain KB Auto-Enrichment
# =====================================================================


def is_env_auto_enrich_pinned_false() -> bool:
    """Return True iff ``PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH`` explicitly pins False."""
    raw = os.getenv("PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH")
    if raw is None or not raw.strip():
        return False
    return raw.strip().lower() in _FALSY_STRS


def resolve_effective_auto_enrich(
    auto_enrich: bool,
    *,
    request_header: Optional[str] = None,
    env_pinned_false: Optional[bool] = None,
) -> Tuple[bool, Optional[str]]:
    """Resolve whether Stage 3 KB enrichment should run for this request."""
    pinned_false = (
        bool(env_pinned_false)
        if env_pinned_false is not None
        else is_env_auto_enrich_pinned_false()
    )
    hdr = str(request_header or "").strip().lower()

    if pinned_false:
        if auto_enrich or hdr == "enrich":
            return False, "env_locked_false"
        return False, None

    if hdr in ("off", "no-enrich"):
        return False, "header_opt_out"

    if bool(auto_enrich) or hdr == "enrich":
        return True, None

    return False, None


def is_enrichment_eligible(
    *,
    project_id: Optional[str],
    role: Optional[str] = None,
    persona: Optional[str] = None,
    capabilities: Optional[Iterable[str]] = None,
    authenticated: bool = True,
) -> Tuple[bool, Optional[str]]:
    """Fail-closed ACL check for Stage 3 KB enrichment (``INV-CTX-06``)."""
    if not authenticated:
        return False, "unauthenticated"

    cap_set = {
        str(c or "").strip().lower()
        for c in (capabilities or ())
        if str(c or "").strip()
    }
    if "portal:only" in cap_set:
        return False, "portal_only"

    norm_role = str(role or "").strip().lower()
    norm_persona = str(persona or "").strip().lower()
    if norm_role in ENRICH_BLOCKED_ROLES or norm_persona in ENRICH_BLOCKED_ROLES:
        return False, "blocked_role"

    clean_proj = str(project_id or "").strip()
    if not clean_proj:
        return False, "missing_project_id"

    if norm_role == "admin":
        return True, None

    if cap_set.intersection(ENRICH_ALLOWED_CAPABILITIES):
        return True, None

    return False, "missing_capability"


def _neutralize_forbidden_tag_match(match: re.Match[str]) -> str:
    inner = match.group(1)
    closing = "&gt;" if match.group(2) else ""
    return f"&lt;{inner}{closing}"


def _strip_delimiter_tags(raw_text: str) -> str:
    """Linear-time fixed-point strip + angle-bracket neutralization for forbidden role/delimiter tags."""
    if not raw_text:
        return ""
    text = str(raw_text)
    if "<" not in text:
        return text
    for _ in range(_DELIMITER_MAX_PASSES):
        updated = _DELIMITER_TAG_RE.sub("", text)
        if updated == text:
            break
        text = updated
        if "<" not in text:
            return text
    if "<" in text:
        text = _FORBIDDEN_TAG_PREFIX_RE.sub(_neutralize_forbidden_tag_match, text)
    return text


def _sanitize_enrichment_snippet(
    raw_text: str,
    *,
    custom_dlp_patterns: Sequence[CustomPattern] = (),
) -> str:
    """Strip delimiter injection tags and run mandatory DLP secret redaction."""
    if not raw_text:
        return ""
    stripped = _strip_delimiter_tags(str(raw_text)).strip()
    if not stripped:
        return ""
    masked, _ = mask_text(stripped, custom=custom_dlp_patterns)
    return masked.strip()


def _trim_text_to_token_budget(text: str, max_tokens: int) -> str:
    """Deterministically cap ``text`` so ``estimate_tokens(text) <= max_tokens``."""
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    # estimate_tokens uses ceil(len / 3.2), so floor(max_tokens * 3.2) is upper bound.
    max_chars = max(16, int(max_tokens * 3.1))
    trimmed = text[:max_chars].rstrip()
    while trimmed and estimate_tokens(trimmed) > max_tokens:
        trimmed = trimmed[: max(0, len(trimmed) - 32)].rstrip()
    return trimmed


def _default_discover_kb_snippets(
    query: str,
    max_tokens: int,
    *,
    project_id: str,
    username: str,
    role: str,
    persona: str,
    branch: str = "main",
) -> Tuple[str, int]:
    """Query Project-Brain ACL-aware document discovery engine for Stage 3 snippets."""
    from ..graphify_engine.doc_scope_engine import discover_relevant_documents

    result = discover_relevant_documents(
        project_id,
        query,
        username=username or "anonymous",
        role=role or "collaborator",
        persona=persona or "developer",
        branch=branch or "main",
        top_k=5,
    )
    candidates = result.get("candidates") if isinstance(result, Mapping) else None
    if not isinstance(candidates, list) or not candidates:
        return "", 0

    lines: List[str] = []
    used_tokens = 0
    for cand in candidates:
        if not isinstance(cand, Mapping):
            continue
        doc_key = str(cand.get("doc_key") or "").strip()
        title = str(cand.get("title") or doc_key).strip()
        snippet = str(cand.get("matched_snippet") or "").strip()
        if not doc_key and not snippet:
            continue
        entry = f"- [{doc_key}] {title}: {snippet}" if snippet else f"- [{doc_key}] {title}"
        entry_tok = estimate_tokens(entry)
        if lines and used_tokens + entry_tok > max_tokens:
            break
        lines.append(entry)
        used_tokens += entry_tok

    combined = "\n".join(lines)
    if estimate_tokens(combined) > max_tokens:
        combined = _trim_text_to_token_budget(combined, max_tokens)
    return combined, estimate_tokens(combined)


def _run_callable_with_timeout(
    fn: Callable[[], Any],
    timeout_ms: int,
) -> Tuple[Any, Optional[str]]:
    """Run ``fn`` in bounded thread pool with strict timeout; fail open on timeout/error."""
    timeout_sec = max(0.01, float(timeout_ms) / 1000.0)
    executor = _get_enrich_executor()
    future = executor.submit(fn)
    try:
        return future.result(timeout=timeout_sec), None
    except concurrent.futures.TimeoutError:
        future.cancel()
        logger.warning("Smart context KB enrichment timed out after %dms (fail-open)", timeout_ms)
        return None, "timeout"
    except Exception as exc:
        logger.warning("Smart context KB enrichment failed (fail-open): %s", exc)
        return None, "error"


def _extract_latest_user_query(msgs: Sequence[Mapping[str, Any]]) -> str:
    for idx in range(len(msgs) - 1, -1, -1):
        if str(msgs[idx].get("role") or "") == "user":
            return _extract_plain_text(msgs[idx].get("content")).strip()
    return ""


def _inject_kb_context_block(
    msgs: List[Dict[str, Any]],
    lead_end: int,
    wrapped_block: str,
) -> None:
    """Inject ``<pb_gateway_context>`` into leading system context without displacing rules."""
    if lead_end > 0 and isinstance(msgs[lead_end - 1], dict):
        sys_msg = msgs[lead_end - 1]
        content = sys_msg.get("content")
        if isinstance(content, str):
            sys_msg["content"] = f"{content}\n\n{wrapped_block}" if content else wrapped_block
            return
        if isinstance(content, list):
            new_parts = list(content)
            new_parts.append({"type": "text", "text": f"\n\n{wrapped_block}"})
            sys_msg["content"] = new_parts
            return
    msgs.insert(0, {"role": "system", "content": wrapped_block})


# =====================================================================
# Main Public Entrypoint
# =====================================================================


def distill_chat_payload(
    payload: Mapping[str, Any],
    *,
    profile: str = "off",
    target_input_tokens: Optional[int] = None,
    keep_tail: int = DEFAULT_KEEP_TAIL,
    auto_enrich_kb: bool = False,
    auto_enrich: Optional[bool] = None,
    enrich_max_tokens: int = DEFAULT_ENRICH_MAX_TOKENS,
    enrich_fn: Optional[Callable[[str, int], Union[Tuple[str, int], str, None]]] = None,
    request_header: Optional[str] = None,
    env_auto_enrich_pinned_false: Optional[bool] = None,
    project_id: Optional[str] = None,
    username: Optional[str] = None,
    role: Optional[str] = None,
    persona: Optional[str] = None,
    capabilities: Optional[Iterable[str]] = None,
    authenticated: Optional[bool] = None,
    custom_dlp_patterns: Sequence[CustomPattern] = (),
    enrich_timeout_ms: int = DEFAULT_ENRICH_TIMEOUT_MS,
    branch: str = "main",
) -> Tuple[Dict[str, Any], DistillationResult]:
    """Deterministically distill an OpenAI chat payload for weak/local LLMs.

    Never mutates the caller's ``payload``. Guarantees 100% OpenAI
    ``assistant(tool_calls)`` <-> ``tool(tool_call_id)`` pairing integrity.
    """
    canon_profile = normalize_profile(profile)
    eff_target = resolve_profile_target_tokens(canon_profile, target_input_tokens)
    before_tokens = estimate_payload_tokens(payload)

    requested_enrich = bool(auto_enrich_kb) if auto_enrich is None else bool(auto_enrich)
    should_enrich, enrich_skip_reason = resolve_effective_auto_enrich(
        requested_enrich,
        request_header=request_header,
        env_pinned_false=env_auto_enrich_pinned_false,
    )

    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        return dict(payload), DistillationResult(
            distilled=False,
            profile=canon_profile,
            target_tokens=eff_target,
            before_tokens=before_tokens,
            after_tokens=before_tokens,
            saved_pct=0.0,
            deduped_tools=0,
            pruned_messages=0,
            noise_chars_removed=0,
            enriched=False,
            enriched_tokens=0,
            enrich_skipped_reason=enrich_skip_reason,
        )

    # Fast pass-through when profile == "off" and Stage 3 enrichment is not enabled.
    if canon_profile == "off" and not should_enrich:
        return dict(payload), DistillationResult(
            distilled=False,
            profile="off",
            target_tokens=None,
            before_tokens=before_tokens,
            after_tokens=before_tokens,
            saved_pct=0.0,
            deduped_tools=0,
            pruned_messages=0,
            noise_chars_removed=0,
            enriched=False,
            enriched_tokens=0,
            enrich_skipped_reason=enrich_skip_reason,
        )

    working: Dict[str, Any] = copy.deepcopy(dict(payload))
    msgs: List[Dict[str, Any]] = working["messages"]
    schema_tokens = _estimate_schema_tokens(working)
    eff_keep_tail = max(0, int(keep_tail))
    lead_end, first_user_idx, tail_start = _find_anchors(msgs, keep_tail=eff_keep_tail)

    noise_chars_removed = 0
    deduped_tools = 0
    pruned_messages = 0
    distilled_flag = False

    if canon_profile != "off":
        # Stage 0: Noise & boilerplate stripping.
        noise_chars_removed, stage0_mutated = _run_stage0(msgs, lead_end, tail_start)
        if stage0_mutated:
            distilled_flag = True

        # Stage 1: Duplicate tool / file read deduplication.
        deduped_tools, stage1_mutated = _run_stage1_dedup_tools(msgs)
        if stage1_mutated:
            distilled_flag = True

        # Stage 2: Query-aware lexical + symbol relevance pruning (when over target).
        if eff_target is not None:
            pruned_messages, stage2_mutated = _run_stage2_relevance_prune(
                msgs,
                profile=canon_profile,
                target_tokens=eff_target,
                schema_tokens=schema_tokens,
                lead_end=lead_end,
                first_user_idx=first_user_idx,
                tail_start=tail_start,
            )
            if stage2_mutated:
                distilled_flag = True

    # Stage 3: Opt-in Project-Brain KB auto-enrichment (strict ACL + DLP + 250ms fail-open).
    enriched = False
    enriched_tokens = 0
    if should_enrich:
        eligible, elig_reason = is_enrichment_eligible(
            project_id=project_id,
            role=role,
            persona=persona,
            capabilities=capabilities,
            authenticated=(True if authenticated is None else bool(authenticated)),
        )
        if not eligible:
            enrich_skip_reason = elig_reason

        if eligible:
            query = _extract_latest_user_query(msgs)
            if len(query) < 3:
                enrich_skip_reason = "empty_query"
            else:
                clamped_enrich_cap = clamp_enrich_max_tokens(enrich_max_tokens)
                pre_enrich_tokens = estimate_payload_tokens(working)
                effective_budget = clamped_enrich_cap
                if eff_target is not None:
                    headroom = eff_target - pre_enrich_tokens
                    if headroom < MIN_ENRICH_MAX_TOKENS:
                        effective_budget = 0
                        enrich_skip_reason = "insufficient_headroom"
                    else:
                        effective_budget = min(clamped_enrich_cap, headroom)

                if effective_budget >= MIN_ENRICH_MAX_TOKENS:
                    bounded_query = query[:1000]
                    safe_proj = (
                        _SAFE_ATTR_RE.sub("_", str(project_id or "default")).strip("_")[:64]
                        or "default"
                    )
                    open_tag = f'<pb_gateway_context source="project-brain" project="{safe_proj}">'
                    close_tag = "</pb_gateway_context>"
                    wrapper_overhead = estimate_tokens(f"{open_tag}\n\n{close_tag}") + 4
                    inner_budget = max(32, effective_budget - wrapper_overhead)

                    if enrich_fn is not None:
                        raw_res, call_err = _run_callable_with_timeout(
                            lambda: enrich_fn(bounded_query, inner_budget),
                            enrich_timeout_ms,
                        )
                    else:
                        raw_res, call_err = _run_callable_with_timeout(
                            lambda: _default_discover_kb_snippets(
                                bounded_query,
                                inner_budget,
                                project_id=str(project_id or ""),
                                username=str(username or "anonymous"),
                                role=str(role or "collaborator"),
                                persona=str(persona or "developer"),
                                branch=branch,
                            ),
                            enrich_timeout_ms,
                        )

                    if call_err is not None:
                        enrich_skip_reason = call_err
                    else:
                        if isinstance(raw_res, tuple) and len(raw_res) >= 1:
                            raw_snippet = str(raw_res[0] or "")
                        elif isinstance(raw_res, str):
                            raw_snippet = raw_res
                        else:
                            raw_snippet = ""

                        clean_snippet = _sanitize_enrichment_snippet(
                            raw_snippet,
                            custom_dlp_patterns=custom_dlp_patterns,
                        )
                        if not clean_snippet:
                            enrich_skip_reason = "no_results"
                        else:
                            trimmed_snippet = _trim_text_to_token_budget(
                                clean_snippet, inner_budget
                            )
                            if not trimmed_snippet:
                                enrich_skip_reason = "no_results"
                            else:
                                wrapped = f"{open_tag}\n{trimmed_snippet}\n{close_tag}"
                                _inject_kb_context_block(msgs, lead_end, wrapped)
                                enriched = True
                                enriched_tokens = estimate_tokens(wrapped)
                                enrich_skip_reason = None

    after_tokens = estimate_payload_tokens(working)
    saved_pct = _compute_saved_pct(before_tokens, after_tokens)

    return working, DistillationResult(
        distilled=distilled_flag,
        profile=canon_profile,
        target_tokens=eff_target,
        before_tokens=before_tokens,
        after_tokens=after_tokens,
        saved_pct=saved_pct,
        deduped_tools=deduped_tools,
        pruned_messages=pruned_messages,
        noise_chars_removed=noise_chars_removed,
        enriched=enriched,
        enriched_tokens=enriched_tokens,
        enrich_skipped_reason=enrich_skip_reason,
    )
