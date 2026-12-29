# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Safe, 100% non-eval expression and template resolver for dynamic workflows.

Implements security invariant INV-WF-10 using a hand-written character scanner
and recursive-descent parser with strict namespace allowlists and hard resource
bounds. Never uses ``eval()``, ``exec()``, ``ast.literal_eval``, Jinja2,
``getattr()``, or regular expressions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, FrozenSet, List, Optional, Sequence, Tuple, Union

__all__ = [
    "ALLOWED_ROOTS",
    "FORBIDDEN_SEGMENTS",
    "MAX_EXPR_DEPTH",
    "MAX_EXPR_LENGTH",
    "MAX_EXPR_OPS",
    "UnsafeExpressionError",
    "evaluate_condition",
    "resolve_template",
    "validate_condition",
    "validate_template",
]


class UnsafeExpressionError(ValueError):
    """Raised when a workflow template or condition violates safety rules."""

    code: str = "unsafe_expression"

    def __init__(self, message: str, *, code: str = "unsafe_expression") -> None:
        super().__init__(message)
        self.code = code


MAX_EXPR_LENGTH: int = 512
MAX_EXPR_DEPTH: int = 8
MAX_EXPR_OPS: int = 64

ALLOWED_ROOTS: FrozenSet[str] = frozenset({"trigger", "steps", "meta"})

FORBIDDEN_SEGMENTS: FrozenSet[str] = frozenset(
    {
        "__class__",
        "__bases__",
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__mro__",
        "__dict__",
        "__init__",
        "__new__",
        "__code__",
        "__closure__",
        "__proto__",
        "prototype",
        "constructor",
        "eval",
        "exec",
        "import",
        "__import__",
    }
)

# Additional spec-forbidden segments (Spec §3.2.6) checked alongside FORBIDDEN_SEGMENTS
# without altering the exact exported FORBIDDEN_SEGMENTS contract.
_ALL_FORBIDDEN_SEGMENTS: FrozenSet[str] = FORBIDDEN_SEGMENTS | frozenset(
    {"compile", "format_map"}
)

_KEYWORDS: FrozenSet[str] = frozenset(
    {
        "and",
        "or",
        "not",
        "in",
        "contains",
        "startswith",
        "endswith",
        "exists",
        "true",
        "false",
        "True",
        "False",
        "null",
        "None",
    }
)

_COMPARISON_OPS: FrozenSet[str] = frozenset(
    {
        "==",
        "!=",
        "<",
        "<=",
        ">",
        ">=",
        "in",
        "not in",
        "contains",
        "startswith",
        "endswith",
    }
)


# ---------------------------------------------------------------------------
# Path Segment Model & Validation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _PathStep:
    """One validated path access step: either a dot key or a non-negative index."""

    kind: str  # "key" or "index"
    value: Union[str, int]


def _validate_segment_name(segment: str) -> None:
    if not segment:
        raise UnsafeExpressionError("Empty path segment is not allowed")
    if segment.startswith("__"):
        raise UnsafeExpressionError(f"Dunder segment {segment!r} is forbidden")
    if segment in _ALL_FORBIDDEN_SEGMENTS or segment.lower() in _ALL_FORBIDDEN_SEGMENTS:
        raise UnsafeExpressionError(f"Forbidden segment {segment!r} is not allowed")


def _validate_path_steps(steps: Sequence[_PathStep]) -> None:
    """Enforce strict INV-WF-10 namespace allowlist and depth limits on a path."""
    if not steps:
        raise UnsafeExpressionError("Empty path expression")
    if len(steps) > MAX_EXPR_DEPTH:
        raise UnsafeExpressionError(
            f"Expression path depth {len(steps)} exceeds maximum {MAX_EXPR_DEPTH}"
        )

    first = steps[0]
    if first.kind != "key" or not isinstance(first.value, str):
        raise UnsafeExpressionError("Path must start with an allowed root identifier")

    root = first.value
    _validate_segment_name(root)
    if root not in ALLOWED_ROOTS:
        raise UnsafeExpressionError(
            f"Root namespace {root!r} is not allowed; permitted roots: "
            f"{', '.join(sorted(ALLOWED_ROOTS))}"
        )

    for step in steps[1:]:
        if step.kind == "key":
            assert isinstance(step.value, str)
            _validate_segment_name(step.value)
        elif step.kind == "index":
            if not isinstance(step.value, int) or isinstance(step.value, bool) or step.value < 0:
                raise UnsafeExpressionError("Negative or non-integer list index is not allowed")
        else:
            raise UnsafeExpressionError(f"Unsupported path step kind: {step.kind!r}")

    if root == "trigger":
        # Strictly: trigger.input or trigger.input.<path...>
        if len(steps) < 2 or steps[1].kind != "key" or steps[1].value != "input":
            raise UnsafeExpressionError(
                "Only 'trigger.input' or 'trigger.input.<path>' is permitted under 'trigger'"
            )
    elif root == "steps":
        # Strictly: steps.<step_id>.output[.<path...>] or steps.<step_id>.status
        if len(steps) < 3:
            raise UnsafeExpressionError(
                "Paths under 'steps' must be 'steps.<step_id>.output[.<path>]' "
                "or 'steps.<step_id>.status'"
            )
        if steps[1].kind != "key":
            raise UnsafeExpressionError("Step identifier under 'steps' must be a key segment")
        if steps[2].kind != "key" or steps[2].value not in ("output", "status"):
            raise UnsafeExpressionError(
                "Only '.output' or '.status' is permitted on 'steps.<step_id>'"
            )
        if steps[2].value == "status" and len(steps) > 3:
            raise UnsafeExpressionError(
                "Further traversal after 'steps.<step_id>.status' is not permitted"
            )
    elif root == "meta":
        # Strictly: meta or meta.<key...>
        if len(steps) >= 2 and steps[1].kind != "key":
            raise UnsafeExpressionError(
                "Bracket indexing directly on 'meta' is not permitted; use 'meta.<key>'"
            )


def _resolve_path_steps(steps: Sequence[_PathStep], context: Any) -> Any:
    """Safely traverse dicts and lists without ever calling getattr()."""
    if not isinstance(context, dict):
        return None

    current: Any = context
    for step in steps:
        if current is None:
            return None
        if step.kind == "key":
            key = step.value
            assert isinstance(key, str)
            if isinstance(current, dict):
                if key in current:
                    current = current[key]
                else:
                    return None
            elif isinstance(current, (list, tuple)):
                if key.isascii() and key.isdigit():
                    idx = int(key)
                    if 0 <= idx < len(current):
                        current = current[idx]
                    else:
                        return None
                else:
                    return None
            else:
                return None
        else:
            idx = step.value
            assert isinstance(idx, int)
            if isinstance(current, (list, tuple)) and 0 <= idx < len(current):
                current = current[idx]
            else:
                return None
    return current


# ---------------------------------------------------------------------------
# Hand-Written Linear-Time Tokenizer (Zero Regexes)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Token:
    kind: str
    value: Any
    pos: int


def _is_ident_start(ch: str) -> bool:
    return ch.isascii() and (ch.isalpha() or ch == "_")


def _is_ident_part(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _is_path_seg_start(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _is_path_seg_part(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in ("_", "-"))


def _tokenize(src: str) -> List[_Token]:
    """Linear O(N) hand-written tokenizer for paths and boolean conditions."""
    if not isinstance(src, str):
        raise UnsafeExpressionError("Expression must be a string")
    if len(src) > MAX_EXPR_LENGTH:
        raise UnsafeExpressionError(
            f"Expression length {len(src)} exceeds maximum {MAX_EXPR_LENGTH}"
        )

    tokens: List[_Token] = []
    n = len(src)
    i = 0
    max_raw_tokens = MAX_EXPR_OPS * 4
    expect_path_segment = False

    while i < n:
        ch = src[i]

        if ch == "\x00":
            raise UnsafeExpressionError("Null byte is not allowed in expression")

        if ch in (" ", "\t", "\r", "\n"):
            if expect_path_segment:
                raise UnsafeExpressionError(
                    f"Unexpected whitespace after '.' at position {i}"
                )
            i += 1
            continue

        if len(tokens) >= max_raw_tokens:
            raise UnsafeExpressionError(
                f"Expression exceeds maximum token limit ({MAX_EXPR_OPS} ops)"
            )

        if expect_path_segment:
            if not _is_path_seg_start(ch):
                raise UnsafeExpressionError(
                    f"Invalid path segment starting with {ch!r} at position {i}"
                )
            start = i
            i += 1
            while i < n and _is_path_seg_part(src[i]):
                i += 1
            seg = src[start:i]
            tokens.append(_Token("PATH_SEG", seg, start))
            expect_path_segment = False
            continue

        # Single-char structural tokens
        if ch == ".":
            tokens.append(_Token("DOT", ".", i))
            expect_path_segment = True
            i += 1
            continue
        if ch == "(":
            tokens.append(_Token("LPAREN", "(", i))
            i += 1
            continue
        if ch == ")":
            tokens.append(_Token("RPAREN", ")", i))
            i += 1
            continue
        if ch == "[":
            tokens.append(_Token("LBRACKET", "[", i))
            i += 1
            continue
        if ch == "]":
            tokens.append(_Token("RBRACKET", "]", i))
            i += 1
            continue
        if ch == ",":
            tokens.append(_Token("COMMA", ",", i))
            i += 1
            continue
        if ch == "-":
            tokens.append(_Token("MINUS", "-", i))
            i += 1
            continue

        # Explicitly forbidden characters with clear messages
        if ch == ";":
            raise UnsafeExpressionError("Semicolon ';' is not allowed in expressions")

        # Comparison operators
        if ch == "=":
            if i + 1 < n and src[i + 1] == "=":
                tokens.append(_Token("OP", "==", i))
                i += 2
                continue
            raise UnsafeExpressionError("Assignment '=' is not allowed in expressions")

        if ch == "!":
            if i + 1 < n and src[i + 1] == "=":
                tokens.append(_Token("OP", "!=", i))
                i += 2
                continue
            raise UnsafeExpressionError(
                f"Unsupported operator '!' at position {i}; use 'not' or '!='"
            )

        if ch == "<":
            if i + 1 < n and src[i + 1] == "=":
                tokens.append(_Token("OP", "<=", i))
                i += 2
            else:
                tokens.append(_Token("OP", "<", i))
                i += 1
            continue

        if ch == ">":
            if i + 1 < n and src[i + 1] == "=":
                tokens.append(_Token("OP", ">=", i))
                i += 2
            else:
                tokens.append(_Token("OP", ">", i))
                i += 1
            continue

        # Quoted string literals
        if ch in ("'", '"'):
            quote = ch
            start = i
            i += 1
            buf: List[str] = []
            closed = False
            while i < n:
                c = src[i]
                if c in ("\x00", "\n", "\r"):
                    raise UnsafeExpressionError(
                        f"Illegal control character in string literal at position {i}"
                    )
                if c == "\\":
                    i += 1
                    if i >= n:
                        raise UnsafeExpressionError("Unterminated escape sequence in string")
                    esc = src[i]
                    if esc == "n":
                        buf.append("\n")
                    elif esc == "r":
                        buf.append("\r")
                    elif esc == "t":
                        buf.append("\t")
                    elif esc == "\\":
                        buf.append("\\")
                    elif esc == "'":
                        buf.append("'")
                    elif esc == '"':
                        buf.append('"')
                    else:
                        raise UnsafeExpressionError(
                            f"Unsupported escape sequence '\\{esc}' at position {i}"
                        )
                    i += 1
                    continue
                if c == quote:
                    closed = True
                    i += 1
                    break
                buf.append(c)
                i += 1
            if not closed:
                raise UnsafeExpressionError(
                    f"Unterminated string literal starting at position {start}"
                )
            tokens.append(_Token("STRING", "".join(buf), start))
            continue

        # Numeric literals (int / float)
        if ch.isascii() and ch.isdigit():
            start = i
            while i < n and src[i].isascii() and src[i].isdigit():
                i += 1
            is_float = False
            if i < n and src[i] == ".":
                if i + 1 < n and src[i + 1].isascii() and src[i + 1].isdigit():
                    is_float = True
                    i += 1
                    while i < n and src[i].isascii() and src[i].isdigit():
                        i += 1
                else:
                    raise UnsafeExpressionError(
                        f"Malformed numeric literal at position {start}"
                    )
            if i < n and _is_ident_start(src[i]):
                raise UnsafeExpressionError(
                    f"Invalid identifier suffix on numeric literal at position {start}"
                )
            raw_num = src[start:i]
            if is_float:
                tokens.append(_Token("FLOAT", float(raw_num), start))
            else:
                tokens.append(_Token("INT", int(raw_num), start))
            continue

        # Identifiers and keywords
        if _is_ident_start(ch):
            start = i
            i += 1
            while i < n and _is_ident_part(src[i]):
                i += 1
            word = src[start:i]
            if word in _KEYWORDS:
                tokens.append(_Token("KW", word, start))
            else:
                tokens.append(_Token("IDENT", word, start))
            continue

        raise UnsafeExpressionError(f"Unexpected token character {ch!r} at position {i}")

    if expect_path_segment:
        raise UnsafeExpressionError("Trailing '.' in expression is not allowed")

    tokens.append(_Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------------------
# AST Nodes & Recursive-Descent Parser
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _LiteralNode:
    value: Any


@dataclass(frozen=True)
class _ListNode:
    items: Tuple[Any, ...]


@dataclass(frozen=True)
class _PathNode:
    steps: Tuple[_PathStep, ...]


@dataclass(frozen=True)
class _UnaryNode:
    op: str  # "not" or "exists"
    operand: Any


@dataclass(frozen=True)
class _BinaryNode:
    op: str  # "and", "or", or comparison op
    left: Any
    right: Any


class _Parser:
    """Recursive-descent parser enforcing INV-WF-10 depth and op limits."""

    def __init__(self, tokens: Sequence[_Token]) -> None:
        self._tokens = tokens
        self._pos = 0
        self._ops = 0

    @property
    def ops_count(self) -> int:
        return self._ops

    def _bump_ops(self, count: int = 1) -> None:
        self._ops += count
        if self._ops > MAX_EXPR_OPS:
            raise UnsafeExpressionError(
                f"Expression operation count exceeds maximum {MAX_EXPR_OPS}"
            )

    def _peek(self, offset: int = 0) -> _Token:
        idx = self._pos + offset
        if idx >= len(self._tokens):
            return self._tokens[-1]
        return self._tokens[idx]

    def _advance(self) -> _Token:
        tok = self._peek()
        if self._pos < len(self._tokens) - 1:
            self._pos += 1
        return tok

    def parse_path_only(self) -> _PathNode:
        """Parse a standalone {{ path }} expression with zero trailing tokens."""
        tok = self._peek()
        if tok.kind == "EOF":
            raise UnsafeExpressionError("Empty template expression")
        if tok.kind not in ("IDENT", "KW"):
            raise UnsafeExpressionError(
                f"Template expression must be an allowed path, got {tok.kind}"
            )
        node = self._parse_path()
        if self._peek().kind == "LPAREN":
            raise UnsafeExpressionError("Function calls are not allowed in expressions")
        if self._peek().kind != "EOF":
            extra = self._peek()
            raise UnsafeExpressionError(
                f"Unexpected token {extra.value!r} in template path expression"
            )
        return node

    def parse_condition(self) -> Any:
        """Parse a complete boolean condition expression."""
        if self._peek().kind == "EOF":
            raise UnsafeExpressionError("Empty condition expression")
        node = self._parse_or(depth=0)
        if self._peek().kind != "EOF":
            extra = self._peek()
            raise UnsafeExpressionError(
                f"Unexpected trailing token {extra.value!r} at position {extra.pos}"
            )
        return node

    def _parse_or(self, depth: int) -> Any:
        left = self._parse_and(depth)
        while self._peek().kind == "KW" and self._peek().value == "or":
            self._advance()
            self._bump_ops()
            right = self._parse_and(depth)
            left = _BinaryNode("or", left, right)
        return left

    def _parse_and(self, depth: int) -> Any:
        left = self._parse_not(depth)
        while self._peek().kind == "KW" and self._peek().value == "and":
            self._advance()
            self._bump_ops()
            right = self._parse_not(depth)
            left = _BinaryNode("and", left, right)
        return left

    def _parse_not(self, depth: int) -> Any:
        tok = self._peek()
        if tok.kind == "KW" and tok.value in ("not", "exists"):
            next_depth = depth + 1
            if next_depth > MAX_EXPR_DEPTH:
                raise UnsafeExpressionError(
                    f"Expression nesting depth exceeds maximum {MAX_EXPR_DEPTH}"
                )
            op = self._advance().value
            self._bump_ops()
            operand = self._parse_not(next_depth)
            return _UnaryNode(op, operand)
        return self._parse_comparison(depth)

    def _parse_comparison(self, depth: int) -> Any:
        left = self._parse_primary(depth)
        tok = self._peek()

        comp_op: Optional[str] = None
        if tok.kind == "OP":
            comp_op = self._advance().value
        elif tok.kind == "KW" and tok.value in ("in", "contains", "startswith", "endswith"):
            comp_op = self._advance().value
        elif tok.kind == "KW" and tok.value == "not":
            nxt = self._peek(1)
            if nxt.kind == "KW" and nxt.value == "in":
                self._advance()
                self._advance()
                comp_op = "not in"
            else:
                raise UnsafeExpressionError(
                    f"Unexpected 'not' at position {tok.pos}; expected 'not in'"
                )

        if comp_op is not None:
            if comp_op not in _COMPARISON_OPS:
                raise UnsafeExpressionError(f"Unsupported comparison operator {comp_op!r}")
            self._bump_ops()
            right = self._parse_primary(depth)
            return _BinaryNode(comp_op, left, right)

        return left

    def _parse_primary(self, depth: int) -> Any:
        tok = self._peek()

        # Grouped expression: ( ... )
        if tok.kind == "LPAREN":
            next_depth = depth + 1
            if next_depth > MAX_EXPR_DEPTH:
                raise UnsafeExpressionError(
                    f"Parentheses nesting depth exceeds maximum {MAX_EXPR_DEPTH}"
                )
            self._advance()
            inner = self._parse_or(next_depth)
            if self._peek().kind != "RPAREN":
                raise UnsafeExpressionError(
                    f"Unclosed '(' starting at position {tok.pos}"
                )
            self._advance()
            return inner

        # Flat literal list: [a, b, c]
        if tok.kind == "LBRACKET":
            return self._parse_literal_list()

        # Scalar literals
        if tok.kind in ("STRING", "INT", "FLOAT"):
            self._advance()
            self._bump_ops()
            return _LiteralNode(tok.value)

        if tok.kind == "MINUS":
            return _LiteralNode(self._parse_negative_number())

        if tok.kind == "KW":
            if tok.value in ("true", "True"):
                self._advance()
                self._bump_ops()
                return _LiteralNode(True)
            if tok.value in ("false", "False"):
                self._advance()
                self._bump_ops()
                return _LiteralNode(False)
            if tok.value in ("null", "None"):
                self._advance()
                self._bump_ops()
                return _LiteralNode(None)
            raise UnsafeExpressionError(
                f"Unexpected keyword {tok.value!r} at position {tok.pos}"
            )

        # Path reference
        if tok.kind == "IDENT":
            node = self._parse_path()
            if self._peek().kind == "LPAREN":
                raise UnsafeExpressionError("Function calls are not allowed in expressions")
            return node

        raise UnsafeExpressionError(
            f"Unexpected token {tok.value!r} ({tok.kind}) at position {tok.pos}"
        )

    def _parse_negative_number(self) -> Union[int, float]:
        minus_tok = self._advance()
        num_tok = self._peek()
        if num_tok.kind not in ("INT", "FLOAT"):
            raise UnsafeExpressionError(
                f"Expected numeric literal after '-' at position {minus_tok.pos}"
            )
        self._advance()
        self._bump_ops()
        return -num_tok.value

    def _parse_scalar_literal(self) -> Any:
        tok = self._peek()
        if tok.kind in ("STRING", "INT", "FLOAT"):
            self._advance()
            self._bump_ops()
            return tok.value
        if tok.kind == "MINUS":
            return self._parse_negative_number()
        if tok.kind == "KW":
            if tok.value in ("true", "True"):
                self._advance()
                self._bump_ops()
                return True
            if tok.value in ("false", "False"):
                self._advance()
                self._bump_ops()
                return False
            if tok.value in ("null", "None"):
                self._advance()
                self._bump_ops()
                return None
        if tok.kind == "LBRACKET":
            raise UnsafeExpressionError(
                "Nested lists are not allowed; only flat literal lists are supported"
            )
        raise UnsafeExpressionError(
            f"List literals may only contain scalar literals, got {tok.value!r} at position {tok.pos}"
        )

    def _parse_literal_list(self) -> _ListNode:
        start_tok = self._advance()  # consume '['
        self._bump_ops()
        items: List[Any] = []
        if self._peek().kind != "RBRACKET":
            items.append(self._parse_scalar_literal())
            while self._peek().kind == "COMMA":
                self._advance()
                items.append(self._parse_scalar_literal())
        if self._peek().kind != "RBRACKET":
            raise UnsafeExpressionError(
                f"Unclosed '[' starting at position {start_tok.pos}"
            )
        self._advance()
        return _ListNode(tuple(items))

    def _parse_path(self) -> _PathNode:
        root_tok = self._advance()
        root_name = str(root_tok.value)
        if self._peek().kind == "LPAREN":
            raise UnsafeExpressionError(
                f"Function calls ({root_name}(...)) are not allowed in expressions"
            )
        steps: List[_PathStep] = [_PathStep("key", root_name)]
        self._bump_ops()

        while True:
            tok = self._peek()
            if tok.kind == "DOT":
                self._advance()
                seg_tok = self._peek()
                if seg_tok.kind != "PATH_SEG":
                    raise UnsafeExpressionError(
                        f"Expected path segment after '.' at position {tok.pos}"
                    )
                self._advance()
                steps.append(_PathStep("key", str(seg_tok.value)))
                self._bump_ops()
            elif tok.kind == "LBRACKET":
                self._advance()
                idx_tok = self._peek()
                if idx_tok.kind == "MINUS":
                    raise UnsafeExpressionError("Negative list index is not allowed")
                if idx_tok.kind != "INT":
                    raise UnsafeExpressionError(
                        f"Bracket index must be a non-negative integer at position {idx_tok.pos}"
                    )
                self._advance()
                idx_val = int(idx_tok.value)
                if idx_val < 0:
                    raise UnsafeExpressionError("Negative list index is not allowed")
                if self._peek().kind != "RBRACKET":
                    raise UnsafeExpressionError(
                        f"Expected ']' after list index at position {tok.pos}"
                    )
                self._advance()
                steps.append(_PathStep("index", idx_val))
                self._bump_ops()
            else:
                break

        if self._peek().kind == "LPAREN":
            raise UnsafeExpressionError("Function calls are not allowed in expressions")

        _validate_path_steps(steps)
        return _PathNode(tuple(steps))


# ---------------------------------------------------------------------------
# Safe AST Evaluation
# ---------------------------------------------------------------------------


def _values_equal(lhs: Any, rhs: Any) -> bool:
    if isinstance(lhs, bool) != isinstance(rhs, bool):
        return False
    return bool(lhs == rhs)


def _eval_ordered(op: str, lhs: Any, rhs: Any) -> bool:
    if lhs is None or rhs is None:
        return False
    if isinstance(lhs, bool) or isinstance(rhs, bool):
        return False
    both_num = isinstance(lhs, (int, float)) and isinstance(rhs, (int, float))
    both_str = isinstance(lhs, str) and isinstance(rhs, str)
    if not (both_num or both_str):
        return False
    if op == "<":
        return bool(lhs < rhs)
    if op == "<=":
        return bool(lhs <= rhs)
    if op == ">":
        return bool(lhs > rhs)
    if op == ">=":
        return bool(lhs >= rhs)
    return False


def _eval_in(needle: Any, haystack: Any) -> bool:
    if haystack is None:
        return False
    if isinstance(haystack, (list, tuple, set, frozenset)):
        return any(_values_equal(needle, item) for item in haystack)
    if isinstance(haystack, dict):
        try:
            return needle in haystack
        except TypeError:
            return False
    if isinstance(haystack, str):
        return isinstance(needle, str) and (needle in haystack)
    return False


def _eval_ast(node: Any, context: dict[str, Any]) -> Any:
    if isinstance(node, _LiteralNode):
        return node.value
    if isinstance(node, _ListNode):
        return list(node.items)
    if isinstance(node, _PathNode):
        return _resolve_path_steps(node.steps, context)
    if isinstance(node, _UnaryNode):
        val = _eval_ast(node.operand, context)
        if node.op == "not":
            return not bool(val)
        if node.op == "exists":
            return val is not None
        raise UnsafeExpressionError(f"Unsupported unary operator {node.op!r}")
    if isinstance(node, _BinaryNode):
        if node.op == "and":
            return bool(_eval_ast(node.left, context)) and bool(
                _eval_ast(node.right, context)
            )
        if node.op == "or":
            return bool(_eval_ast(node.left, context)) or bool(
                _eval_ast(node.right, context)
            )

        lhs = _eval_ast(node.left, context)
        rhs = _eval_ast(node.right, context)

        if node.op == "==":
            return _values_equal(lhs, rhs)
        if node.op == "!=":
            return not _values_equal(lhs, rhs)
        if node.op in ("<", "<=", ">", ">="):
            return _eval_ordered(node.op, lhs, rhs)
        if node.op == "in":
            return _eval_in(lhs, rhs)
        if node.op == "not in":
            return not _eval_in(lhs, rhs)
        if node.op == "contains":
            return _eval_in(rhs, lhs)
        if node.op == "startswith":
            return isinstance(lhs, str) and isinstance(rhs, str) and lhs.startswith(rhs)
        if node.op == "endswith":
            return isinstance(lhs, str) and isinstance(rhs, str) and lhs.endswith(rhs)

        raise UnsafeExpressionError(f"Unsupported binary operator {node.op!r}")

    raise UnsafeExpressionError(f"Unsupported AST node type: {type(node).__name__}")


# ---------------------------------------------------------------------------
# Template Scanner & Resolution (Linear O(N), Zero Regexes)
# ---------------------------------------------------------------------------


def _scan_template_parts(template: str) -> List[Tuple[str, str]]:
    """Split a template string into ('lit', text) and ('expr', inner) parts.

    Strictly rejects unmatched '{{', nested '{{' inside '{{...}}', and
    unmatched '}}' outside '{{...}}'.
    """
    parts: List[Tuple[str, str]] = []
    n = len(template)
    i = 0
    lit_start = 0

    while i < n:
        if template[i] == "{" and i + 1 < n and template[i + 1] == "{":
            if i > lit_start:
                parts.append(("lit", template[lit_start:i]))
            expr_start = i + 2
            j = expr_start
            found_close = False
            while j < n:
                if template[j] == "{" and j + 1 < n and template[j + 1] == "{":
                    raise UnsafeExpressionError(
                        f"Nested '{{{{' inside template expression at position {j}"
                    )
                if template[j] == "}" and j + 1 < n and template[j + 1] == "}":
                    found_close = True
                    break
                if j - expr_start >= MAX_EXPR_LENGTH:
                    raise UnsafeExpressionError(
                        f"Template expression length exceeds maximum {MAX_EXPR_LENGTH}"
                    )
                j += 1
            if not found_close:
                raise UnsafeExpressionError(
                    f"Unmatched '{{{{' without closing '}}}}' at position {i}"
                )
            inner = template[expr_start:j]
            if len(inner) > MAX_EXPR_LENGTH:
                raise UnsafeExpressionError(
                    f"Template expression length {len(inner)} exceeds maximum {MAX_EXPR_LENGTH}"
                )
            stripped_inner = inner.strip()
            if not stripped_inner:
                raise UnsafeExpressionError(
                    f"Empty template expression '{{{{}}}}' at position {i}"
                )
            parts.append(("expr", stripped_inner))
            i = j + 2
            lit_start = i
            continue

        if template[i] == "}" and i + 1 < n and template[i + 1] == "}":
            raise UnsafeExpressionError(
                f"Unmatched '}}}}' without opening '{{{{' at position {i}"
            )

        i += 1

    if lit_start < n:
        parts.append(("lit", template[lit_start:n]))

    return parts


def _parse_template_path(expr: str) -> Tuple[_PathNode, int]:
    tokens = _tokenize(expr)
    parser = _Parser(tokens)
    node = parser.parse_path_only()
    return node, parser.ops_count


def _resolve_string(template: str, context: dict[str, Any]) -> Any:
    if "{{" not in template and "}}" not in template:
        return template

    parts = _scan_template_parts(template)
    if not parts:
        return template

    # Parse and validate every expression first (no partial execution on bad templates)
    parsed_parts: List[Tuple[str, Any]] = []
    total_ops = 0
    for kind, payload in parts:
        if kind == "expr":
            path_node, ops = _parse_template_path(payload)
            total_ops += ops
            if total_ops > MAX_EXPR_OPS:
                raise UnsafeExpressionError(
                    f"Template total expression operations ({total_ops}) exceed maximum {MAX_EXPR_OPS}"
                )
            parsed_parts.append(("expr", path_node))
        else:
            parsed_parts.append(("lit", payload))

    # If the entire stripped string is a single {{ expr }}, return the exact native value.
    non_ws_parts = [
        (k, v) for (k, v) in parsed_parts if not (k == "lit" and v.strip() == "")
    ]
    if len(non_ws_parts) == 1 and non_ws_parts[0][0] == "expr":
        return _resolve_path_steps(non_ws_parts[0][1].steps, context)

    # Embedded interpolation: stringify values (None -> "")
    out: List[str] = []
    for kind, payload in parsed_parts:
        if kind == "lit":
            out.append(payload)
        else:
            val = _resolve_path_steps(payload.steps, context)
            if val is None:
                out.append("")
            else:
                out.append(str(val))
    return "".join(out)


def _resolve_recursive(value: Any, context: dict[str, Any], depth: int) -> Any:
    if isinstance(value, str):
        return _resolve_string(value, context)

    if isinstance(value, list):
        next_depth = depth + 1
        if next_depth > MAX_EXPR_DEPTH:
            raise UnsafeExpressionError(
                f"Template container nesting depth exceeds maximum {MAX_EXPR_DEPTH}"
            )
        return [_resolve_recursive(item, context, next_depth) for item in value]

    if isinstance(value, tuple):
        next_depth = depth + 1
        if next_depth > MAX_EXPR_DEPTH:
            raise UnsafeExpressionError(
                f"Template container nesting depth exceeds maximum {MAX_EXPR_DEPTH}"
            )
        return tuple(_resolve_recursive(item, context, next_depth) for item in value)

    if isinstance(value, dict):
        next_depth = depth + 1
        if next_depth > MAX_EXPR_DEPTH:
            raise UnsafeExpressionError(
                f"Template container nesting depth exceeds maximum {MAX_EXPR_DEPTH}"
            )
        resolved: dict[Any, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and ("{{" in k or "}}" in k):
                rk = _resolve_string(k, context)
                k = "" if rk is None else str(rk)
            resolved[k] = _resolve_recursive(v, context, next_depth)
        return resolved

    return value


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def resolve_template(value: Any, context: dict[str, Any]) -> Any:
    """Recursively resolve ``{{...}}`` template expressions in strings, lists, and dicts.

    If a string's entire stripped content is a single ``{{ expr }}`` placeholder,
    returns the exact native Python value resolved from ``context``. Otherwise,
    interpolates stringified values with ``None`` rendered as ``""``.
    """
    ctx = context if isinstance(context, dict) else {}
    return _resolve_recursive(value, ctx, depth=0)


def evaluate_condition(expr: str, context: dict[str, Any]) -> bool:
    """Safely parse and evaluate a boolean workflow condition expression."""
    if not isinstance(expr, str):
        raise UnsafeExpressionError("Condition expression must be a string")
    if len(expr) > MAX_EXPR_LENGTH:
        raise UnsafeExpressionError(
            f"Expression length {len(expr)} exceeds maximum {MAX_EXPR_LENGTH}"
        )
    if not expr.strip():
        raise UnsafeExpressionError("Condition expression must not be empty")

    tokens = _tokenize(expr)
    parser = _Parser(tokens)
    ast_root = parser.parse_condition()
    ctx = context if isinstance(context, dict) else {}
    return bool(_eval_ast(ast_root, ctx))


def validate_template(value: Any) -> None:
    """Validate all ``{{...}}`` template expressions in ``value`` without runtime data."""
    resolve_template(value, {})


def validate_condition(expr: str) -> None:
    """Validate syntax and INV-WF-10 safety rules of a condition expression."""
    if not isinstance(expr, str):
        raise UnsafeExpressionError("Condition expression must be a string")
    if len(expr) > MAX_EXPR_LENGTH:
        raise UnsafeExpressionError(
            f"Expression length {len(expr)} exceeds maximum {MAX_EXPR_LENGTH}"
        )
    if not expr.strip():
        raise UnsafeExpressionError("Condition expression must not be empty")

    tokens = _tokenize(expr)
    parser = _Parser(tokens)
    parser.parse_condition()
