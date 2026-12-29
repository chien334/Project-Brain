# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Internal upstream URL, DNS rebinding, redirect URI, and PKCE S256 validators.

Models the air-gap allowlist inverse of ``server.security_guards.validate_outbound_url``
(INV-06, INV-10), aligned with ``code-ges-gen/services/gateway-broker/src/security/validators.ts``.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import base64
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit


class UpstreamURLValidationError(ValueError):
    """Raised when an upstream URL fails internal/air-gap validation."""

    def __init__(self, code: str, message: Optional[str] = None) -> None:
        self.code = code
        super().__init__(message or code)


PERMITTED_IPV4_NETWORKS: Tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)

PERMITTED_IPV6_NETWORKS: Tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::1/128"),
    ipaddress.IPv6Network("fc00::/7"),
)

_FORBIDDEN_IPV6_NETWORKS: Tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("fd00:ec2::254/128"),  # AWS IPv6 IMDS
)

LOOPBACK_REDIRECT_RE = re.compile(
    r"^http://(127\.0\.0\.1|localhost|\[::1\]):([1-9]\d{0,4})/callback$"
)
CODE_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
CODE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s")
_SINGLE_LABEL_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_NUMERIC_OR_HEX_LABEL_RE = re.compile(r"^(?:\d+|0x[0-9a-f]+)$")
_STRICT_DECIMAL_OCTET_RE = re.compile(r"^(?:0|[1-9]\d{0,2})$")
_SAFE_CORRELATION_HEADER_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_USER_CODE_ALPHABET = frozenset("ABCDEFGHJKLMNPQRSTUVWXYZ23456789")
_INTERNAL_TLDS = frozenset({"local", "internal", "lan"})


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _resolve_local_only(local_only: Optional[bool]) -> bool:
    if local_only is not None:
        return bool(local_only)
    try:
        from .config import is_odc_local_only

        return bool(is_odc_local_only())
    except ImportError:
        return _parse_bool_env("PB_ODC_LOCAL_ONLY", default=False)


def _get_configured_allowed_hosts() -> Tuple[str, ...]:
    try:
        from .config import get_gateway_settings

        return tuple(get_gateway_settings().allowed_upstream_hosts)
    except ImportError:
        raw = os.getenv("PB_ALLOWED_UPSTREAM_HOSTS", "")
        return tuple(h.strip() for h in raw.split(",") if h.strip())


def _is_permitted_ipv4(addr: ipaddress.IPv4Address) -> bool:
    return any(addr in net for net in PERMITTED_IPV4_NETWORKS)


def _is_forbidden_imds_ip(ip: str) -> bool:
    candidate = ip.strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    if "%" in candidate:
        candidate = candidate.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in ipaddress.IPv4Network("169.254.0.0/16") or addr in ipaddress.IPv4Network("0.0.0.0/8")
    if addr.ipv4_mapped is not None:
        return addr.ipv4_mapped in ipaddress.IPv4Network("169.254.0.0/16") or addr.ipv4_mapped in ipaddress.IPv4Network("0.0.0.0/8")
    return any(addr in net for net in _FORBIDDEN_IPV6_NETWORKS) or addr.is_link_local


def is_permitted_internal_ip(ip: str) -> bool:
    """Return True iff ``ip`` belongs strictly to permitted internal networks.

    Permitted IPv4: 127.0.0.0/8, 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16.
    Permitted IPv6: ::1/128, fc00::/7 (excluding AWS IMDS fd00:ec2::254).
    IPv4-mapped IPv6 (::ffff:a.b.c.d) is evaluated against PERMITTED_IPV4_NETWORKS.
    """
    if not isinstance(ip, str):
        return False
    candidate = ip.strip()
    if not candidate or _CONTROL_CHAR_RE.search(candidate) or _WHITESPACE_RE.search(candidate):
        return False
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    if "%" in candidate:
        candidate = candidate.split("%", 1)[0]
    if not candidate:
        return False
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return False

    if isinstance(addr, ipaddress.IPv4Address):
        return _is_permitted_ipv4(addr)

    # IPv6
    if addr.ipv4_mapped is not None:
        return _is_permitted_ipv4(addr.ipv4_mapped)
    if any(addr in net for net in _FORBIDDEN_IPV6_NETWORKS):
        return False
    return any(addr in net for net in PERMITTED_IPV6_NETWORKS)


def resolve_host_ips(host: str) -> List[str]:
    """Resolve all IPv4/IPv6 addresses for ``host`` via ``socket.getaddrinfo(AF_UNSPEC)``.

    Returns an empty list on failure.
    """
    if not isinstance(host, str):
        return []
    cleaned = host.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if not cleaned:
        return []
    try:
        infos = socket.getaddrinfo(
            cleaned, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM
        )
    except OSError:
        return []
    ips: List[str] = []
    seen = set()
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        if ip_str and ip_str not in seen:
            seen.add(ip_str)
            ips.append(ip_str)
    return ips


def _is_host_allowlisted(host: str, allowlist: Sequence[str]) -> bool:
    for raw_rule in allowlist:
        if not isinstance(raw_rule, str):
            continue
        rule = raw_rule.strip().lower()
        if not rule:
            continue
        if rule.startswith("*."):
            suffix = rule[1:]  # ".example.com"
            if len(suffix) > 2 and host.endswith(suffix) and len(host) > len(suffix):
                return True
            continue
        if host == rule:
            return True
    return False


def _extract_raw_netloc_host(netloc: str) -> str:
    if netloc.startswith("["):
        end = netloc.find("]")
        if end == -1:
            return ""
        return netloc[1:end]
    return netloc.split(":", 1)[0]


def _is_strict_dotted_ipv4(host: str) -> bool:
    parts = host.split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not _STRICT_DECIMAL_OCTET_RE.fullmatch(part):
            return False
        if int(part) > 255:
            return False
    return True


def validate_internal_upstream_url(
    url: str,
    *,
    local_only: Optional[bool] = None,
    allowed_hosts: Sequence[str] = (),
    resolve_dns: bool = True,
) -> str:
    """Validate an LLM upstream base URL against internal/air-gap policy.

    Returns the normalized base URL without a trailing slash.
    Raises ``UpstreamURLValidationError`` on any policy violation.
    """
    if not isinstance(url, str):
        raise UpstreamURLValidationError("invalid_url", "Upstream URL must be a string.")
    trimmed = url.strip()
    if (
        not trimmed
        or len(trimmed) > 2048
        or _CONTROL_CHAR_RE.search(trimmed)
        or _WHITESPACE_RE.search(trimmed)
    ):
        raise UpstreamURLValidationError(
            "invalid_url", "Upstream URL is empty or contains invalid characters."
        )

    lower_trimmed = trimmed.lower()
    if not (lower_trimmed.startswith("http://") or lower_trimmed.startswith("https://")):
        raise UpstreamURLValidationError(
            "invalid_scheme", "Upstream URL protocol must be http or https."
        )

    try:
        parsed = urlsplit(trimmed)
    except ValueError as exc:
        raise UpstreamURLValidationError("invalid_url", "Upstream URL is malformed.") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise UpstreamURLValidationError(
            "invalid_scheme", "Upstream URL protocol must be http or https."
        )

    if "\\" in parsed.netloc:
        raise UpstreamURLValidationError(
            "invalid_url", "Upstream URL authority must not contain backslashes."
        )

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise UpstreamURLValidationError(
            "credentials_in_url", "Upstream URL must not contain embedded credentials."
        )

    if parsed.fragment or "#" in trimmed:
        raise UpstreamURLValidationError(
            "invalid_url", "Upstream URL must not contain a URL fragment."
        )

    try:
        port = parsed.port
    except ValueError as exc:
        raise UpstreamURLValidationError("invalid_url", "Upstream URL port is invalid.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise UpstreamURLValidationError(
            "invalid_url", "Upstream URL port must be between 1 and 65535."
        )

    raw_host = _extract_raw_netloc_host(parsed.netloc)
    host = (parsed.hostname or "").lower()
    if not raw_host or not host or raw_host.endswith(".") or host.endswith("."):
        raise UpstreamURLValidationError("invalid_url", "Upstream URL hostname is invalid.")

    normalized = trimmed.rstrip("/")
    effective_local_only = _resolve_local_only(local_only)

    # IPv6 literal
    if parsed.netloc.startswith("[") or ":" in raw_host or ":" in host:
        if "%" in raw_host or "%" in host:
            raise UpstreamURLValidationError(
                "ip_not_permitted", "IPv6 zone identifiers are forbidden in upstream URLs."
            )
        if not is_permitted_internal_ip(host):
            raise UpstreamURLValidationError(
                "ip_not_permitted",
                "Public or disallowed IPv6 address in upstream URL; only ::1 and fc00::/7 (excluding IMDS) are allowed.",
            )
        return normalized

    # Reject obfuscated IPv4 literals (decimal, hex, octal, shortened dotted forms)
    # and enforce strict RFC1918/loopback checks on dotted-quad IPv4 literals.
    raw_labels = raw_host.lower().split(".")
    if raw_labels and all(_NUMERIC_OR_HEX_LABEL_RE.fullmatch(lbl) for lbl in raw_labels):
        if not _is_strict_dotted_ipv4(raw_host.lower()):
            raise UpstreamURLValidationError(
                "ip_not_permitted",
                "Obfuscated IPv4 address (decimal/hex/octal/shortened) is forbidden.",
            )
        if not is_permitted_internal_ip(host):
            raise UpstreamURLValidationError(
                "ip_not_permitted",
                "Public or non-RFC1918 IPv4 address is forbidden; only 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, and 127.0.0.0/8 are allowed.",
            )
        return normalized

    # Ensure raw_host contains no unexpected characters (e.g. percent-encoding)
    if "%" in raw_host:
        raise UpstreamURLValidationError("invalid_url", "Percent-encoded hostnames are forbidden.")

    is_internal_name = False
    is_allowlisted_external = False

    if host == "host.docker.internal":
        is_internal_name = True
    elif "." not in host:
        if not _SINGLE_LABEL_HOST_RE.fullmatch(host):
            raise UpstreamURLValidationError(
                "invalid_url", "Invalid internal service hostname in upstream URL."
            )
        is_internal_name = True
    else:
        labels = host.split(".")
        if len(labels) < 2 or any(not _DNS_LABEL_RE.fullmatch(label) for label in labels):
            raise UpstreamURLValidationError(
                "invalid_url", "Invalid hostname format in upstream URL."
            )
        tld = labels[-1]
        if tld.isdigit():
            raise UpstreamURLValidationError(
                "ip_not_permitted", "Numeric TLD hostname is forbidden."
            )
        if tld in _INTERNAL_TLDS:
            is_internal_name = True
        elif _is_host_allowlisted(host, allowed_hosts):
            if effective_local_only:
                if not resolve_dns:
                    raise UpstreamURLValidationError(
                        "host_not_internal",
                        f'External domain "{host}" is forbidden while PB_ODC_LOCAL_ONLY=true.',
                    )
                is_internal_name = True
            else:
                if scheme != "https":
                    raise UpstreamURLValidationError(
                        "invalid_scheme",
                        f'Allowlisted external upstream host "{host}" must use https://.',
                    )
                is_allowlisted_external = True
        else:
            raise UpstreamURLValidationError(
                "host_not_internal",
                f'External domain "{host}" is forbidden; use an internal host (RFC1918 IP, Docker service, host.docker.internal, *.local, *.internal, *.lan).',
            )

    if resolve_dns or effective_local_only:
        if effective_local_only and not resolve_dns:
            raise UpstreamURLValidationError(
                "host_not_internal",
                f'Hostname "{host}" requires DNS verification to RFC1918/loopback IPs while PB_ODC_LOCAL_ONLY=true.',
            )
        ips = resolve_host_ips(host)
        if is_internal_name or effective_local_only:
            if not ips:
                raise UpstreamURLValidationError(
                    "dns_resolution_failed",
                    f"Could not resolve internal upstream hostname: {host}",
                )
            for ip in ips:
                if not is_permitted_internal_ip(ip):
                    raise UpstreamURLValidationError(
                        "dns_rebind",
                        f'Hostname "{host}" resolved to non-permitted IP "{ip}".',
                    )
        elif is_allowlisted_external:
            for ip in ips:
                if _is_forbidden_imds_ip(ip):
                    raise UpstreamURLValidationError(
                        "dns_rebind",
                        f'Allowlisted host "{host}" resolved to forbidden link-local/IMDS IP "{ip}".',
                    )

    return normalized


def revalidate_upstream_before_connect(
    stored_base_url: str, *, local_only: Optional[bool] = None
) -> str:
    """Re-resolve DNS and verify every address immediately before outbound connect."""
    return validate_internal_upstream_url(
        stored_base_url,
        local_only=local_only,
        allowed_hosts=_get_configured_allowed_hosts(),
        resolve_dns=True,
    )


def validate_redirect_uri(uri: str) -> str:
    """Validate an RFC 8252 loopback OAuth callback URI; raises ValueError if invalid."""
    if not isinstance(uri, str) or len(uri) == 0 or len(uri) > 512:
        raise ValueError("redirect_uri is required")
    if _CONTROL_CHAR_RE.search(uri) or "@" in uri or "?" in uri or "#" in uri:
        raise ValueError(
            "redirect_uri must be an exact loopback callback without userinfo, query, or fragment"
        )
    match = LOOPBACK_REDIRECT_RE.fullmatch(uri)
    if not match:
        raise ValueError(
            "redirect_uri must match http://127.0.0.1:<port>/callback, "
            "http://localhost:<port>/callback, or http://[::1]:<port>/callback"
        )
    port = int(match.group(2))
    if port < 1 or port > 65535:
        raise ValueError("redirect_uri port must be between 1 and 65535")
    try:
        parsed = urlsplit(uri)
    except ValueError as exc:
        raise ValueError("redirect_uri is not a valid URL") from exc
    if (
        parsed.scheme != "http"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != "/callback"
        or parsed.query != ""
        or parsed.fragment != ""
    ):
        raise ValueError("redirect_uri failed strict RFC 8252 loopback checks")
    return uri


def sanitize_client_meta(value: Optional[str], max_len: int) -> Optional[str]:
    """Trim optional client metadata string; return None if empty, too long, or has control chars."""
    if not isinstance(value, str) or max_len <= 0:
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > max_len or _CONTROL_CHAR_RE.search(trimmed):
        return None
    return trimmed


def validate_authorize_params(params: Dict[str, str]) -> Dict[str, str]:
    """Validate CodeVista OAuth 2.0 PKCE S256 ``/oauth/authorize`` parameters.

    Requires ``client_id == "codevista"``, ``response_type == "code"``,
    ``code_challenge_method == "S256"``, 43..128 base64url ``code_challenge``,
    8..256 printable ``state``, strict loopback ``redirect_uri``, and optional
    ``device_id`` (<=128) and ``client_type`` (<=64).
    """
    if not isinstance(params, dict):
        raise ValueError("authorize params must be a mapping")
    if params.get("client_id") != "codevista":
        raise ValueError("client_id must be codevista")
    if params.get("response_type") != "code":
        raise ValueError("response_type must be code")
    if params.get("code_challenge_method") != "S256":
        raise ValueError("code_challenge_method must be S256")

    code_challenge = params.get("code_challenge")
    if not isinstance(code_challenge, str) or not CODE_CHALLENGE_RE.fullmatch(code_challenge):
        raise ValueError("code_challenge must be 43-128 base64url characters")

    state = params.get("state")
    if (
        not isinstance(state, str)
        or len(state) < 8
        or len(state) > 256
        or _CONTROL_CHAR_RE.search(state)
    ):
        raise ValueError("state must be 8-256 printable characters")

    redirect_uri = validate_redirect_uri(params.get("redirect_uri", ""))
    parsed_redirect = urlsplit(redirect_uri)

    raw_device_id = params.get("device_id")
    device_id: Optional[str] = None
    if raw_device_id is not None and raw_device_id != "":
        device_id = sanitize_client_meta(raw_device_id, 128)
        if device_id is None:
            raise ValueError("invalid device_id")

    raw_client_type = params.get("client_type")
    client_type: Optional[str] = None
    if raw_client_type is not None and raw_client_type != "":
        client_type = sanitize_client_meta(raw_client_type, 64)
        if client_type is None:
            raise ValueError("invalid client_type")

    result: Dict[str, str] = {
        "client_id": "codevista",
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "redirect_origin": f"{parsed_redirect.scheme}://{parsed_redirect.netloc}",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    if device_id is not None:
        result["device_id"] = device_id
    if client_type is not None:
        result["client_type"] = client_type
    return result


def verify_pkce_s256(code_verifier: str, code_challenge: str) -> bool:
    """Verify PKCE S256 challenge using constant-time ``hmac.compare_digest``."""
    if not isinstance(code_verifier, str) or not isinstance(code_challenge, str):
        return False
    if not CODE_VERIFIER_RE.fullmatch(code_verifier):
        return False
    if not CODE_CHALLENGE_RE.fullmatch(code_challenge):
        return False
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(computed, code_challenge)


def validate_user_code(raw: str) -> str:
    """Normalize an RFC 8628 device user_code to ``XXXX-XXXX``; raises ValueError if invalid."""
    if not isinstance(raw, str):
        raise ValueError("Invalid user_code")
    cleaned = re.sub(r"[-\s]+", "", raw.strip().upper())
    if len(cleaned) != 8 or any(ch not in _USER_CODE_ALPHABET for ch in cleaned):
        raise ValueError("Invalid user_code")
    return f"{cleaned[:4]}-{cleaned[4:]}"


def canonical_context_hash(params: Dict[str, str]) -> str:
    """Return SHA-256 hex digest of sorted-key compact JSON representation."""
    payload = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def safe_correlation_header(value: Optional[str]) -> Optional[str]:
    """Validate optional correlation header (``^[A-Za-z0-9._-]{1,128}$``), else None."""
    if not isinstance(value, str):
        return None
    if "\n" in value or "\r" in value:
        return None
    stripped = value.strip()
    if not stripped or not _SAFE_CORRELATION_HEADER_RE.fullmatch(stripped):
        return None
    return stripped
