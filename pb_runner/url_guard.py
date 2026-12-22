"""Client-side anti-SSRF & URL prefix allowlist guard for ``pb_runner`` (INV-WF-08).

Standalone zero-server-dependency security validator mirrored from
``src/projectbrain/workflows/lease.py`` so Windows client runners enforce the
exact same fail-closed URL boundaries before launching Chrome and inside
Playwright's ``page.route()`` network & redirect interceptor.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any, Sequence
from urllib.parse import unquote, urlsplit

_MAX_URL_CHARS = 2048
_MAX_URL_PREFIXES = 64
_MAX_DECODE_ROUNDS = 3

_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
_DEFAULT_PORTS: dict[str, int] = {"http": 80, "https": 443}

_DNS_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")
_NUMERIC_HOST_LABEL_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|\d+)$")
_ENCODED_SLASH_RE = re.compile(r"%(?:2f|5c)", re.IGNORECASE)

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
    ipaddress.ip_network("169.254.0.0/16"),       # IPv4 link-local & cloud IMDS
    ipaddress.ip_network("100.100.100.200/32"),   # Alibaba Cloud IMDS
    ipaddress.ip_network("0.0.0.0/8"),            # IPv4 unspecified / "this network"
    ipaddress.ip_network("fe80::/10"),            # IPv6 link-local
    ipaddress.ip_network("fd00:ec2::254/128"),    # AWS IPv6 IMDS
    ipaddress.ip_network("::/128"),               # IPv6 unspecified
    ipaddress.ip_network("fec0::/10"),            # Deprecated IPv6 site-local
)

_LOOPBACK_CDP_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


class UrlBlockedByLeaseError(PermissionError):
    """Raised when a URL or CDP endpoint violates INV-WF-08 lease/SSRF policy."""

    code: str = "url_blocked_by_lease"

    def __init__(
        self,
        message: str,
        *,
        url: str = "",
        code: str = "url_blocked_by_lease",
        reason: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.url = url
        self.reason = reason or message


def _is_blocked_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if ``addr`` (or an embedded IPv4 address) is IMDS/link-local/unspecified."""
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
    """Return True if ``raw_path`` contains traversal segments, encoded slashes, or control chars."""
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
    error_code: str = "url_blocked_by_lease",
) -> tuple[str, str, int, str, str]:
    """Validate and canonicalize an HTTP(S) URL.

    Returns ``(scheme, host_key, effective_port, path, canonical_url)``.
    """
    raw_url_for_err = url if isinstance(url, str) else ""
    if not isinstance(url, str) or not url or len(url) > _MAX_URL_CHARS:
        raise UrlBlockedByLeaseError(
            "URL must be a non-empty string within length limits.",
            url=raw_url_for_err,
            code=error_code,
        )
    if any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in url):
        raise UrlBlockedByLeaseError(
            "URL must not contain control characters or whitespace.",
            url=raw_url_for_err,
            code=error_code,
        )
    if "\\" in url:
        raise UrlBlockedByLeaseError(
            "URL must not contain backslashes.",
            url=raw_url_for_err,
            code=error_code,
        )

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise UrlBlockedByLeaseError(
            f"URL scheme '{scheme or 'empty'}' is not allowed; only http/https permitted.",
            url=raw_url_for_err,
            code=error_code,
        )
    if "*" in scheme:
        raise UrlBlockedByLeaseError(
            "Wildcard characters are not allowed in URL scheme.",
            url=raw_url_for_err,
            code=error_code,
        )

    netloc = parts.netloc
    if not netloc:
        raise UrlBlockedByLeaseError(
            "URL must include a non-empty host.",
            url=raw_url_for_err,
            code=error_code,
        )
    if "@" in netloc:
        raise UrlBlockedByLeaseError(
            "URL must not contain userinfo credentials.",
            url=raw_url_for_err,
            code=error_code,
        )
    if "*" in netloc:
        raise UrlBlockedByLeaseError(
            "Wildcard characters are not allowed in URL host.",
            url=raw_url_for_err,
            code=error_code,
        )
    if "%" in netloc:
        raise UrlBlockedByLeaseError(
            "Percent-encoding and IPv6 zone identifiers are not allowed in URL host.",
            url=raw_url_for_err,
            code=error_code,
        )
    if netloc.endswith(":"):
        raise UrlBlockedByLeaseError(
            "URL contains an empty port.",
            url=raw_url_for_err,
            code=error_code,
        )

    try:
        explicit_port = parts.port
    except ValueError as exc:
        raise UrlBlockedByLeaseError(
            "URL contains an invalid port.",
            url=raw_url_for_err,
            code=error_code,
        ) from exc

    raw_host = parts.hostname
    if not raw_host:
        raise UrlBlockedByLeaseError(
            "URL must include a valid hostname.",
            url=raw_url_for_err,
            code=error_code,
        )

    norm_host = raw_host.rstrip(".").lower()
    if not norm_host:
        raise UrlBlockedByLeaseError(
            "URL hostname is empty after normalization.",
            url=raw_url_for_err,
            code=error_code,
        )
    if (
        norm_host in _FORBIDDEN_METADATA_HOSTS
        or norm_host.endswith(".metadata.google.internal")
    ):
        raise UrlBlockedByLeaseError(
            "Cloud metadata hosts are blocked.",
            url=raw_url_for_err,
            code=error_code,
        )

    parsed_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        parsed_ip = ipaddress.ip_address(norm_host)
    except ValueError:
        parsed_ip = None

    if parsed_ip is not None:
        if _is_blocked_ip(parsed_ip):
            raise UrlBlockedByLeaseError(
                "Link-local, unspecified, multicast, or IMDS IP addresses are blocked.",
                url=raw_url_for_err,
                code=error_code,
            )
        host_key = str(parsed_ip)
        host_display = f"[{host_key}]" if parsed_ip.version == 6 else host_key
    else:
        labels = norm_host.split(".")
        if all(lbl and _NUMERIC_HOST_LABEL_RE.fullmatch(lbl) for lbl in labels):
            raise UrlBlockedByLeaseError(
                "Non-canonical numeric IP hostnames are blocked.",
                url=raw_url_for_err,
                code=error_code,
            )
        if (
            not _DNS_HOST_RE.fullmatch(norm_host)
            or ".." in norm_host
            or any(not lbl for lbl in labels)
        ):
            raise UrlBlockedByLeaseError(
                "URL contains an invalid hostname.",
                url=raw_url_for_err,
                code=error_code,
            )
        host_key = norm_host
        host_display = norm_host

    if not allow_query_fragment:
        if "?" in url or "#" in url:
            raise UrlBlockedByLeaseError(
                "URL prefix must contain only scheme, host, optional port, and path.",
                url=raw_url_for_err,
                code=error_code,
            )
        if "*" in parts.path:
            raise UrlBlockedByLeaseError(
                "Wildcard characters are not allowed in URL prefix path.",
                url=raw_url_for_err,
                code=error_code,
            )

    path = parts.path or "/"
    if not path.startswith("/"):
        raise UrlBlockedByLeaseError(
            "URL path must begin with '/'.",
            url=raw_url_for_err,
            code=error_code,
        )
    if _has_path_traversal(path):
        raise UrlBlockedByLeaseError(
            "URL path must not contain traversal or encoded slash segments.",
            url=raw_url_for_err,
            code=error_code,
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


def validate_url_prefix(prefix: str) -> str:
    """Validate and canonicalize a single allowed URL prefix."""
    _, _, _, _, canonical = _parse_and_validate_url(
        prefix,
        allow_query_fragment=False,
        error_code="unsafe_url_prefix",
    )
    return canonical


def validate_allowed_prefixes(allowed_prefixes: Sequence[str]) -> list[str]:
    """Validate and deduplicate a list of allowed URL prefixes."""
    if isinstance(allowed_prefixes, (str, bytes)) or not isinstance(allowed_prefixes, Sequence):
        raise UrlBlockedByLeaseError(
            "allowed_url_prefixes must be a list of URL prefix strings.",
            code="unsafe_url_prefix",
        )
    if len(allowed_prefixes) > _MAX_URL_PREFIXES:
        raise UrlBlockedByLeaseError(
            f"At most {_MAX_URL_PREFIXES} URL prefixes are permitted.",
            code="unsafe_url_prefix",
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for prefix in allowed_prefixes:
        canonical = validate_url_prefix(prefix)
        if canonical not in seen:
            seen.add(canonical)
            normalized.append(canonical)
    return normalized


def validate_target_url(url: str, allowed_prefixes: Sequence[str]) -> str:
    """Validate ``url`` against INV-WF-08 anti-SSRF rules and ``allowed_prefixes``.

    Fails closed when ``allowed_prefixes`` is empty or invalid.
    Returns the canonicalized target URL on success; raises
    ``UrlBlockedByLeaseError`` (``code="url_blocked_by_lease"``) on violation.
    """
    if (
        isinstance(allowed_prefixes, (str, bytes))
        or not isinstance(allowed_prefixes, Sequence)
        or len(allowed_prefixes) == 0
    ):
        raise UrlBlockedByLeaseError(
            "Task lease has no allowed_url_prefixes; navigation blocked (fail-closed).",
            url=url if isinstance(url, str) else "",
            code="url_blocked_by_lease",
        )
    if len(allowed_prefixes) > _MAX_URL_PREFIXES:
        raise UrlBlockedByLeaseError(
            f"Task lease exceeds maximum {_MAX_URL_PREFIXES} URL prefixes.",
            url=url if isinstance(url, str) else "",
            code="url_blocked_by_lease",
        )

    t_scheme, t_host, t_port, t_path, canonical_target = _parse_and_validate_url(
        url,
        allow_query_fragment=True,
        error_code="url_blocked_by_lease",
    )

    for prefix in allowed_prefixes:
        try:
            p_scheme, p_host, p_port, p_path, _ = _parse_and_validate_url(
                prefix,
                allow_query_fragment=False,
                error_code="unsafe_url_prefix",
            )
        except UrlBlockedByLeaseError:
            # Never match an unsafe/malformed prefix.
            continue

        if (t_scheme, t_host, t_port) != (p_scheme, p_host, p_port):
            continue

        boundary = p_path.rstrip("/") + "/"
        if t_path == p_path or t_path.startswith(boundary):
            return canonical_target

    raise UrlBlockedByLeaseError(
        f"Target URL '{canonical_target}' is outside the lease allowed_url_prefixes.",
        url=canonical_target,
        code="url_blocked_by_lease",
    )


def is_url_allowed(url: str, allowed_prefixes: Sequence[str]) -> bool:
    """Boolean convenience wrapper around ``validate_target_url``."""
    try:
        validate_target_url(url, allowed_prefixes)
        return True
    except UrlBlockedByLeaseError:
        return False


def is_same_origin_as_any_prefix(url: str, allowed_prefixes: Sequence[str]) -> bool:
    """Return True iff ``url`` is a valid HTTP(S) URL sharing exact origin with a valid prefix.

    Used by Playwright's ``page.route()`` to allow same-origin static assets
    (CSS/JS/images/fonts) while still enforcing anti-SSRF and blocking cross-origin
    exfiltration or off-prefix navigations/redirects/XHRs (INV-WF-08).
    """
    if (
        isinstance(allowed_prefixes, (str, bytes))
        or not isinstance(allowed_prefixes, Sequence)
        or not allowed_prefixes
    ):
        return False
    try:
        t_scheme, t_host, t_port, _, _ = _parse_and_validate_url(
            url,
            allow_query_fragment=True,
            error_code="url_blocked_by_lease",
        )
    except UrlBlockedByLeaseError:
        return False

    for prefix in allowed_prefixes:
        try:
            p_scheme, p_host, p_port, _, _ = _parse_and_validate_url(
                prefix,
                allow_query_fragment=False,
                error_code="unsafe_url_prefix",
            )
        except UrlBlockedByLeaseError:
            continue
        if (t_scheme, t_host, t_port) == (p_scheme, p_host, p_port):
            return True
    return False


def validate_cdp_endpoint(cdp_url: str) -> str:
    """Strictly allow ONLY loopback CDP endpoints ``http://127.0.0.1:<port>``,
    ``http://localhost:<port>``, or ``http://[::1]:<port>``.

    Rejects non-loopback hosts, non-HTTP schemes, userinfo, missing/invalid ports,
    queries, fragments, and path traversal.
    """
    raw_for_err = cdp_url if isinstance(cdp_url, str) else ""
    if not isinstance(cdp_url, str) or not cdp_url or len(cdp_url) > 256:
        raise UrlBlockedByLeaseError(
            "CDP endpoint must be a non-empty string.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )
    if any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in cdp_url):
        raise UrlBlockedByLeaseError(
            "CDP endpoint must not contain whitespace or control characters.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )
    if "\\" in cdp_url or "?" in cdp_url or "#" in cdp_url:
        raise UrlBlockedByLeaseError(
            "CDP endpoint must not contain backslashes, query strings, or fragments.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )

    parts = urlsplit(cdp_url)
    scheme = parts.scheme.lower()
    if scheme != "http":
        raise UrlBlockedByLeaseError(
            "CDP endpoint must use 'http' scheme on loopback.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )

    netloc = parts.netloc
    if not netloc or "@" in netloc or "*" in netloc or "%" in netloc or netloc.endswith(":"):
        raise UrlBlockedByLeaseError(
            "CDP endpoint contains invalid netloc.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )

    try:
        port = parts.port
    except ValueError as exc:
        raise UrlBlockedByLeaseError(
            "CDP endpoint contains an invalid port.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        ) from exc

    if port is None or not (1 <= port <= 65535):
        raise UrlBlockedByLeaseError(
            "CDP endpoint must specify an explicit valid port (1..65535).",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )

    raw_host = parts.hostname
    if not raw_host:
        raise UrlBlockedByLeaseError(
            "CDP endpoint must include a loopback host.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )

    norm_host = raw_host.rstrip(".").lower()
    if norm_host not in _LOOPBACK_CDP_HOSTS:
        raise UrlBlockedByLeaseError(
            f"CDP endpoint host '{norm_host}' is blocked; only 127.0.0.1, localhost, or [::1] allowed.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )

    path = parts.path or ""
    if path and path != "/":
        raise UrlBlockedByLeaseError(
            "CDP endpoint must not include a non-root path.",
            url=raw_for_err,
            code="unsafe_cdp_endpoint",
        )

    host_display = f"[{norm_host}]" if norm_host == "::1" else norm_host
    return f"http://{host_display}:{port}"


__all__ = [
    "UrlBlockedByLeaseError",
    "is_same_origin_as_any_prefix",
    "is_url_allowed",
    "validate_allowed_prefixes",
    "validate_cdp_endpoint",
    "validate_target_url",
    "validate_url_prefix",
]
