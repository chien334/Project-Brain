# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Cryptographic delegation, single-use task leases, anti-SSRF URL guard & audit log.

Implements Phase 2 security invariants from
``docs/specs/ges-live-graph-and-workflows.spec.md``:
- ``INV-WF-07``: Single-use HMAC-SHA256 scoped task leases (``pblease.v1.*``),
  fail-closed >= 32-byte signing key, constant-time verification, and atomic
  DB consumption (``rowcount == 1`` inside ``atomic_txn()``).
- ``INV-WF-08``: Strict URL prefix allowlist validation and target URL matching
  (``http``/``https`` only; blocks wildcards, userinfo, backslashes, traversal,
  obfuscated numeric IPv4 literals, IMDS/link-local/unspecified addresses, and
  sibling-host/sibling-path prefix confusion) plus fail-closed CIDR matching.
- ``INV-WF-09``: Atomic lease revocation for clients and runs (revokes active
  ``issued`` and ``consumed`` leases by default so post-kill callbacks fail
  closed with ``lease_revoked``).
- ``INV-WF-11``: Append-only DLP-masked immutable audit log backed by SHA-256
  payload digests (never stores raw tokens, leases, or secret material).

Schema alignment: uses exact Spec §3.2.7 / Plan §2.2 ANSI dual-dialect columns
for ``workflow_task_leases`` (``exp_at``, ``nonce``, ``risk_level``,
``allowed_url_prefixes_json``, ``max_duration_sec``),
``workflow_enrollment_tokens``, and ``workflow_audit_logs``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
from typing import Any, Mapping, Sequence
from urllib.parse import unquote, urlsplit

from ..core.config import pb_getenv
from ..gateway.db_tx import atomic_txn, execute_rowcount, fetchone
from ..gateway.dlp import mask_object, mask_text

LEASE_VERSION = 1
LEASE_PREFIX = "pblease.v1."
ENROLLMENT_TOKEN_PREFIX = "pb_enr_"
CLIENT_TOKEN_PREFIX = "pb_cli_"

MIN_SIGNING_KEY_BYTES = 32
DEFAULT_LEASE_MAX_TTL_SECONDS = 300
MIN_LEASE_MAX_TTL_SECONDS = 10
MAX_LEASE_MAX_TTL_SECONDS = 1800
MAX_FUTURE_IAT_SKEW_SECONDS = 30

DEFAULT_ENROLLMENT_TTL_SECONDS = 900
MAX_ENROLLMENT_TTL_SECONDS = 86400

_MAX_TOKEN_CHARS = 8192
_MAX_URL_CHARS = 2048
_MAX_URL_PREFIXES = 64
_MAX_CIDR_ENTRIES = 64
_MAX_EVENT_TYPE_CHARS = 128
_MAX_DECODE_ROUNDS = 3

VALID_RISK_LEVELS: frozenset[str] = frozenset({"low", "medium", "high"})
VALID_AUDIT_OUTCOMES: frozenset[str] = frozenset({"ok", "denied", "blocked", "failed"})

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_DNS_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")
_NUMERIC_HOST_LABEL_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|\d+)$")
_ENCODED_SLASH_RE = re.compile(r"%(?:2f|5c)", re.IGNORECASE)
_WF_SECRET_TOKEN_RE = re.compile(
    r"(?:pblease\.v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|"
    r"\b(?:pb_enr|pb_cli)_[A-Za-z0-9_-]{8,}\b)"
)

_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
_DEFAULT_PORTS: dict[str, int] = {"http": 80, "https": 443}

_FORBIDDEN_METADATA_HOSTS: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata.internal",
        "instance-data",
        "instance-data.ec2.internal",
        "metadata.azure.internal",
    }
)

_BLOCKED_IP_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),   # IPv4 link-local & cloud IMDS
    ipaddress.ip_network("0.0.0.0/8"),        # IPv4 unspecified / "this network"
    ipaddress.ip_network("100.100.100.200/32"),  # Alibaba Cloud IMDS
    ipaddress.ip_network("fe80::/10"),        # IPv6 link-local
    ipaddress.ip_network("::/128"),           # IPv6 unspecified
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS IPv6 IMDS
    ipaddress.ip_network("fec0::/10"),        # Deprecated IPv6 site-local
)

_REQUIRED_LEASE_CLAIMS: frozenset[str] = frozenset(
    {
        "v",
        "jti",
        "nonce",
        "run_id",
        "step_run_id",
        "client_id",
        "project_id",
        "capability_id",
        "risk_level",
        "allowed_url_prefixes",
        "max_duration_sec",
        "iat",
        "exp",
    }
)


class LeaseSecurityError(PermissionError):
    """Raised when signing key, lease, enrollment token, or URL validation fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "invalid_lease_format",
        status_code: int = 403,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get_signing_key() -> bytes:
    """Return HMAC-SHA256 lease signing key, failing closed if < 32 bytes.

    Reads ``PB_WF_LEASE_SIGNING_KEY`` dynamically via ``pb_getenv``. Falls back
    to ``PB_SECRET_KEY`` only when ``PB_WF_LEASE_SIGNING_KEY`` is unset or empty
    so an explicitly configured weak key is never masked.
    """
    raw_wf = pb_getenv("PB_WF_LEASE_SIGNING_KEY")
    if raw_wf is not None and str(raw_wf) != "":
        raw = str(raw_wf).strip()
    else:
        raw = str(pb_getenv("PB_SECRET_KEY") or "").strip()

    server_mode = str(pb_getenv("PB_SERVER_MODE") or "standard").strip().lower()
    key_bytes = raw.encode("utf-8")
    if len(key_bytes) < MIN_SIGNING_KEY_BYTES:
        raise LeaseSecurityError(
            "Workflow lease signing key is missing or shorter than 32 bytes "
            f"(server_mode={server_mode}).",
            code="lease_signing_key_weak",
            status_code=503,
        )
    return key_bytes


def _get_lease_max_ttl_seconds() -> int:
    """Read and clamp ``PB_WF_LEASE_MAX_TTL_SECONDS`` to ``10..1800``."""
    raw = pb_getenv("PB_WF_LEASE_MAX_TTL_SECONDS")
    try:
        parsed = int(str(raw).strip()) if raw is not None and str(raw).strip() else DEFAULT_LEASE_MAX_TTL_SECONDS
    except (TypeError, ValueError):
        parsed = DEFAULT_LEASE_MAX_TTL_SECONDS
    return max(MIN_LEASE_MAX_TTL_SECONDS, min(MAX_LEASE_MAX_TTL_SECONDS, parsed))


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    if not encoded or not _B64URL_RE.fullmatch(encoded):
        raise LeaseSecurityError(
            "Invalid base64url segment in task lease.",
            code="invalid_lease_format",
        )
    padding = "=" * (-len(encoded) % 4)
    try:
        decoded = base64.urlsafe_b64decode((encoded + padding).encode("ascii"))
    except Exception as exc:
        raise LeaseSecurityError(
            "Malformed base64url segment in task lease.",
            code="invalid_lease_format",
        ) from exc
    if _b64url_encode(decoded) != encoded:
        raise LeaseSecurityError(
            "Non-canonical base64url encoding in task lease.",
            code="invalid_lease_format",
        )
    return decoded


def _canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def _compute_lease_sig(signing_key: bytes, b64_payload: str) -> str:
    signing_input = f"{LEASE_PREFIX}{b64_payload}".encode("ascii")
    digest = hmac.new(signing_key, signing_input, hashlib.sha256).digest()
    return _b64url_encode(digest)


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a non-empty string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must be a non-empty string.")
    return cleaned


def _scrub_workflow_tokens(text: str) -> str:
    return _WF_SECRET_TOKEN_RE.sub("[REDACTED:workflow-token]", text)


def _mask_audit_value(value: Any) -> Any:
    """Apply DLP masking plus workflow token redaction without mutating input."""
    masked, _ = mask_object(value)

    def _scrub(node: Any) -> Any:
        if isinstance(node, str):
            return _scrub_workflow_tokens(node)
        if isinstance(node, dict):
            return {_scrub_workflow_tokens(str(k)): _scrub(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_scrub(item) for item in node]
        return node

    return _scrub(masked)


def _is_blocked_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [addr]
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            candidates.append(addr.ipv4_mapped)
        elif int(addr) > 1 and (int(addr) >> 32) == 0:
            # IPv4-compatible IPv6 (e.g. ::169.254.169.254, excluding ::1 loopback)
            candidates.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
    for cand in candidates:
        if cand.is_link_local or cand.is_unspecified or cand.is_multicast:
            return True
        for net in _BLOCKED_IP_NETWORKS:
            if cand.version == net.version and cand in net:
                return True
    return False


def _has_path_traversal(raw_path: str) -> bool:
    if _ENCODED_SLASH_RE.search(raw_path):
        return True
    candidate = raw_path
    for _ in range(_MAX_DECODE_ROUNDS):
        if "\\" in candidate or "\x00" in candidate:
            return True
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in candidate):
            return True
        for seg in candidate.split("/"):
            if seg in (".", ".."):
                return True
        decoded = unquote(candidate)
        if decoded == candidate:
            break
        candidate = decoded
    else:
        # Reject suspicious deeply nested percent-encoding chains.
        if unquote(candidate) != candidate:
            return True
    return False


def _parse_and_validate_url(
    url: Any,
    *,
    allow_query_fragment: bool,
    error_code: str,
) -> tuple[str, str, int, str, str]:
    """Validate and canonicalize an HTTP(S) URL.

    Returns ``(scheme, host_key, effective_port, path, canonical_url)``.
    ``host_key`` is lowercased with trailing dot stripped and canonicalized for
    IP literals (without unwrapping IPv4-mapped IPv6 so comparisons fail closed).
    """
    if not isinstance(url, str) or not url or len(url) > _MAX_URL_CHARS:
        raise LeaseSecurityError(
            "URL must be a non-empty string within length limits.",
            code=error_code,
            status_code=400,
        )
    if any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in url):
        raise LeaseSecurityError(
            "URL must not contain control characters or whitespace.",
            code=error_code,
            status_code=400,
        )
    if "\\" in url:
        raise LeaseSecurityError(
            "URL must not contain backslashes.",
            code=error_code,
            status_code=400,
        )

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise LeaseSecurityError(
            f"URL scheme '{scheme or 'empty'}' is not allowed; only http/https permitted.",
            code=error_code,
            status_code=400,
        )
    if "*" in scheme:
        raise LeaseSecurityError(
            "Wildcard characters are not allowed in URL scheme.",
            code=error_code,
            status_code=400,
        )

    netloc = parts.netloc
    if not netloc:
        raise LeaseSecurityError(
            "URL must include a non-empty host.",
            code=error_code,
            status_code=400,
        )
    if "@" in netloc:
        raise LeaseSecurityError(
            "URL must not contain userinfo credentials.",
            code=error_code,
            status_code=400,
        )
    if "*" in netloc:
        raise LeaseSecurityError(
            "Wildcard characters are not allowed in URL host.",
            code=error_code,
            status_code=400,
        )
    if "%" in netloc:
        raise LeaseSecurityError(
            "Percent-encoding and IPv6 zone identifiers are not allowed in URL host.",
            code=error_code,
            status_code=400,
        )

    if netloc.endswith(":"):
        raise LeaseSecurityError(
            "URL contains an empty port.",
            code=error_code,
            status_code=400,
        )
    try:
        explicit_port = parts.port
    except ValueError as exc:
        raise LeaseSecurityError(
            "URL contains an invalid port.",
            code=error_code,
            status_code=400,
        ) from exc

    raw_host = parts.hostname
    if not raw_host:
        raise LeaseSecurityError(
            "URL must include a valid hostname.",
            code=error_code,
            status_code=400,
        )

    norm_host = raw_host.rstrip(".").lower()
    if not norm_host:
        raise LeaseSecurityError(
            "URL hostname is empty after normalization.",
            code=error_code,
            status_code=400,
        )
    if (
        norm_host in _FORBIDDEN_METADATA_HOSTS
        or norm_host.endswith(".metadata.google.internal")
    ):
        raise LeaseSecurityError(
            "Cloud metadata hosts are blocked.",
            code=error_code,
            status_code=400,
        )

    parsed_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        parsed_ip = ipaddress.ip_address(norm_host)
    except ValueError:
        parsed_ip = None

    if parsed_ip is not None:
        if _is_blocked_ip(parsed_ip):
            raise LeaseSecurityError(
                "Link-local, unspecified, multicast, or IMDS IP addresses are blocked.",
                code=error_code,
                status_code=400,
            )
        host_key = str(parsed_ip)
        host_display = f"[{host_key}]" if parsed_ip.version == 6 else host_key
    else:
        labels = norm_host.split(".")
        if all(lbl and _NUMERIC_HOST_LABEL_RE.fullmatch(lbl) for lbl in labels):
            raise LeaseSecurityError(
                "Non-canonical numeric IP hostnames are blocked.",
                code=error_code,
                status_code=400,
            )
        if not _DNS_HOST_RE.fullmatch(norm_host) or ".." in norm_host or any(not lbl for lbl in labels):
            raise LeaseSecurityError(
                "URL contains an invalid hostname.",
                code=error_code,
                status_code=400,
            )
        host_key = norm_host
        host_display = norm_host

    if not allow_query_fragment:
        if "?" in url or "#" in url:
            raise LeaseSecurityError(
                "URL prefix must contain only scheme, host, optional port, and path.",
                code=error_code,
                status_code=400,
            )
        if "*" in parts.path:
            raise LeaseSecurityError(
                "Wildcard characters are not allowed in URL prefix path.",
                code=error_code,
                status_code=400,
            )

    path = parts.path or "/"
    if not path.startswith("/"):
        raise LeaseSecurityError(
            "URL path must begin with '/'.",
            code=error_code,
            status_code=400,
        )
    if _has_path_traversal(path):
        raise LeaseSecurityError(
            "URL path must not contain traversal or encoded slash segments.",
            code=error_code,
            status_code=400,
        )

    default_port = _DEFAULT_PORTS[scheme]
    effective_port = default_port if explicit_port is None else explicit_port
    port_suffix = "" if effective_port == default_port else f":{effective_port}"
    canonical = f"{scheme}://{host_display}{port_suffix}{path}"
    if allow_query_fragment:
        if parts.query:
            canonical = f"{canonical}?{parts.query}"
        if parts.fragment:
            canonical = f"{canonical}#{parts.fragment}"
    return scheme, host_key, effective_port, path, canonical


# ---------------------------------------------------------------------------
# Token & enrollment primitives
# ---------------------------------------------------------------------------


def hash_token(raw_token: str) -> str:
    """Return lowercase SHA-256 hex digest of ``raw_token``."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def mint_enrollment_token(
    project_id: str,
    created_by: str,
    ttl_sec: int = DEFAULT_ENROLLMENT_TTL_SECONDS,
) -> tuple[str, dict[str, Any]]:
    """Mint a one-time enrollment token, storing only its SHA-256 hash."""
    clean_project = _require_non_empty_str(project_id, "project_id")
    clean_creator = _require_non_empty_str(created_by, "created_by")
    if isinstance(ttl_sec, bool) or not isinstance(ttl_sec, int) or ttl_sec <= 0:
        raise ValueError("ttl_sec must be a positive integer.")
    eff_ttl = min(ttl_sec, MAX_ENROLLMENT_TTL_SECONDS)

    raw_token = f"{ENROLLMENT_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    token_hash = hash_token(raw_token)
    token_id = f"enr_{secrets.token_hex(12)}"
    now = int(time.time())
    expires_at = now + eff_ttl

    with atomic_txn():
        execute_rowcount(
            "INSERT INTO workflow_enrollment_tokens ("
            "token_id, token_hash, project_id, created_by, used_by_client_id, "
            "expires_at, used_at, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (token_id, token_hash, clean_project, clean_creator, None, expires_at, None, now),
        )

    row = {
        "token_id": token_id,
        "token_hash": token_hash,
        "project_id": clean_project,
        "created_by": clean_creator,
        "used_by_client_id": None,
        "expires_at": expires_at,
        "used_at": None,
        "created_at": now,
    }
    return raw_token, row


def consume_enrollment_token(raw_token: str, client_id: str) -> dict[str, Any]:
    """Atomically consume a single-use enrollment token inside ``atomic_txn()``."""
    if (
        not isinstance(raw_token, str)
        or not raw_token
        or len(raw_token) > _MAX_TOKEN_CHARS
        or not raw_token.startswith(ENROLLMENT_TOKEN_PREFIX)
    ):
        raise LeaseSecurityError(
            "Invalid enrollment token format.",
            code="invalid_enrollment_token",
        )
    clean_client_id = _require_non_empty_str(client_id, "client_id")
    token_hash = hash_token(raw_token)
    now = int(time.time())

    with atomic_txn():
        rc = execute_rowcount(
            "UPDATE workflow_enrollment_tokens "
            "SET used_at = ?, used_by_client_id = ? "
            "WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?",
            (now, clean_client_id, token_hash, now),
        )
        if rc != 1:
            existing = fetchone(
                "SELECT token_id, project_id, created_by, used_by_client_id, "
                "expires_at, used_at, created_at "
                "FROM workflow_enrollment_tokens WHERE token_hash = ?",
                (token_hash,),
            )
            if not existing:
                raise LeaseSecurityError(
                    "Enrollment token is invalid or unknown.",
                    code="invalid_enrollment_token",
                )
            if existing.get("used_at") is not None:
                raise LeaseSecurityError(
                    "Enrollment token has already been used.",
                    code="enrollment_token_used",
                )
            raise LeaseSecurityError(
                "Enrollment token has expired.",
                code="enrollment_token_expired",
            )
        row = fetchone(
            "SELECT token_id, token_hash, project_id, created_by, used_by_client_id, "
            "expires_at, used_at, created_at "
            "FROM workflow_enrollment_tokens WHERE token_hash = ?",
            (token_hash,),
        )
        return dict(row or {})


def mint_client_token() -> tuple[str, str, str]:
    """Generate a client bearer token returning ``(raw_token, sha256_hash, prefix_10)``."""
    raw = f"{CLIENT_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    return raw, hash_token(raw), raw[:10]


def verify_client_token(raw_token: str, expected_hash: str) -> bool:
    """Constant-time verification of ``raw_token`` against its expected SHA-256 hex digest."""
    if (
        not isinstance(raw_token, str)
        or not isinstance(expected_hash, str)
        or not raw_token
        or not expected_hash
        or len(raw_token) > _MAX_TOKEN_CHARS
    ):
        return False
    computed = hash_token(raw_token)
    return hmac.compare_digest(computed, expected_hash.strip().lower())


# ---------------------------------------------------------------------------
# Anti-SSRF URL prefix allowlist & CIDR guard (INV-WF-08)
# ---------------------------------------------------------------------------


def validate_url_prefix_allowlist(prefixes: list[str]) -> list[str]:
    """Validate and normalize allowed HTTP(S) URL prefixes for task leases."""
    if isinstance(prefixes, (str, bytes)) or not isinstance(prefixes, Sequence):
        raise LeaseSecurityError(
            "allowed_url_prefixes must be a list of URL prefix strings.",
            code="unsafe_url_prefix",
            status_code=400,
        )
    if len(prefixes) > _MAX_URL_PREFIXES:
        raise LeaseSecurityError(
            f"At most {_MAX_URL_PREFIXES} URL prefixes are permitted.",
            code="unsafe_url_prefix",
            status_code=400,
        )

    normalized: list[str] = []
    seen: set[str] = set()
    for prefix in prefixes:
        _, _, _, _, canonical = _parse_and_validate_url(
            prefix,
            allow_query_fragment=False,
            error_code="unsafe_url_prefix",
        )
        if canonical not in seen:
            seen.add(canonical)
            normalized.append(canonical)
    return normalized


def is_url_allowed_by_prefixes(target_url: str, allowed_prefixes: list[str]) -> bool:
    """Return True iff ``target_url`` safely matches an allowed origin+path prefix."""
    if isinstance(allowed_prefixes, (str, bytes)) or not isinstance(allowed_prefixes, Sequence):
        return False
    if not allowed_prefixes:
        return False
    try:
        t_scheme, t_host, t_port, t_path, _ = _parse_and_validate_url(
            target_url,
            allow_query_fragment=True,
            error_code="url_blocked_by_lease",
        )
    except LeaseSecurityError:
        return False

    for prefix in allowed_prefixes:
        try:
            p_scheme, p_host, p_port, p_path, _ = _parse_and_validate_url(
                prefix,
                allow_query_fragment=False,
                error_code="unsafe_url_prefix",
            )
        except LeaseSecurityError:
            continue
        if (t_scheme, t_host, t_port) != (p_scheme, p_host, p_port):
            continue
        boundary = p_path.rstrip("/") + "/"
        if t_path == p_path or t_path.startswith(boundary):
            return True
    return False


def check_client_ip_allowed(client_ip: str, cidrs_csv: str) -> bool:
    """Return True iff ``client_ip`` matches a CIDR in ``cidrs_csv`` (fails closed)."""
    if not isinstance(client_ip, str) or not isinstance(cidrs_csv, str):
        return False
    ip_str = client_ip.strip()
    if not ip_str or "%" in ip_str:
        return False
    try:
        raw_addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    entries = [part.strip() for part in cidrs_csv.split(",") if part.strip()]
    if not entries or len(entries) > _MAX_CIDR_ENTRIES:
        return False

    networks = []
    for entry in entries:
        if "%" in entry:
            return False
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            return False

    check_addr = (
        raw_addr.ipv4_mapped
        if isinstance(raw_addr, ipaddress.IPv6Address) and raw_addr.ipv4_mapped is not None
        else raw_addr
    )
    return any(check_addr.version == net.version and check_addr in net for net in networks)


# ---------------------------------------------------------------------------
# HMAC-SHA256 single-use scoped task leases (INV-WF-07, INV-WF-09)
# ---------------------------------------------------------------------------


def issue_task_lease(
    *,
    run_id: str,
    step_run_id: str,
    client_id: str,
    project_id: str,
    capability_id: str,
    risk_level: str,
    allowed_url_prefixes: list[str],
    max_duration_sec: int,
) -> tuple[str, dict[str, Any]]:
    """Issue and persist a signed single-use ``pblease.v1.*`` task lease."""
    signing_key = _get_signing_key()

    clean_run_id = _require_non_empty_str(run_id, "run_id")
    clean_step_run_id = _require_non_empty_str(step_run_id, "step_run_id")
    clean_client_id = _require_non_empty_str(client_id, "client_id")
    clean_project_id = _require_non_empty_str(project_id, "project_id")
    clean_capability_id = _require_non_empty_str(capability_id, "capability_id")

    norm_risk = _require_non_empty_str(risk_level, "risk_level").lower()
    if norm_risk not in VALID_RISK_LEVELS:
        raise ValueError(f"risk_level must be one of {sorted(VALID_RISK_LEVELS)}.")

    norm_prefixes = (
        validate_url_prefix_allowlist(allowed_url_prefixes)
        if allowed_url_prefixes
        else []
    )
    if (
        isinstance(max_duration_sec, bool)
        or not isinstance(max_duration_sec, int)
        or max_duration_sec <= 0
    ):
        raise ValueError("max_duration_sec must be a positive integer.")

    max_ttl = _get_lease_max_ttl_seconds()
    eff_duration = min(max_duration_sec, max_ttl)

    jti = f"jti_{secrets.token_hex(16)}"
    nonce = secrets.token_hex(16)
    now = int(time.time())
    exp_at = now + eff_duration
    prefixes_json = json.dumps(norm_prefixes, separators=(",", ":"))

    payload: dict[str, Any] = {
        "v": LEASE_VERSION,
        "jti": jti,
        "nonce": nonce,
        "run_id": clean_run_id,
        "step_run_id": clean_step_run_id,
        "client_id": clean_client_id,
        "project_id": clean_project_id,
        "capability_id": clean_capability_id,
        "risk_level": norm_risk,
        "allowed_url_prefixes": norm_prefixes,
        "max_duration_sec": eff_duration,
        "iat": now,
        "exp": exp_at,
    }
    b64_payload = _b64url_encode(_canonical_json_bytes(payload))
    b64_sig = _compute_lease_sig(signing_key, b64_payload)
    token = f"{LEASE_PREFIX}{b64_payload}.{b64_sig}"

    with atomic_txn():
        execute_rowcount(
            "INSERT INTO workflow_task_leases ("
            "jti, nonce, run_id, step_run_id, client_id, project_id, "
            "capability_id, risk_level, allowed_url_prefixes_json, "
            "max_duration_sec, status, issued_at, exp_at, "
            "consumed_at, completed_at, revoked_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                jti,
                nonce,
                clean_run_id,
                clean_step_run_id,
                clean_client_id,
                clean_project_id,
                clean_capability_id,
                norm_risk,
                prefixes_json,
                eff_duration,
                "issued",
                now,
                exp_at,
                None,
                None,
                None,
            ),
        )

    row: dict[str, Any] = {
        "jti": jti,
        "nonce": nonce,
        "run_id": clean_run_id,
        "step_run_id": clean_step_run_id,
        "client_id": clean_client_id,
        "project_id": clean_project_id,
        "capability_id": clean_capability_id,
        "risk_level": norm_risk,
        "allowed_url_prefixes_json": prefixes_json,
        "allowed_url_prefixes": norm_prefixes,
        "max_duration_sec": eff_duration,
        "status": "issued",
        "issued_at": now,
        "exp_at": exp_at,
        "consumed_at": None,
        "completed_at": None,
        "revoked_at": None,
    }
    return token, row


def verify_task_lease(
    token: str,
    *,
    expected_client_id: str,
    expected_capability_id: str | None = None,
    expected_project_id: str | None = None,
) -> dict[str, Any]:
    """Verify HMAC signature, scope claims, expiry, and DB revocation status."""
    if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_CHARS:
        raise LeaseSecurityError(
            "Invalid task lease format.",
            code="invalid_lease_format",
        )
    if not token.startswith(LEASE_PREFIX):
        raise LeaseSecurityError(
            "Task lease must use pblease.v1 format.",
            code="invalid_lease_format",
        )
    parts = token.split(".")
    if len(parts) != 4 or parts[0] != "pblease" or parts[1] != "v1":
        raise LeaseSecurityError(
            "Invalid task lease structure.",
            code="invalid_lease_format",
        )
    b64_payload, b64_sig = parts[2], parts[3]
    if not b64_payload or not b64_sig or not _B64URL_RE.fullmatch(b64_payload) or not _B64URL_RE.fullmatch(b64_sig):
        raise LeaseSecurityError(
            "Invalid task lease encoding.",
            code="invalid_lease_format",
        )

    signing_key = _get_signing_key()
    expected_sig = _compute_lease_sig(signing_key, b64_payload)
    if not hmac.compare_digest(expected_sig, b64_sig):
        raise LeaseSecurityError(
            "Task lease signature verification failed.",
            code="invalid_lease_signature",
        )

    try:
        payload = json.loads(_b64url_decode(b64_payload).decode("utf-8"))
    except LeaseSecurityError:
        raise
    except Exception as exc:
        raise LeaseSecurityError(
            "Task lease payload is not valid JSON.",
            code="invalid_lease_format",
        ) from exc

    if not isinstance(payload, dict) or not _REQUIRED_LEASE_CLAIMS.issubset(payload.keys()):
        raise LeaseSecurityError(
            "Task lease payload is missing required claims.",
            code="invalid_lease_format",
        )
    if payload.get("v") != LEASE_VERSION or isinstance(payload.get("v"), bool):
        raise LeaseSecurityError(
            "Unsupported task lease version.",
            code="invalid_lease_format",
        )
    for str_claim in (
        "jti",
        "nonce",
        "run_id",
        "step_run_id",
        "client_id",
        "project_id",
        "capability_id",
        "risk_level",
    ):
        claim_val = payload.get(str_claim)
        if not isinstance(claim_val, str) or not claim_val.strip():
            raise LeaseSecurityError(
                f"Task lease claim '{str_claim}' is invalid.",
                code="invalid_lease_format",
            )
    if str(payload["risk_level"]).lower() not in VALID_RISK_LEVELS:
        raise LeaseSecurityError(
            "Task lease risk_level is invalid.",
            code="invalid_lease_format",
        )

    iat = payload.get("iat")
    exp = payload.get("exp")
    if (
        isinstance(iat, bool)
        or not isinstance(iat, int)
        or isinstance(exp, bool)
        or not isinstance(exp, int)
        or exp <= iat
    ):
        raise LeaseSecurityError(
            "Task lease timestamps are invalid.",
            code="invalid_lease_format",
        )

    now = int(time.time())
    if exp <= now:
        raise LeaseSecurityError(
            "Task lease has expired.",
            code="lease_expired",
        )
    if iat > now + MAX_FUTURE_IAT_SKEW_SECONDS:
        raise LeaseSecurityError(
            "Task lease issued-at timestamp is in the future.",
            code="invalid_lease_format",
        )

    if not hmac.compare_digest(str(payload["client_id"]), str(expected_client_id)):
        raise LeaseSecurityError(
            "Task lease client_id does not match caller.",
            code="lease_client_mismatch",
        )
    if expected_capability_id is not None and not hmac.compare_digest(
        str(payload["capability_id"]), str(expected_capability_id)
    ):
        raise LeaseSecurityError(
            "Task lease capability_id does not match requested capability.",
            code="lease_capability_mismatch",
        )
    if expected_project_id is not None and not hmac.compare_digest(
        str(payload["project_id"]), str(expected_project_id)
    ):
        raise LeaseSecurityError(
            "Task lease project_id does not match requested project.",
            code="lease_project_mismatch",
        )

    raw_prefixes = payload.get("allowed_url_prefixes")
    if raw_prefixes:
        validate_url_prefix_allowlist(raw_prefixes)
    elif not isinstance(raw_prefixes, list):
        raise LeaseSecurityError(
            "Task lease allowed_url_prefixes must be a list.",
            code="invalid_lease_format",
        )

    jti = str(payload["jti"])
    with atomic_txn():
        row = fetchone(
            "SELECT jti, nonce, run_id, step_run_id, client_id, project_id, "
            "capability_id, risk_level, allowed_url_prefixes_json, "
            "max_duration_sec, status, issued_at, exp_at, "
            "consumed_at, completed_at, revoked_at "
            "FROM workflow_task_leases WHERE jti = ?",
            (jti,),
        )

    if not row:
        raise LeaseSecurityError(
            "Task lease is not registered.",
            code="invalid_lease_signature",
        )

    # Cross-check persisted binding fields against signed claims.
    for claim_key in ("nonce", "run_id", "step_run_id", "client_id", "project_id", "capability_id"):
        if not hmac.compare_digest(str(row.get(claim_key) or ""), str(payload[claim_key])):
            raise LeaseSecurityError(
                "Task lease claim does not match persisted record.",
                code="invalid_lease_signature",
            )

    status = str(row.get("status") or "")
    if status == "revoked":
        raise LeaseSecurityError(
            "Task lease has been revoked.",
            code="lease_revoked",
        )
    if status == "expired" or int(row.get("exp_at") or 0) <= now:
        raise LeaseSecurityError(
            "Task lease has expired.",
            code="lease_expired",
        )
    if status == "completed":
        raise LeaseSecurityError(
            "Task lease has already been completed.",
            code="lease_already_consumed",
        )
    if status not in ("issued", "consumed"):
        raise LeaseSecurityError(
            "Task lease is not active.",
            code="lease_revoked",
        )

    verified = dict(payload)
    verified.update(
        {
            "status": status,
            "issued_at": row.get("issued_at"),
            "exp_at": row.get("exp_at"),
            "consumed_at": row.get("consumed_at"),
            "completed_at": row.get("completed_at"),
            "revoked_at": row.get("revoked_at"),
        }
    )
    return verified


def consume_task_lease_atomic(jti: str, *, client_id: str) -> dict[str, Any]:
    """Atomically transition a lease from ``issued`` to ``consumed`` (single-use)."""
    clean_jti = _require_non_empty_str(jti, "jti")
    clean_client_id = _require_non_empty_str(client_id, "client_id")
    now = int(time.time())

    with atomic_txn():
        rc = execute_rowcount(
            "UPDATE workflow_task_leases "
            "SET status = 'consumed', consumed_at = ? "
            "WHERE jti = ? AND client_id = ? AND status = 'issued' AND exp_at > ?",
            (now, clean_jti, clean_client_id, now),
        )
        if rc != 1:
            row = fetchone(
                "SELECT jti, client_id, status, exp_at, consumed_at, revoked_at "
                "FROM workflow_task_leases WHERE jti = ?",
                (clean_jti,),
            )
            if not row:
                raise LeaseSecurityError(
                    "Task lease not found.",
                    code="invalid_lease_format",
                )
            if not hmac.compare_digest(str(row.get("client_id") or ""), clean_client_id):
                raise LeaseSecurityError(
                    "Task lease does not belong to this client.",
                    code="lease_client_mismatch",
                )
            status = str(row.get("status") or "")
            if status == "revoked":
                raise LeaseSecurityError(
                    "Task lease has been revoked.",
                    code="lease_revoked",
                )
            if status in ("consumed", "completed"):
                raise LeaseSecurityError(
                    "Task lease has already been consumed.",
                    code="lease_already_consumed",
                )
            if status == "expired" or int(row.get("exp_at") or 0) <= now:
                raise LeaseSecurityError(
                    "Task lease has expired.",
                    code="lease_expired",
                )
            raise LeaseSecurityError(
                "Task lease cannot be consumed.",
                code="lease_already_consumed",
            )
        updated = fetchone(
            "SELECT jti, nonce, run_id, step_run_id, client_id, project_id, "
            "capability_id, risk_level, allowed_url_prefixes_json, "
            "max_duration_sec, status, issued_at, exp_at, "
            "consumed_at, completed_at, revoked_at "
            "FROM workflow_task_leases WHERE jti = ?",
            (clean_jti,),
        )
        return dict(updated or {})


def revoke_leases_for_client(
    client_id: str,
    *,
    include_consumed: bool = True,
) -> int:
    """Atomically revoke active leases belonging to ``client_id`` (INV-WF-09).

    Revokes both ``issued`` and in-flight ``consumed`` leases by default so
    post-kill callbacks (``/log``, ``/artifact``, ``/complete``) fail closed
    with ``lease_revoked``. Terminal states (``completed``, ``expired``,
    ``revoked``) are preserved untouched.
    """
    if not isinstance(client_id, str) or not client_id.strip():
        return 0
    clean_client_id = client_id.strip()
    now = int(time.time())
    status_clause = "status IN ('issued', 'consumed')" if include_consumed else "status = 'issued'"
    with atomic_txn():
        return execute_rowcount(
            f"UPDATE workflow_task_leases "
            f"SET status = 'revoked', revoked_at = ? "
            f"WHERE client_id = ? AND {status_clause}",
            (now, clean_client_id),
        )


def revoke_leases_for_run(
    run_id: str,
    *,
    include_consumed: bool = True,
) -> int:
    """Atomically revoke active leases belonging to ``run_id`` (INV-WF-09).

    Revokes both ``issued`` and in-flight ``consumed`` leases by default so
    post-kill callbacks fail closed with ``lease_revoked``. Terminal states
    (``completed``, ``expired``, ``revoked``) are preserved untouched.
    """
    if not isinstance(run_id, str) or not run_id.strip():
        return 0
    clean_run_id = run_id.strip()
    now = int(time.time())
    status_clause = "status IN ('issued', 'consumed')" if include_consumed else "status = 'issued'"
    with atomic_txn():
        return execute_rowcount(
            f"UPDATE workflow_task_leases "
            f"SET status = 'revoked', revoked_at = ? "
            f"WHERE run_id = ? AND {status_clause}",
            (now, clean_run_id),
        )


# ---------------------------------------------------------------------------
# Immutable append-only audit log (INV-WF-11)
# ---------------------------------------------------------------------------


def append_audit_log(
    *,
    event_type: str,
    outcome: str,
    project_id: str | None = None,
    actor_username: str | None = None,
    actor_role: str | None = None,
    client_id: str | None = None,
    workflow_id: str | None = None,
    run_id: str | None = None,
    step_run_id: str | None = None,
    lease_jti: str | None = None,
    payload_for_hash: Any = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> str:
    """Append a DLP-masked immutable row to ``workflow_audit_logs``."""
    clean_event = _require_non_empty_str(event_type, "event_type")[:_MAX_EVENT_TYPE_CHARS]
    clean_outcome = _require_non_empty_str(outcome, "outcome").lower()
    if clean_outcome not in VALID_AUDIT_OUTCOMES:
        raise ValueError(f"outcome must be one of {sorted(VALID_AUDIT_OUTCOMES)}.")

    payload_sha256: str | None = None
    if payload_for_hash is not None:
        if isinstance(payload_for_hash, (bytes, bytearray)):
            digest_input = bytes(payload_for_hash)
        elif isinstance(payload_for_hash, str):
            digest_input = payload_for_hash.encode("utf-8")
        else:
            digest_input = json.dumps(
                payload_for_hash,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        payload_sha256 = hashlib.sha256(digest_input).hexdigest()

    masked_details = _mask_audit_value(details) if details is not None else {}
    details_json = json.dumps(
        masked_details,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )

    safe_actor = (
        _scrub_workflow_tokens(mask_text(actor_username)[0])
        if isinstance(actor_username, str)
        else actor_username
    )
    safe_role = (
        _scrub_workflow_tokens(mask_text(actor_role)[0])
        if isinstance(actor_role, str)
        else actor_role
    )
    safe_ip = (
        _scrub_workflow_tokens(mask_text(ip_address)[0])
        if isinstance(ip_address, str)
        else ip_address
    )

    audit_id = f"aud_{secrets.token_hex(16)}"
    created_at = int(time.time())

    with atomic_txn():
        execute_rowcount(
            "INSERT INTO workflow_audit_logs ("
            "audit_id, project_id, event_type, outcome, actor_username, actor_role, "
            "client_id, workflow_id, run_id, step_run_id, lease_jti, "
            "payload_sha256, details_json, ip_address, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                audit_id,
                project_id,
                clean_event,
                clean_outcome,
                safe_actor,
                safe_role,
                client_id,
                workflow_id,
                run_id,
                step_run_id,
                lease_jti,
                payload_sha256,
                details_json,
                safe_ip,
                created_at,
            ),
        )
    return audit_id
