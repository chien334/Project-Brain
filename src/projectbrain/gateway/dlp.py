# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""DLP secret masking, hard-blocking, and ReDoS-safe custom regex engine.

Faithful port of ``code-ges-gen/deploy/gateway/litellm/masked_langfuse.py``
extended with the ``projectbrain-token`` rule and bounded custom project patterns
(spec INV-11, plan §2.5).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import re
import uuid
from dataclasses import dataclass
from typing import Any, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

try:
    import re._parser as _sre_parse  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    import sre_parse as _sre_parse  # type: ignore[no-redef]


MAX_DEPTH = 16
MAX_STRING_BYTES = 128 * 1024
TRUNCATED_SUFFIX = "...[TRUNCATED]"
SHANNON_THRESHOLD = 3.8
MIN_HIGH_ENTROPY_LEN = 20
MAX_CUSTOM_PATTERNS = 20
MAX_CUSTOM_PATTERN_CHARS = 256
_MAX_CUSTOM_REPEAT_BOUND = 1000
_MAX_REGEX_AST_DEPTH = 32
_MAX_UNBOUNDED_WILDCARDS = 1
_SCAN_CHUNK_CHARS = 64 * 1024
_SCAN_OVERLAP_CHARS = 4 * 1024

SAFE_HEADER_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_CUSTOM_PATTERN_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Patterns aligned verbatim with code-ges-gen masked_langfuse.py
PEM_BLOCK_RE = re.compile(
    r"-----BEGIN (?:(?:RSA|EC|OPENSSH|DSA|PGP|ENCRYPTED) )?PRIVATE KEY-----"
    r"[\s\S]*?"
    r"-----END (?:(?:RSA|EC|OPENSSH|DSA|PGP|ENCRYPTED) )?PRIVATE KEY-----"
)
PEM_TRUNCATED_RE = re.compile(
    r"-----BEGIN (?:(?:RSA|EC|OPENSSH|DSA|PGP|ENCRYPTED) )?PRIVATE KEY-----"
    r"(?:[ \t]*\r?\n[A-Za-z0-9+/=]{16,})*"
)

DB_PASSWORD_RE = re.compile(
    r"\b(postgres|postgresql|mysql|mongodb(?:\+srv)?|redis|rediss)://"
    r"([^:\s/@]+):([^\s\"'`@]+)@"
    r"(?=[A-Za-z0-9.\[\]-]+(?::\d+)?(?:[/\"'`?\s]|$))",
    re.IGNORECASE,
)

TEMPLATE_VAR_RE = re.compile(r"^(?:\$\{[A-Za-z0-9_.:-]+\}|<[A-Za-z0-9_.-]+>)$")

# Order matters: more specific structured secrets run before generic patterns.
STRUCTURED_SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "github-token",
        re.compile(r"\b(?:gh[pous]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})\b"),
    ),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("stripe-live-key", re.compile(r"\bsk_live_[A-Za-z0-9]{16,}\b")),
    (
        "provider-sk-key",
        re.compile(r"\bsk-(?:proj-|svcacct-|ant-api\d+-)?[A-Za-z0-9_-]{20,}\b"),
    ),
    ("codevista-token", re.compile(r"\b(?:cvrt|cvac|cvdc)_[A-Za-z0-9_-]{12,}\b")),
    (
        "projectbrain-token",
        re.compile(
            r"\b(?:pb_tok|pb_pat|pb_sess|pb_gw|pb_cli|pb_enr|pbrt|pbac|pbdc)_[A-Za-z0-9_-]{12,}\b"
        ),
    ),
    (
        "workflow-lease-token",
        re.compile(r"\bpblease\.v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
    ),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35,}\b")),
    (
        "jwt-token",
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
        ),
    ),
)

BEARER_RE = re.compile(
    r"\b(Bearer[ \t]+)([A-Za-z0-9._~+/=-]{20,})\b",
    re.IGNORECASE,
)

_SECRET_FIELD_EXPR = (
    r"(?:api_?key|secret|password|passwd|token|"
    r"private_?key|access_?key|client_?secret|auth_?token)"
)

HIGH_ENTROPY_QUOTED_RE = re.compile(
    rf"({_SECRET_FIELD_EXPR}\b[^=\r\n:]{{0,24}}[=:]\s*(['\"`]))"
    r"((?:\\.|[^\\\r\n])*?)"
    r"(\2)",
    re.IGNORECASE,
)

HIGH_ENTROPY_UNQUOTED_RE = re.compile(
    rf"({_SECRET_FIELD_EXPR}\b[^=\r\n:]{{0,24}}[=:]\s*)"
    r"([^\s'\"`,;}\])#]{20,})",
    re.IGNORECASE,
)

SECRET_DICT_KEY_RE = re.compile(rf"(?:^|[._-]){_SECRET_FIELD_EXPR}$", re.IGNORECASE)

BLOCKING_SECRET_RULES: frozenset[str] = frozenset(
    {
        "pem-private-key",
        "aws-access-key",
        "github-token",
        "gitlab-token",
        "slack-token",
        "stripe-live-key",
        "provider-sk-key",
        "codevista-token",
        "projectbrain-token",
        "workflow-lease-token",
        "google-api-key",
    }
)

_REPEAT_OPS = frozenset(
    op
    for name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT")
    if (op := getattr(_sre_parse, name, None)) is not None
)


class SecretBlockedError(ValueError):
    """Raised when a gateway payload matches a blocking DLP secret rule."""

    status_code = 400

    def __init__(self, message: str, rules: Optional[Sequence[str]] = None) -> None:
        super().__init__(message)
        self.rules: List[str] = sorted(set(rules or ()))


@dataclass(frozen=True)
class CustomPattern:
    """Validated per-project custom DLP regex pattern."""

    name: str
    pattern: re.Pattern[str]
    block: bool


def shannon_entropy(value: str) -> float:
    """Compute base-2 Shannon entropy matching CodeVista's secret-scan.ts."""
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    length = len(value)
    entropy = 0.0
    for count in counts.values():
        probability = count / length
        entropy -= probability * math.log2(probability)
    return entropy


def is_placeholder(value: str) -> bool:
    """Return True for obvious non-secret placeholder literals."""
    lower = value.lower().strip()
    if not lower:
        return True
    if any(
        marker in lower
        for marker in (
            "changeme",
            "example",
            "placeholder",
            "dummy",
            "xxxx",
            "process.env",
        )
    ):
        return True
    if lower.startswith(("test_", "your_")):
        return True
    if lower.startswith("<") and lower.endswith(">"):
        return True
    if "${" in lower:
        return True
    if len(set(lower)) <= 3:
        return True
    return False


def _truncate_utf8(text: str, max_bytes: int = MAX_STRING_BYTES) -> Tuple[str, bool]:
    if len(text) * 4 <= max_bytes:
        return text, False
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True


def _format_iso_utc(value: dt.datetime) -> str:
    if value.tzinfo is None:
        utc_dt = value.replace(tzinfo=dt.timezone.utc)
    else:
        utc_dt = value.astimezone(dt.timezone.utc)
    return utc_dt.isoformat().replace("+00:00", "Z")


def _can_match_empty(subpattern: Any) -> bool:
    for op, av in subpattern:
        if op in _REPEAT_OPS:
            min_count = av[0]
            if min_count > 0 and not _can_match_empty(av[2]):
                return False
        elif op == _sre_parse.SUBPATTERN:
            if not _can_match_empty(av[3]):
                return False
        elif op == _sre_parse.BRANCH:
            if not any(_can_match_empty(br) for br in av[1]):
                return False
        elif op in (_sre_parse.AT, _sre_parse.ASSERT, _sre_parse.ASSERT_NOT):
            continue
        elif op == getattr(_sre_parse, "ATOMIC_GROUP", object()):
            if not _can_match_empty(av):
                return False
        else:
            return False
    return True


def _first_literal_chars(
    subpattern: Any, *, ignorecase: bool = False
) -> Optional[frozenset[int]]:
    """Return exact starting literal code points if unambiguous, else None."""
    chars: Set[int] = set()

    def _add_char(code: int) -> None:
        if ignorecase:
            ch = chr(code)
            chars.add(ord(ch.lower()))
            chars.add(ord(ch.upper()))
        else:
            chars.add(code)

    for op, av in subpattern:
        if op in (_sre_parse.AT, _sre_parse.ASSERT, _sre_parse.ASSERT_NOT):
            continue
        if op == _sre_parse.LITERAL:
            _add_char(int(av))
            return frozenset(chars)
        if op == _sre_parse.SUBPATTERN:
            sub_ic = ignorecase or bool(av[1] & re.IGNORECASE)
            if av[2] & re.IGNORECASE:
                sub_ic = False
            inner = _first_literal_chars(av[3], ignorecase=sub_ic)
            if inner is None:
                return None
            chars.update(inner)
            if not _can_match_empty(av[3]):
                return frozenset(chars)
            continue
        if op == _sre_parse.IN:
            # Handle simple positive character classes of literals/ranges.
            if not av or av[0][0] == _sre_parse.NEGATE:
                return None
            for sub_op, sub_av in av:
                if sub_op == _sre_parse.LITERAL:
                    _add_char(int(sub_av))
                elif sub_op == _sre_parse.RANGE:
                    lo, hi = int(sub_av[0]), int(sub_av[1])
                    if hi - lo > 256:
                        return None
                    for code in range(lo, hi + 1):
                        _add_char(code)
                else:
                    return None
            return frozenset(chars)
        return None
    return None


_DIGIT_CODES: frozenset[int] = frozenset(range(ord("0"), ord("9") + 1))
_SPACE_CODES: frozenset[int] = frozenset(ord(ch) for ch in " \t\n\r\f\v")


def _extract_char_set(
    subpattern: Any, *, ignorecase: bool = False
) -> Optional[frozenset[int]]:
    """Return exact single-character code point set if unambiguous, else None."""
    items = list(subpattern)
    if len(items) != 1:
        return None
    op, av = items[0]

    def _add_char(target: Set[int], code: int) -> None:
        if ignorecase:
            ch = chr(code)
            target.add(ord(ch.lower()))
            target.add(ord(ch.upper()))
        else:
            target.add(code)

    if op == _sre_parse.SUBPATTERN:
        sub_ic = ignorecase or bool(av[1] & re.IGNORECASE)
        if av[2] & re.IGNORECASE:
            sub_ic = False
        return _extract_char_set(av[3], ignorecase=sub_ic)
    if op == _sre_parse.LITERAL:
        chars: Set[int] = set()
        _add_char(chars, int(av))
        return frozenset(chars)
    if op == _sre_parse.IN:
        if not av or av[0][0] == _sre_parse.NEGATE:
            return None
        chars = set()
        for sub_op, sub_av in av:
            if sub_op == _sre_parse.LITERAL:
                _add_char(chars, int(sub_av))
            elif sub_op == _sre_parse.RANGE:
                lo, hi = int(sub_av[0]), int(sub_av[1])
                if hi - lo > 256:
                    return None
                for code in range(lo, hi + 1):
                    _add_char(chars, code)
            elif sub_op == _sre_parse.CATEGORY:
                if sub_av == _sre_parse.CATEGORY_DIGIT:
                    chars.update(_DIGIT_CODES)
                elif sub_av == _sre_parse.CATEGORY_SPACE:
                    chars.update(_SPACE_CODES)
                else:
                    return None
            else:
                return None
        return frozenset(chars)
    return None


def _char_sets_disjoint(
    left: Optional[frozenset[int]], right: Optional[frozenset[int]]
) -> bool:
    return left is not None and right is not None and left.isdisjoint(right)


def _is_unbounded_wildcard(subpattern: Any) -> bool:
    """Return True if a repeated atom matches arbitrary/nearly-arbitrary characters."""
    items = list(subpattern)
    if len(items) != 1:
        return False
    op, av = items[0]
    if op == _sre_parse.SUBPATTERN:
        return _is_unbounded_wildcard(av[3])
    if op == _sre_parse.ANY:
        return True
    if op == _sre_parse.IN and av:
        if av[0][0] == _sre_parse.NEGATE:
            return True
        cats = {sub_av for sub_op, sub_av in av if sub_op == _sre_parse.CATEGORY}
        if (
            {_sre_parse.CATEGORY_SPACE, _sre_parse.CATEGORY_NOT_SPACE}.issubset(cats)
            or {_sre_parse.CATEGORY_DIGIT, _sre_parse.CATEGORY_NOT_DIGIT}.issubset(cats)
            or {_sre_parse.CATEGORY_WORD, _sre_parse.CATEGORY_NOT_WORD}.issubset(cats)
        ):
            return True
    return False


def _trailing_var_quantifier_chars(
    subpattern: Any, *, ignorecase: bool = False
) -> Tuple[bool, Optional[frozenset[int]]]:
    """Return (has_trailing_multi_var, char_set) for simple parenthesized subpatterns."""
    maxrepeat = _sre_parse.MAXREPEAT
    items = list(subpattern)
    for op, av in reversed(items):
        if op in (_sre_parse.AT, _sre_parse.ASSERT, _sre_parse.ASSERT_NOT):
            continue
        if op in _REPEAT_OPS:
            min_count, max_count, child = av
            if (max_count == maxrepeat) or (max_count > 1 and min_count != max_count):
                return True, _extract_char_set(child, ignorecase=ignorecase)
            return False, None
        if op == _sre_parse.SUBPATTERN:
            sub_ic = ignorecase or bool(av[1] & re.IGNORECASE)
            if av[2] & re.IGNORECASE:
                sub_ic = False
            return _trailing_var_quantifier_chars(av[3], ignorecase=sub_ic)
        return False, None
    return False, None


def _validate_regex_ast(
    subpattern: Any,
    *,
    in_repeat: bool = False,
    depth: int = 0,
    ignorecase: bool = False,
    repeat_product: int = 1,
    _state: Optional[Dict[str, int]] = None,
) -> None:
    if depth > _MAX_REGEX_AST_DEPTH:
        raise ValueError("Unsafe regex pattern: excessive nesting depth.")

    if _state is None:
        _state = {"unbounded_wildcards": 0}

    atomic_op = getattr(_sre_parse, "ATOMIC_GROUP", None)
    maxrepeat = _sre_parse.MAXREPEAT
    active_prev_var_chars: List[Optional[frozenset[int]]] = []

    for op, av in subpattern:
        if op in (_sre_parse.GROUPREF, _sre_parse.GROUPREF_EXISTS):
            raise ValueError("Unsafe regex pattern: backreferences are not permitted.")

        if op in _REPEAT_OPS:
            min_count, max_count, child = av
            if max_count != maxrepeat and max_count > _MAX_CUSTOM_REPEAT_BOUND:
                raise ValueError("Unsafe regex pattern: repetition bound too large.")
            if min_count > _MAX_CUSTOM_REPEAT_BOUND:
                raise ValueError("Unsafe regex pattern: repetition bound too large.")

            is_unbounded = max_count == maxrepeat
            is_variable = is_unbounded or (min_count != max_count)
            is_multi_variable = is_unbounded or (max_count > 1 and min_count != max_count)
            is_multi = is_unbounded or (max_count > 1)
            next_product = repeat_product
            if max_count != maxrepeat:
                next_product = repeat_product * max(1, max_count)
                if next_product > _MAX_CUSTOM_REPEAT_BOUND:
                    raise ValueError(
                        "Unsafe regex pattern: nested repetition product too large."
                    )
            if in_repeat and is_variable:
                raise ValueError(
                    "Unsafe regex pattern: nested quantifiers are not permitted (ReDoS risk)."
                )
            if is_multi and _can_match_empty(child):
                raise ValueError(
                    "Unsafe regex pattern: quantified empty-matching subpattern (ReDoS risk)."
                )
            if is_unbounded and _is_unbounded_wildcard(child):
                _state["unbounded_wildcards"] += 1
                if _state["unbounded_wildcards"] > _MAX_UNBOUNDED_WILDCARDS:
                    raise ValueError(
                        "Unsafe regex pattern: multiple unbounded wildcards are not permitted (ReDoS risk)."
                    )
            cur_chars = _extract_char_set(child, ignorecase=ignorecase)
            if is_multi_variable:
                for prev_chars in active_prev_var_chars:
                    if not _char_sets_disjoint(prev_chars, cur_chars):
                        raise ValueError(
                            "Unsafe regex pattern: adjacent overlapping quantifiers are not permitted (ReDoS risk)."
                        )
                if min_count > 0:
                    active_prev_var_chars = [cur_chars]
                else:
                    active_prev_var_chars.append(cur_chars)
            elif min_count > 0 and not _can_match_empty(child):
                active_prev_var_chars.clear()
            _validate_regex_ast(
                child,
                in_repeat=(in_repeat or is_multi),
                depth=depth + 1,
                ignorecase=ignorecase,
                repeat_product=next_product,
                _state=_state,
            )
            continue

        if op == _sre_parse.SUBPATTERN:
            sub_ic = ignorecase or bool(av[1] & re.IGNORECASE)
            if av[2] & re.IGNORECASE:
                sub_ic = False
            sub_items = list(av[3])
            if len(sub_items) == 1 and sub_items[0][0] in _REPEAT_OPS:
                r_min, r_max, r_child = sub_items[0][1]
                r_multi_var = (r_max == maxrepeat) or (r_max > 1 and r_min != r_max)
                if r_multi_var:
                    r_chars = _extract_char_set(r_child, ignorecase=sub_ic)
                    for prev_chars in active_prev_var_chars:
                        if not _char_sets_disjoint(prev_chars, r_chars):
                            raise ValueError(
                                "Unsafe regex pattern: adjacent overlapping quantifiers are not permitted (ReDoS risk)."
                            )
            _validate_regex_ast(
                av[3],
                in_repeat=in_repeat,
                depth=depth + 1,
                ignorecase=sub_ic,
                repeat_product=repeat_product,
                _state=_state,
            )
            has_trail_var, trail_chars = _trailing_var_quantifier_chars(
                av[3], ignorecase=sub_ic
            )
            if has_trail_var:
                if not _can_match_empty(av[3]):
                    active_prev_var_chars = [trail_chars]
                else:
                    active_prev_var_chars.append(trail_chars)
            elif not _can_match_empty(av[3]):
                active_prev_var_chars.clear()
            continue

        if atomic_op is not None and op == atomic_op:
            _validate_regex_ast(
                av,
                in_repeat=in_repeat,
                depth=depth + 1,
                ignorecase=ignorecase,
                repeat_product=repeat_product,
                _state=_state,
            )
            if not _can_match_empty(av):
                active_prev_var_chars.clear()
            continue

        if op == _sre_parse.BRANCH:
            branches = av[1]
            if in_repeat:
                seen_starts: Set[int] = set()
                for branch in branches:
                    if _can_match_empty(branch):
                        raise ValueError(
                            "Unsafe regex pattern: empty alternation inside quantifier (ReDoS risk)."
                        )
                    first = _first_literal_chars(branch, ignorecase=ignorecase)
                    if first is None:
                        raise ValueError(
                            "Unsafe regex pattern: ambiguous alternation inside quantifier (ReDoS risk)."
                        )
                    if seen_starts.intersection(first):
                        raise ValueError(
                            "Unsafe regex pattern: overlapping alternation inside quantifier (ReDoS risk)."
                        )
                    seen_starts.update(first)
            base_wildcards = _state["unbounded_wildcards"]
            max_branch_wildcards = base_wildcards
            any_branch_empty = False
            for branch in branches:
                branch_state = {"unbounded_wildcards": base_wildcards}
                _validate_regex_ast(
                    branch,
                    in_repeat=in_repeat,
                    depth=depth + 1,
                    ignorecase=ignorecase,
                    repeat_product=repeat_product,
                    _state=branch_state,
                )
                if branch_state["unbounded_wildcards"] > max_branch_wildcards:
                    max_branch_wildcards = branch_state["unbounded_wildcards"]
                if _can_match_empty(branch):
                    any_branch_empty = True
            _state["unbounded_wildcards"] = max_branch_wildcards
            if not any_branch_empty:
                active_prev_var_chars.clear()
            continue

        if op in (_sre_parse.ASSERT, _sre_parse.ASSERT_NOT):
            _validate_regex_ast(
                av[1],
                in_repeat=in_repeat,
                depth=depth + 1,
                ignorecase=ignorecase,
                repeat_product=repeat_product,
                _state=_state,
            )
            continue

        if op in (_sre_parse.LITERAL, _sre_parse.IN, _sre_parse.ANY):
            active_prev_var_chars.clear()


def compile_custom_patterns(raw_json: Any) -> List[CustomPattern]:
    """Validate and compile bounded custom project DLP patterns.

    Rejects excessive count (>20), excessive pattern length (>256 chars),
    invalid names, backreferences, excessive bounds, and nested-quantifier
    ReDoS patterns before compiling.
    """
    if raw_json is None or raw_json == "":
        return []

    if isinstance(raw_json, str):
        try:
            parsed = json.loads(raw_json)
        except ValueError as exc:
            raise ValueError("Invalid custom DLP patterns JSON.") from exc
    else:
        parsed = raw_json

    if not isinstance(parsed, (list, tuple)):
        raise ValueError("Custom DLP patterns must be a list.")

    if len(parsed) > MAX_CUSTOM_PATTERNS:
        raise ValueError(f"At most {MAX_CUSTOM_PATTERNS} custom DLP patterns are allowed.")

    compiled: List[CustomPattern] = []
    for idx, entry in enumerate(parsed):
        if not isinstance(entry, Mapping):
            raise ValueError(f"Custom DLP pattern at index {idx} must be an object.")
        name = entry.get("name")
        if not isinstance(name, str) or not _CUSTOM_PATTERN_NAME_RE.fullmatch(name):
            raise ValueError(f"Invalid custom DLP pattern name at index {idx}.")
        pattern_str = entry.get("pattern")
        if not isinstance(pattern_str, str) or not pattern_str:
            raise ValueError(f"Custom DLP pattern '{name}' must be a non-empty string.")
        if len(pattern_str) > MAX_CUSTOM_PATTERN_CHARS:
            raise ValueError(
                f"Custom DLP pattern '{name}' exceeds {MAX_CUSTOM_PATTERN_CHARS} characters."
            )
        block_val = entry.get("block", False)
        if not isinstance(block_val, bool):
            raise ValueError(f"Custom DLP pattern '{name}' field 'block' must be a boolean.")

        try:
            ast = _sre_parse.parse(pattern_str)
        except re.error as exc:
            raise ValueError(f"Invalid regex syntax in custom DLP pattern '{name}'.") from exc

        _validate_regex_ast(ast, ignorecase=bool(ast.state.flags & re.IGNORECASE))

        try:
            regex = re.compile(pattern_str)
        except re.error as exc:
            raise ValueError(f"Could not compile custom DLP pattern '{name}'.") from exc

        compiled.append(CustomPattern(name=name, pattern=regex, block=block_val))

    return compiled


def _mask_text_internal(
    text: str,
    custom: Sequence[CustomPattern] = (),
    *,
    max_bytes: int = MAX_STRING_BYTES,
) -> Tuple[str, int, List[str]]:
    if not text:
        return text, 0, []

    working, truncated = _truncate_utf8(text, max_bytes=max_bytes)
    total_count = 0
    rules: Set[str] = set()

    def _record(rule: str, count: int) -> None:
        nonlocal total_count
        if count > 0:
            total_count += count
            rules.add(rule)

    # 1. PEM private key blocks and truncated headers.
    working, n = PEM_BLOCK_RE.subn("[REDACTED:pem-private-key]", working)
    _record("pem-private-key", n)
    working, n = PEM_TRUNCATED_RE.subn("[REDACTED:pem-private-key]", working)
    _record("pem-private-key", n)

    # 2. Database connection URI passwords (preserve scheme, user, host).
    def _replace_db_password(match: re.Match[str]) -> str:
        scheme, user, password = match.group(1), match.group(2), match.group(3)
        if "[REDACTED:" in password or TEMPLATE_VAR_RE.match(password):
            return match.group(0)
        _record("db-password", 1)
        return f"{scheme}://{user}:[REDACTED:db-password]@"

    working = DB_PASSWORD_RE.sub(_replace_db_password, working)

    # 3. Provider tokens, CodeVista tokens, Project-Brain tokens, Google API keys, JWTs.
    for rule, pattern in STRUCTURED_SECRET_PATTERNS:
        working, n = pattern.subn(f"[REDACTED:{rule}]", working)
        _record(rule, n)

    # 4. Generic Bearer tokens (preserve "Bearer " prefix).
    def _replace_bearer(match: re.Match[str]) -> str:
        prefix, token = match.group(1), match.group(2)
        if "[REDACTED:" in token:
            return match.group(0)
        _record("bearer-token", 1)
        return f"{prefix}[REDACTED:bearer-token]"

    working = BEARER_RE.sub(_replace_bearer, working)

    # 5. High-entropy quoted secret assignments.
    def _replace_quoted_secret(match: re.Match[str]) -> str:
        prefix, value, quote = match.group(1), match.group(3), match.group(4)
        if (
            len(value) >= MIN_HIGH_ENTROPY_LEN
            and "[REDACTED:" not in value
            and not value.startswith(("http://", "https://", "file://", "/"))
            and not is_placeholder(value)
            and shannon_entropy(value) >= SHANNON_THRESHOLD
        ):
            _record("high-entropy-secret", 1)
            return f"{prefix}[REDACTED:high-entropy-secret]{quote}"
        return match.group(0)

    working = HIGH_ENTROPY_QUOTED_RE.sub(_replace_quoted_secret, working)

    # 6. High-entropy unquoted secret assignments (e.g. .env / YAML lines).
    def _replace_unquoted_secret(match: re.Match[str]) -> str:
        prefix, value = match.group(1), match.group(2)
        if (
            len(value) >= MIN_HIGH_ENTROPY_LEN
            and "[REDACTED:" not in value
            and not value.startswith(("http://", "https://", "file://", "/"))
            and not is_placeholder(value)
            and shannon_entropy(value) >= SHANNON_THRESHOLD
        ):
            _record("high-entropy-secret", 1)
            return f"{prefix}[REDACTED:high-entropy-secret]"
        return match.group(0)

    working = HIGH_ENTROPY_UNQUOTED_RE.sub(_replace_unquoted_secret, working)

    # 7. Custom per-project DLP patterns (executed on bounded chunk).
    for cp in custom:
        rule_id = f"custom:{cp.name}"
        working, n = cp.pattern.subn(f"[REDACTED:{rule_id}]", working)
        _record(rule_id, n)

    if truncated:
        working = f"{working}{TRUNCATED_SUFFIX}"

    return working, total_count, sorted(rules)


def mask_text(text: str, custom: Sequence[CustomPattern] = ()) -> Tuple[str, List[str]]:
    """Redact secrets inside a string without altering surrounding structure.

    Returns ``(masked_text, sorted_unique_rules)``.
    """
    masked, _, rules = _mask_text_internal(text, custom=custom)
    return masked, rules


def _to_plain_value(value: Any) -> Any:
    """Safely detach Pydantic/dataclass instances into plain Python copies."""
    if hasattr(value, "model_dump") and callable(value.model_dump):
        try:
            return value.model_dump(mode="python")
        except TypeError:
            return value.model_dump()
        except Exception:
            pass
    if (
        hasattr(value, "dict")
        and callable(value.dict)
        and not isinstance(value, Mapping)
    ):
        try:
            return value.dict()
        except Exception:
            pass
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: getattr(value, field.name)
            for field in dataclasses.fields(value)
        }
    return value


def mask_object(obj: Any, custom: Sequence[CustomPattern] = ()) -> Tuple[Any, List[str]]:
    """Deep-clone and mask any nested structure without mutating the input.

    Returns ``(masked_copy, sorted_unique_rules)``.
    """
    rules: Set[str] = set()
    seen: Set[int] = set()

    def _walk(node: Any, depth: int) -> Any:
        if node is None or isinstance(node, (bool, int, float)):
            return node

        if isinstance(node, (dt.datetime, dt.date)):
            return (
                _format_iso_utc(node)
                if isinstance(node, dt.datetime)
                else node.isoformat()
            )

        if isinstance(node, uuid.UUID):
            return str(node)

        if isinstance(node, (bytes, bytearray)):
            decoded = bytes(node).decode("utf-8", errors="replace")
            masked, found = mask_text(decoded, custom=custom)
            rules.update(found)
            return masked

        if isinstance(node, str):
            masked, found = mask_text(node, custom=custom)
            rules.update(found)
            return masked

        if depth > MAX_DEPTH:
            return "[TRUNCATED:max-depth]"

        obj_id = id(node)
        if obj_id in seen:
            return "[TRUNCATED:circular]"

        seen.add(obj_id)
        try:
            plain = _to_plain_value(node)

            if isinstance(plain, Mapping):
                out: dict[str, Any] = {}
                for raw_key, raw_val in plain.items():
                    key_str = str(raw_key)
                    masked_key, k_rules = mask_text(key_str, custom=custom)
                    rules.update(k_rules)

                    if isinstance(raw_val, str):
                        masked_val, v_rules = mask_text(raw_val, custom=custom)
                        if (
                            not v_rules
                            and SECRET_DICT_KEY_RE.search(key_str)
                            and len(masked_val) >= MIN_HIGH_ENTROPY_LEN
                            and "[REDACTED:" not in masked_val
                            and not masked_val.startswith(
                                ("http://", "https://", "file://", "/")
                            )
                            and not is_placeholder(masked_val)
                            and shannon_entropy(masked_val) >= SHANNON_THRESHOLD
                        ):
                            masked_val = "[REDACTED:high-entropy-secret]"
                            v_rules = ["high-entropy-secret"]
                        rules.update(v_rules)
                        out[masked_key] = masked_val
                    else:
                        out[masked_key] = _walk(raw_val, depth + 1)
                return out

            if isinstance(plain, (list, tuple, set, frozenset)):
                return [_walk(item, depth + 1) for item in plain]

            masked_repr, r_rules = mask_text(str(plain), custom=custom)
            rules.update(r_rules)
            return masked_repr
        finally:
            seen.discard(obj_id)

    cloned = _walk(obj, 0)
    return cloned, sorted(rules)


def _iter_scan_windows(
    text: str,
    *,
    chunk_chars: int = _SCAN_CHUNK_CHARS,
    overlap_chars: int = _SCAN_OVERLAP_CHARS,
) -> Iterator[str]:
    """Yield overlapping windows covering the full string without truncation."""
    length = len(text)
    if length <= chunk_chars:
        yield text
        return
    step = max(1, chunk_chars - overlap_chars)
    start = 0
    while start < length:
        end = start + chunk_chars
        yield text[start:end]
        if end >= length:
            break
        start += step


def _scan_blocking_string(
    text: str,
    blocking_rules: Set[str],
    blocking_custom: Sequence[CustomPattern],
    found: Set[str],
) -> None:
    """Scan an entire string via overlapping sliding windows for blocking secrets."""
    if not text:
        return
    for window in _iter_scan_windows(text):
        if "pem-private-key" in blocking_rules and "pem-private-key" not in found:
            if PEM_BLOCK_RE.search(window) or PEM_TRUNCATED_RE.search(window):
                found.add("pem-private-key")
        if "db-password" in blocking_rules and "db-password" not in found:
            for match in DB_PASSWORD_RE.finditer(window):
                password = match.group(3)
                if "[REDACTED:" not in password and not TEMPLATE_VAR_RE.match(password):
                    found.add("db-password")
                    break
        for rule, pattern in STRUCTURED_SECRET_PATTERNS:
            if rule in blocking_rules and rule not in found and pattern.search(window):
                found.add(rule)
        for cp in blocking_custom:
            rule_id = f"custom:{cp.name}"
            if rule_id not in found and cp.pattern.search(window):
                found.add(rule_id)
        if len(found) >= len(blocking_rules):
            return


def _scan_raw_custom_blocking(
    obj: Any, blocking_custom: Sequence[CustomPattern]
) -> Set[str]:
    found: Set[str] = set()
    if not blocking_custom:
        return found
    seen: Set[int] = set()

    def _check_str(text: str) -> None:
        for window in _iter_scan_windows(text):
            for cp in blocking_custom:
                rule_id = f"custom:{cp.name}"
                if rule_id not in found and cp.pattern.search(window):
                    found.add(rule_id)

    def _walk(node: Any, depth: int) -> None:
        if node is None or isinstance(node, (bool, int, float, dt.datetime, dt.date, uuid.UUID)):
            return
        if isinstance(node, (bytes, bytearray)):
            _check_str(bytes(node).decode("utf-8", errors="replace"))
            return
        if isinstance(node, str):
            _check_str(node)
            return
        if depth > MAX_DEPTH:
            return
        obj_id = id(node)
        if obj_id in seen:
            return
        seen.add(obj_id)
        try:
            plain = _to_plain_value(node)
            if isinstance(plain, Mapping):
                for raw_key, raw_val in plain.items():
                    _check_str(str(raw_key))
                    _walk(raw_val, depth + 1)
            elif isinstance(plain, (list, tuple, set, frozenset)):
                for item in plain:
                    _walk(item, depth + 1)
            else:
                _check_str(str(plain))
        finally:
            seen.discard(obj_id)

    _walk(obj, 0)
    return found


def scan_blocking_secrets(
    obj: Any,
    *,
    custom: Sequence[CustomPattern] = (),
    block_db_passwords: bool = False,
    block_jwt_tokens: bool = False,
) -> List[str]:
    """Scan a nested payload and return sorted blocking rule IDs detected.

    Never mutates ``obj``. Scans full strings across overlapping 64 KB windows
    (4 KB overlap) so secrets positioned past ``MAX_STRING_BYTES`` (128 KB) can
    never bypass pre-call hard-blocking.
    """
    if obj is None:
        return []

    blocking_rules: Set[str] = set(BLOCKING_SECRET_RULES)
    if block_db_passwords:
        blocking_rules.add("db-password")
    if block_jwt_tokens:
        blocking_rules.add("jwt-token")
    blocking_custom = [cp for cp in custom if cp.block]
    for cp in blocking_custom:
        blocking_rules.add(f"custom:{cp.name}")

    hits: Set[str] = set()
    seen: Set[int] = set()

    def _walk(node: Any, depth: int) -> None:
        if len(hits) >= len(blocking_rules):
            return
        if node is None or isinstance(
            node, (bool, int, float, dt.datetime, dt.date, uuid.UUID)
        ):
            return
        if isinstance(node, (bytes, bytearray)):
            _scan_blocking_string(
                bytes(node).decode("utf-8", errors="replace"),
                blocking_rules,
                blocking_custom,
                hits,
            )
            return
        if isinstance(node, str):
            _scan_blocking_string(node, blocking_rules, blocking_custom, hits)
            return
        if depth > MAX_DEPTH:
            return
        obj_id = id(node)
        if obj_id in seen:
            return
        seen.add(obj_id)
        try:
            plain = _to_plain_value(node)
            if isinstance(plain, Mapping):
                for raw_key, raw_val in plain.items():
                    _scan_blocking_string(
                        str(raw_key), blocking_rules, blocking_custom, hits
                    )
                    _walk(raw_val, depth + 1)
            elif isinstance(plain, (list, tuple, set, frozenset)):
                for item in plain:
                    _walk(item, depth + 1)
            else:
                _scan_blocking_string(
                    str(plain), blocking_rules, blocking_custom, hits
                )
        finally:
            seen.discard(obj_id)

    _walk(obj, 0)
    return sorted(hits)


def sanitize_header_token(value: str) -> Optional[str]:
    """Validate optional client telemetry header (``^[A-Za-z0-9._-]{1,128}$``)."""
    if not isinstance(value, str):
        return None
    if "\n" in value or "\r" in value:
        return None
    stripped = value.strip()
    if not stripped or not SAFE_HEADER_TOKEN_RE.fullmatch(stripped):
        return None
    return stripped


def redact_error_message(message: str) -> str:
    """Redact any secret substrings from an error message before logging/returning."""
    if not message:
        return ""
    masked, _ = mask_text(str(message))
    return masked


def estimate_prompt_tokens(payload: Any) -> int:
    """Conservatively estimate prompt tokens: ``len(json.dumps(payload)) // 4 + 64``."""
    return len(json.dumps(payload, default=str)) // 4 + 64
