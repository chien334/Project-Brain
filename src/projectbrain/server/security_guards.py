# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Boundary security guards and sanitizers for Project-Brain v3.1.0.

Provides strict input validation, upload magic-byte & ZIP-bomb inspection,
XXE-safe XML parsing, per-project filesystem path jails, outbound SSRF
protection, HMAC webhook verification with replay protection, secret
encryption/decryption, spreadsheet formula neutralization, prompt-injection
delimiter & external-image stripping, and sliding-window rate limiting.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import ipaddress
import logging
import math
import os
import re
import socket
import stat
import threading
import time
import urllib.parse
import zipfile
from collections import OrderedDict, deque
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple, Union

from fastapi import HTTPException

try:
    import defusedxml.ElementTree as _DefusedET
    from defusedxml import DefusedXmlException as _DefusedXmlException
except ImportError:  # pragma: no cover
    _DefusedET = None  # type: ignore[assignment]
    _DefusedXmlException = Exception  # type: ignore[assignment,misc]

try:
    from cryptography.fernet import Fernet as _Fernet, InvalidToken as _FernetInvalidToken

    _HAS_CRYPTOGRAPHY = True
except ImportError:  # pragma: no cover
    _Fernet = None  # type: ignore[assignment]
    _FernetInvalidToken = Exception  # type: ignore[assignment,misc]
    _HAS_CRYPTOGRAPHY = False

try:
    import pypdf as _pypdf
except ImportError:  # pragma: no cover
    _pypdf = None  # type: ignore[assignment]

try:
    import fitz as _fitz  # PyMuPDF
except ImportError:  # pragma: no cover
    _fitz = None  # type: ignore[assignment]

logger = logging.getLogger("projectbrain.security_guards")

_DOC_KEY_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
_DOC_VERSION_RE = re.compile(r"v[0-9]+(?:\.[0-9]+)*")
_CONTROL_AND_HEADER_CHARS_RE = re.compile(r'["\r\n;/\\\x00-\x1f\x7f]')
_XML_DANGEROUS_DECL_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XML_DANGEROUS_DECL_STR_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

ALLOWED_UPLOAD_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".md",
        ".txt",
        ".csv",
        ".json",
        ".yaml",
        ".yml",
        ".pdf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".xml",
    }
)

_TEXT_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt", ".csv", ".json", ".yaml", ".yml"})
_OFFICE_ZIP_EXTENSIONS: frozenset[str] = frozenset({".docx", ".xlsx", ".pptx"})
MACRO_OFFICE_EXTENSIONS: frozenset[str] = frozenset(
    {".docm", ".xlsm", ".pptm", ".dotm", ".xltm", ".potm"}
)
_OFFICE_MACRO_CHECK_EXTENSIONS: frozenset[str] = _OFFICE_ZIP_EXTENSIONS | frozenset(
    {".dotx", ".xltx", ".potx"}
)
_OFFICE_MACRO_PATH_RE = re.compile(
    r"^(?:word|xl|ppt)/.*(?:vba|macros?).*\.bin$",
    re.IGNORECASE,
)
_OFFICE_MACROSHEET_PATH_RE = re.compile(
    r"^xl/(?:intl)?macrosheets/",
    re.IGNORECASE,
)
_OFFICE_EMBEDDING_MACRO_RE = re.compile(
    r"(?:^|/)embeddings/.*(?:\.(?:docm|xlsm|pptm|dotm|xltm|potm)|(?:vba|macro).*\.bin)$",
    re.IGNORECASE,
)
_OFFICE_CONTENT_TYPE_MACRO_RE = re.compile(
    r"(?:macroenabled|vbaproject)",
    re.IGNORECASE,
)
_OFFICE_REL_MACRO_RE = re.compile(
    r"(?:vbaProject|xlMacrosheet|xlIntlMacrosheet)",
    re.IGNORECASE,
)
_MAX_OFFICE_MACRO_XML_BYTES = 2 * 1024 * 1024

_FORMULA_PREFIXES: Tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r", "\n", "|", "\uff1d")
_FORMULA_LEADING_STRIP_CHARS: str = " \t\r\n\u00a0\u200b\ufeff"
_FORMULA_TRIGGERS: Tuple[str, ...] = ("=", "+", "-", "@", "|", "\uff1d")

_IMDS_HOSTNAMES: frozenset[str] = frozenset(
    {
        "169.254.169.254",
        "metadata.google.internal",
        "metadata.goog",
        "fd00:ec2::254",
    }
)

_EPHEMERAL_SECRET_KEY = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
_SECRET_PREFIX = "pbenc:v1:"

_NONCE_LOCK = threading.Lock()
_WEBHOOK_NONCE_CACHE: OrderedDict[str, float] = OrderedDict()
_MAX_NONCE_CACHE_SIZE = 10_000


def validate_doc_key(doc_key: str) -> str:
    """Validate canonical `doc_key` (`^[a-z0-9][a-z0-9_-]{0,127}$`)."""
    if not isinstance(doc_key, str) or not _DOC_KEY_RE.fullmatch(doc_key):
        raise HTTPException(
            status_code=400,
            detail="Invalid doc_key: must match ^[a-z0-9][a-z0-9_-]{0,127}$",
        )
    return doc_key


def validate_doc_version(version: str) -> str:
    """Validate canonical `version` (`^v[0-9]+(?:\\.[0-9]+)*$`)."""
    if not isinstance(version, str) or not _DOC_VERSION_RE.fullmatch(version):
        raise HTTPException(
            status_code=400,
            detail="Invalid version: must match ^v[0-9]+(?:\\.[0-9]+)*$",
        )
    return version


def sanitize_download_filename(name: str) -> str:
    """Sanitize Content-Disposition filename by stripping quotes, newlines, separators, and control chars."""
    if not isinstance(name, str):
        return "download"
    cleaned = _CONTROL_AND_HEADER_CHARS_RE.sub("", name).strip()
    while ".." in cleaned:
        cleaned = cleaned.replace("..", ".")
    cleaned = cleaned.strip(". ")
    return cleaned or "download"


def safe_parse_xml(xml_bytes_or_str: Union[bytes, str]) -> Any:
    """Parse XML safely via `defusedxml.ElementTree`, rejecting DOCTYPE/ENTITY declarations."""
    if isinstance(xml_bytes_or_str, bytes):
        if _XML_DANGEROUS_DECL_RE.search(xml_bytes_or_str):
            raise HTTPException(
                status_code=400,
                detail="Unsafe XML: DOCTYPE and ENTITY declarations are forbidden",
            )
    elif isinstance(xml_bytes_or_str, str):
        if _XML_DANGEROUS_DECL_STR_RE.search(xml_bytes_or_str):
            raise HTTPException(
                status_code=400,
                detail="Unsafe XML: DOCTYPE and ENTITY declarations are forbidden",
            )
    else:
        raise HTTPException(status_code=400, detail="Invalid XML payload type")

    if _DefusedET is None:  # pragma: no cover
        raise HTTPException(status_code=500, detail="defusedxml is not installed")

    try:
        return _DefusedET.fromstring(
            xml_bytes_or_str,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )
    except HTTPException:
        raise
    except (_DefusedXmlException, Exception) as exc:
        raise HTTPException(status_code=400, detail=f"Unsafe or malformed XML: {exc}") from exc


def _parse_int_env(name: str, default: int, *, low: int, high: int) -> int:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        val = default
    else:
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            val = default
    return max(low, min(high, val))


def get_max_zip_entries() -> int:
    """Return dynamic ZIP / Office archive entry limit (``PB_MAX_ZIP_ENTRIES``)."""
    return _parse_int_env("PB_MAX_ZIP_ENTRIES", 5000, low=100, high=50000)


def get_max_pdf_pages() -> int:
    """Return dynamic PDF page limit (``PB_MAX_PDF_PAGES``)."""
    return _parse_int_env("PB_MAX_PDF_PAGES", 1000, low=10, high=20000)


def validate_zip_archive(
    zip_bytes: bytes,
    max_uncompressed_bytes: int = 100 * 1024 * 1024,
    max_ratio: float = 20.0,
    max_entries: Optional[int] = None,
) -> List[str]:
    """Inspect a ZIP archive for Zip Slip, symlinks, entry caps, and ZIP bombs."""
    if not isinstance(zip_bytes, (bytes, bytearray)) or len(zip_bytes) == 0:
        raise HTTPException(status_code=400, detail="Empty or invalid ZIP payload")

    eff_max_entries = get_max_zip_entries() if max_entries is None else int(max_entries)
    compressed_len = max(len(zip_bytes), 1)
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail=f"Invalid ZIP archive: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > eff_max_entries:
            raise HTTPException(
                status_code=400,
                detail=f"ZIP archive exceeds maximum entry limit ({eff_max_entries})",
            )

        declared_total = 0
        entry_names: List[str] = []
        for info in infos:
            name = info.filename
            if not name or "\x00" in name:
                raise HTTPException(status_code=400, detail="Invalid ZIP entry name")
            if name.startswith(("/", "\\")) or (len(name) >= 2 and name[1] == ":"):
                raise HTTPException(
                    status_code=400,
                    detail=f"Zip Slip blocked: absolute path '{name}'",
                )
            posix_parts = PurePosixPath(name.replace("\\", "/")).parts
            if ".." in posix_parts:
                raise HTTPException(
                    status_code=400,
                    detail=f"Zip Slip blocked: path traversal in '{name}'",
                )

            mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                raise HTTPException(
                    status_code=400,
                    detail=f"Symlink entry forbidden in ZIP archive: '{name}'",
                )

            if info.file_size < 0:
                raise HTTPException(status_code=400, detail="Invalid ZIP entry size")

            declared_total += info.file_size
            if declared_total > max_uncompressed_bytes:
                raise HTTPException(
                    status_code=400,
                    detail="ZIP archive exceeds maximum uncompressed size",
                )
            if (declared_total / compressed_len) > max_ratio:
                raise HTTPException(
                    status_code=400,
                    detail="ZIP archive exceeds maximum compression ratio",
                )
            entry_names.append(name)

        # Stream-verify actual decompressed size to block spoofed ZIP headers
        actual_total = 0
        chunk_size = 65536
        for info in infos:
            if info.is_dir():
                continue
            try:
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(chunk_size)
                        if not chunk:
                            break
                        actual_total += len(chunk)
                        if actual_total > max_uncompressed_bytes:
                            raise HTTPException(
                                status_code=400,
                                detail="ZIP archive exceeds maximum uncompressed size",
                            )
                        if (actual_total / compressed_len) > max_ratio:
                            raise HTTPException(
                                status_code=400,
                                detail="ZIP archive exceeds maximum compression ratio",
                            )
            except HTTPException:
                raise
            except (zipfile.BadZipFile, RuntimeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400, detail=f"Corrupt ZIP entry '{info.filename}': {exc}"
                ) from exc

        return entry_names


def _raise_invalid_pdf() -> None:
    raise HTTPException(
        status_code=400,
        detail={
            "error": "invalid_pdf_structure",
            "message": "Uploaded PDF is malformed, encrypted, or unreadable.",
        },
    )


def _check_pdf_page_count(data: bytes, max_pdf_pages: int) -> None:
    page_count: Optional[int] = None
    if _pypdf is not None:
        try:
            reader = _pypdf.PdfReader(io.BytesIO(data))
            if getattr(reader, "is_encrypted", False):
                _raise_invalid_pdf()
            page_count = len(reader.pages)
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Rejected malformed or unreadable PDF upload: %s", exc)
            _raise_invalid_pdf()
    elif _fitz is not None:  # pragma: no cover
        try:
            with _fitz.open(stream=data, filetype="pdf") as doc:
                if getattr(doc, "is_encrypted", False):
                    _raise_invalid_pdf()
                page_count = len(doc)
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Rejected malformed or unreadable PDF upload: %s", exc)
            _raise_invalid_pdf()

    if max_pdf_pages > 0 and page_count is not None and page_count > max_pdf_pages:
        raise HTTPException(
            status_code=400,
            detail=f"PDF page count {page_count} exceeds maximum allowed ({max_pdf_pages})",
        )


def _raise_macros_forbidden() -> None:
    raise HTTPException(
        status_code=400,
        detail={
            "error": "macros_forbidden",
            "message": "Macro-enabled Office files are forbidden.",
        },
    )


def _read_zip_entry_bounded(zf: zipfile.ZipFile, info: zipfile.ZipInfo, max_bytes: int) -> bytes:
    """Read a ZIP member up to `max_bytes`, failing closed with HTTP 400 on oversized entries."""
    if info.file_size < 0 or info.file_size > max_bytes:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_office_xml",
                "message": "Office XML metadata entry exceeds maximum inspection size.",
            },
        )
    chunks: List[bytes] = []
    total = 0
    with zf.open(info, "r") as member:
        while True:
            chunk = member.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "invalid_office_xml",
                        "message": "Office XML metadata entry exceeds maximum inspection size.",
                    },
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _decode_ooxml_xml_bytes(raw_xml: bytes) -> str:
    if raw_xml.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_xml.decode("utf-16", errors="ignore")
    return raw_xml.decode("utf-8", errors="ignore")


def _xml_contains_macro_marker(raw_xml: bytes, pattern: re.Pattern[str]) -> bool:
    """Parse OOXML metadata safely (resolving entities, rejecting DTD/XXE) and scan attributes/text."""
    text = _decode_ooxml_xml_bytes(raw_xml)
    try:
        root = safe_parse_xml(text)
    except HTTPException:
        if pattern.search(text):
            return True
        raise
    for elem in root.iter():
        for attr_val in elem.attrib.values():
            if pattern.search(str(attr_val)):
                return True
        if elem.text and pattern.search(str(elem.text)):
            return True
    return False


def validate_no_office_macros(filename: str, data: bytes) -> None:
    """Reject macro-enabled Office extensions and VBA/macro payloads inside OOXML ZIP archives."""
    ext = Path(str(filename or "").strip()).suffix.lower()
    if ext in MACRO_OFFICE_EXTENSIONS:
        _raise_macros_forbidden()
    if (
        ext in _OFFICE_MACRO_CHECK_EXTENSIONS
        and isinstance(data, (bytes, bytearray))
        and bytes(data).startswith(b"PK\x03\x04")
    ):
        try:
            with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
                for info in zf.infolist():
                    low = info.filename.replace("\\", "/").lower()
                    base = PurePosixPath(low).name
                    if (
                        base in ("vbaproject.bin", "vbaprojectsignature.bin", "vbadata.xml")
                        or _OFFICE_MACRO_PATH_RE.match(low)
                        or _OFFICE_MACROSHEET_PATH_RE.match(low)
                        or _OFFICE_EMBEDDING_MACRO_RE.search(low)
                    ):
                        _raise_macros_forbidden()
                    if info.is_dir():
                        continue
                    is_content_types = (
                        low == "[content_types].xml"
                        or low.endswith("/[content_types].xml")
                    )
                    is_rels = low.endswith(".rels")
                    if is_content_types:
                        raw_xml = _read_zip_entry_bounded(zf, info, _MAX_OFFICE_MACRO_XML_BYTES)
                        if _xml_contains_macro_marker(raw_xml, _OFFICE_CONTENT_TYPE_MACRO_RE):
                            _raise_macros_forbidden()
                    elif is_rels:
                        raw_xml = _read_zip_entry_bounded(zf, info, _MAX_OFFICE_MACRO_XML_BYTES)
                        if _xml_contains_macro_marker(raw_xml, _OFFICE_REL_MACRO_RE):
                            _raise_macros_forbidden()
        except HTTPException:
            raise
        except zipfile.BadZipFile:
            # Invalid archive structure is rejected separately by validate_zip_archive / magic checks.
            return


def validate_upload_bytes(
    filename: str,
    data: bytes,
    max_pdf_pages: Optional[int] = None,
) -> str:
    """Validate uploaded filename extension allowlist, magic bytes, ZIP bombs, PDF page caps, and XML XXE."""
    if not isinstance(filename, str) or not filename.strip():
        raise HTTPException(status_code=400, detail="Missing upload filename")
    if not isinstance(data, (bytes, bytearray)):
        raise HTTPException(status_code=400, detail="Invalid upload payload")

    eff_max_pdf_pages = get_max_pdf_pages() if max_pdf_pages is None else int(max_pdf_pages)
    ext = Path(filename.strip()).suffix.lower()
    raw = bytes(data)
    if ext in MACRO_OFFICE_EXTENSIONS:
        validate_no_office_macros(filename, raw)
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"File extension '{ext or '(none)'}' is not allowed",
        )
    if ext in _TEXT_EXTENSIONS:
        if b"\x00" in raw:
            raise HTTPException(
                status_code=400,
                detail=f"Binary NUL bytes are not allowed in '{ext}' upload",
            )
    elif ext == ".pdf":
        if not raw.startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail="Invalid PDF magic bytes")
        _check_pdf_page_count(raw, eff_max_pdf_pages)
    elif ext in _OFFICE_ZIP_EXTENSIONS:
        if not raw.startswith(b"PK\x03\x04"):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid Office/ZIP magic bytes for '{ext}'",
            )
        # Office OOXML templates (notably python-docx theme/style XMLs) routinely compress ~23:1.
        validate_zip_archive(
            raw,
            max_uncompressed_bytes=100 * 1024 * 1024,
            max_ratio=35.0,
            max_entries=get_max_zip_entries(),
        )
        validate_no_office_macros(filename, raw)
    elif ext == ".png":
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise HTTPException(status_code=400, detail="Invalid PNG magic bytes")
    elif ext in (".jpg", ".jpeg"):
        if not raw.startswith(b"\xff\xd8\xff"):
            raise HTTPException(status_code=400, detail="Invalid JPEG magic bytes")
    elif ext == ".webp":
        if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
            raise HTTPException(status_code=400, detail="Invalid WEBP magic bytes")
    elif ext == ".xml":
        safe_parse_xml(raw)

    return ext


def sanitize_project_slug(project_id: str) -> str:
    """Convert `project_id` into a single safe filesystem slug without `/`, `..`, `\\`, or NUL."""
    if not isinstance(project_id, str) or "\x00" in project_id:
        raise HTTPException(status_code=400, detail="Invalid project_id")
    raw = project_id.strip()
    if not raw or raw in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid project_id")
    slug = re.sub(r"[^A-Za-z0-9._-]", "_", raw)
    while ".." in slug:
        slug = slug.replace("..", "_")
    slug = slug.strip("._ ")
    if not slug or slug in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid project_id")
    return slug[:128]


def resolve_project_jailed_path(
    base_root: Path,
    project_id: str,
    relative_name: str,
    allow_subdirs: bool = False,
) -> Path:
    """Resolve a path strictly inside `base_root/<sanitized_project_id>/` and reject symlinks."""
    if not isinstance(relative_name, str) or not relative_name.strip() or "\x00" in relative_name:
        raise HTTPException(status_code=400, detail="Invalid target filename")

    rel_str = relative_name.strip()
    if rel_str.startswith(("/", "\\")) or (len(rel_str) >= 2 and rel_str[1] == ":"):
        raise HTTPException(status_code=400, detail="Absolute paths are not permitted")

    if not allow_subdirs and ("/" in rel_str or "\\" in rel_str):
        raise HTTPException(status_code=400, detail="Subdirectory paths are not permitted")

    normalized_posix = rel_str.replace("\\", "/")
    parts = [p for p in PurePosixPath(normalized_posix).parts if p not in ("", ".")]
    if not parts or ".." in parts:
        raise HTTPException(status_code=400, detail="Path traversal is not permitted")

    base_resolved = Path(base_root).resolve()
    slug = sanitize_project_slug(project_id)
    project_root_raw = base_resolved / slug
    if project_root_raw.is_symlink():
        raise HTTPException(status_code=400, detail="Symlinks are not permitted in project jail")

    project_root = project_root_raw.resolve()
    if not project_root.is_relative_to(base_resolved):
        raise HTTPException(status_code=400, detail="Project directory escapes base root")

    current = project_root_raw
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise HTTPException(status_code=400, detail="Symlinks are not permitted in jailed path")

    resolved = current.resolve()
    if resolved.is_symlink():
        raise HTTPException(status_code=400, detail="Target file must not be a symlink")
    if not resolved.is_relative_to(project_root):
        raise HTTPException(status_code=400, detail="Resolved path escapes project jail")

    return resolved


def _parse_allow_private_setting(env_name: str) -> Tuple[bool, frozenset[str]]:
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return False, frozenset()
    lower = raw.lower()
    if lower in ("1", "true", "yes", "on"):
        return True, frozenset()
    if lower in ("0", "false", "no", "off"):
        return False, frozenset()
    hosts = frozenset(item.strip().lower() for item in raw.split(",") if item.strip())
    return False, hosts


def _unwrap_ip(ip_obj: Union[ipaddress.IPv4Address, ipaddress.IPv6Address]) -> Union[ipaddress.IPv4Address, ipaddress.IPv6Address]:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def _is_forbidden_ip(
    ip_obj: Union[ipaddress.IPv4Address, ipaddress.IPv6Address],
    allow_private: bool,
) -> bool:
    ip = _unwrap_ip(ip_obj)
    if str(ip).lower() in ("169.254.169.254", "fd00:ec2::254"):
        return True
    if allow_private:
        return False
    return bool(
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def validate_outbound_url(
    url: str,
    allow_private_env: str = "PB_ALLOW_PRIVATE_TRACKER_URLS",
) -> str:
    """Validate outbound tracker/webhook URL against SSRF, private IPs, and cloud IMDS."""
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(status_code=400, detail="Empty outbound URL")
    candidate = url.strip()
    if any(ch.isspace() for ch in candidate):
        raise HTTPException(status_code=400, detail="Whitespace is not allowed in outbound URL")

    parsed = urllib.parse.urlsplit(candidate)
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="Embedded URL credentials are not allowed")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise HTTPException(status_code=400, detail="Outbound URL missing hostname")

    allow_all_private, allowed_hosts = _parse_allow_private_setting(allow_private_env)
    host_allowed_private = allow_all_private or (hostname in allowed_hosts)

    scheme = (parsed.scheme or "").lower()
    allowed_schemes = ("https", "http") if host_allowed_private else ("https",)
    if scheme not in allowed_schemes:
        raise HTTPException(
            status_code=400,
            detail=f"Outbound URL scheme '{scheme}' not allowed (requires https)",
        )

    if hostname in _IMDS_HOSTNAMES and hostname not in allowed_hosts:
        raise HTTPException(status_code=400, detail="Cloud metadata endpoints are forbidden")

    # Fast check if hostname is a literal IP address
    try:
        literal_ip = ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip, host_allowed_private):
            raise HTTPException(
                status_code=400,
                detail=f"Outbound IP '{hostname}' is blocked by SSRF guard",
            )
        return candidate

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Unable to resolve outbound hostname '{hostname}': {exc}",
        ) from exc

    if not addr_infos:
        raise HTTPException(
            status_code=400,
            detail=f"No DNS records resolved for outbound hostname '{hostname}'",
        )

    for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid resolved IP address") from exc
        if _is_forbidden_ip(resolved_ip, host_allowed_private):
            raise HTTPException(
                status_code=400,
                detail=f"Outbound host '{hostname}' resolved to blocked address '{ip_str}'",
            )

    return candidate


_validate_outbound_url = validate_outbound_url


def compute_hmac_webhook_signature(
    raw_body: bytes,
    timestamp: Union[str, int],
    nonce: str,
    secret: str,
) -> str:
    """Compute canonical `sha256=<hex>` signature over `{timestamp}.{nonce}.{raw_body}`."""
    msg = f"{timestamp}.{nonce}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def clear_webhook_nonce_cache() -> None:
    """Clear the bounded webhook nonce replay cache (for test isolation)."""
    with _NONCE_LOCK:
        _WEBHOOK_NONCE_CACHE.clear()


def verify_hmac_webhook(
    raw_body: bytes,
    signature_header: Optional[str],
    timestamp_header: Optional[str],
    nonce_header: Optional[str],
    secret: str,
    max_skew_seconds: int = 300,
) -> bool:
    """Verify HMAC-SHA256 webhook signature, timestamp skew window, and nonce replay cache."""
    if not secret or not signature_header or not timestamp_header or not nonce_header:
        return False

    nonce = str(nonce_header).strip()
    ts_str = str(timestamp_header).strip()
    if not nonce or not ts_str:
        return False

    try:
        ts_val = int(float(ts_str)) if "." in ts_str else int(ts_str)
    except ValueError:
        return False

    now = time.time()
    if abs(now - ts_val) > max_skew_seconds:
        return False

    sig_clean = str(signature_header).strip()
    if sig_clean.lower().startswith("sha256="):
        sig_clean = sig_clean[7:].strip()
    if not sig_clean:
        return False

    secret_bytes = secret.encode("utf-8")
    msg = f"{ts_str}.{nonce}.".encode("utf-8") + raw_body
    expected_hex = hmac.new(secret_bytes, msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig_clean.lower(), expected_hex.lower()):
        return False

    # Record nonce only after HMAC + timestamp checks pass to prevent unauthenticated cache poisoning.
    ttl = max(int(max_skew_seconds), 1)
    with _NONCE_LOCK:
        expired_keys = [k for k, seen_at in _WEBHOOK_NONCE_CACHE.items() if (now - seen_at) > ttl]
        for k in expired_keys:
            _WEBHOOK_NONCE_CACHE.pop(k, None)

        if nonce in _WEBHOOK_NONCE_CACHE:
            return False

        _WEBHOOK_NONCE_CACHE[nonce] = now
        while len(_WEBHOOK_NONCE_CACHE) > _MAX_NONCE_CACHE_SIZE:
            _WEBHOOK_NONCE_CACHE.popitem(last=False)

    return True


def _get_master_secret_bytes() -> bytes:
    raw_key = os.getenv("PB_SECRET_KEY") or os.getenv("PB_AUTH_TOKEN") or ""
    if not raw_key:
        logger.warning("PB_SECRET_KEY is not set; using ephemeral process secret key")
        raw_key = _EPHEMERAL_SECRET_KEY
    return hashlib.sha256(raw_key.encode("utf-8")).digest()


def _hmac_stream_encrypt(plaintext: bytes, master_key: bytes) -> str:
    enc_key = hmac.new(master_key, b"pbenc:v1:enc", hashlib.sha256).digest()
    mac_key = hmac.new(master_key, b"pbenc:v1:mac", hashlib.sha256).digest()
    nonce = os.urandom(16)
    ct = bytearray(len(plaintext))
    offset = 0
    counter = 0
    while offset < len(plaintext):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk = plaintext[offset : offset + 32]
        for i, b in enumerate(chunk):
            ct[offset + i] = b ^ block[i]
        offset += len(chunk)
        counter += 1
    ct_bytes = bytes(ct)
    tag = hmac.new(mac_key, b"pbenc:v1:" + nonce + ct_bytes, hashlib.sha256).digest()
    payload = base64.urlsafe_b64encode(nonce + ct_bytes + tag).decode("ascii")
    return f"{_SECRET_PREFIX}hmac:{payload}"


def _hmac_stream_decrypt(token_b64: str, master_key: bytes) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(token_b64.encode("ascii"))
    except Exception as exc:
        raise ValueError("Invalid encrypted secret encoding") from exc
    if len(raw) < 48:
        raise ValueError("Truncated encrypted secret payload")
    nonce = raw[:16]
    tag = raw[-32:]
    ct = raw[16:-32]
    enc_key = hmac.new(master_key, b"pbenc:v1:enc", hashlib.sha256).digest()
    mac_key = hmac.new(master_key, b"pbenc:v1:mac", hashlib.sha256).digest()
    expected_tag = hmac.new(mac_key, b"pbenc:v1:" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Encrypted secret MAC verification failed")
    pt = bytearray(len(ct))
    offset = 0
    counter = 0
    while offset < len(ct):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk = ct[offset : offset + 32]
        for i, b in enumerate(chunk):
            pt[offset + i] = b ^ block[i]
        offset += len(chunk)
        counter += 1
    return bytes(pt)


def encrypt_secret(value: str) -> str:
    """Encrypt secret string with `PB_SECRET_KEY` (Fernet or HMAC-SHA256 authenticated stream)."""
    if not isinstance(value, str):
        raise TypeError("Secret value must be a string")
    master_key = _get_master_secret_bytes()
    plaintext = value.encode("utf-8")
    if _HAS_CRYPTOGRAPHY and _Fernet is not None:
        fernet_key = base64.urlsafe_b64encode(master_key)
        token = _Fernet(fernet_key).encrypt(plaintext).decode("ascii")
        return f"{_SECRET_PREFIX}fernet:{token}"
    return _hmac_stream_encrypt(plaintext, master_key)


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a `pbenc:v1:` secret produced by `encrypt_secret`."""
    if not isinstance(ciphertext, str) or not ciphertext.startswith(_SECRET_PREFIX):
        raise ValueError("Invalid encrypted secret prefix")
    body = ciphertext[len(_SECRET_PREFIX) :]
    master_key = _get_master_secret_bytes()

    if body.startswith("fernet:"):
        if not (_HAS_CRYPTOGRAPHY and _Fernet is not None):
            raise RuntimeError("cryptography package is required to decrypt Fernet secrets")
        token = body[len("fernet:") :]
        fernet_key = base64.urlsafe_b64encode(master_key)
        try:
            return _Fernet(fernet_key).decrypt(token.encode("ascii")).decode("utf-8")
        except _FernetInvalidToken as exc:
            raise ValueError("Secret decryption failed") from exc

    if body.startswith("hmac:"):
        token = body[len("hmac:") :]
        return _hmac_stream_decrypt(token, master_key).decode("utf-8")

    # Compatibility for bare `pbenc:v1:<fernet-token>`
    if _HAS_CRYPTOGRAPHY and _Fernet is not None:
        fernet_key = base64.urlsafe_b64encode(master_key)
        try:
            return _Fernet(fernet_key).decrypt(body.encode("ascii")).decode("utf-8")
        except _FernetInvalidToken as exc:
            raise ValueError("Secret decryption failed") from exc

    raise ValueError("Unsupported encrypted secret format")


def sanitize_spreadsheet_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection by prefixing risky leading values with `'`."""
    if not isinstance(value, str) or not value:
        return value
    if value[0] == "'":
        return value
    if value[0] in _FORMULA_PREFIXES:
        return "'" + value
    stripped = value.lstrip(_FORMULA_LEADING_STRIP_CHARS)
    if stripped and stripped[0] in _FORMULA_TRIGGERS:
        return "'" + value
    return value


_PB_DELIMITER_RE = re.compile(
    r"</?(?:pb_(?:learned_rules|doc_nonce|glossary|pitfalls|context|system)[a-z0-9_-]*|hindsight_memory(?:\s[^<>]*)?)>",
    re.IGNORECASE,
)
_LLM_CHATML_RE = re.compile(
    r"<\|(?:im_start|im_end|system|user|assistant|endoftext)\|>",
    re.IGNORECASE,
)
_SYSTEM_TAG_RE = re.compile(
    r"</?(?:system|instructions|prompt_override)>",
    re.IGNORECASE,
)


# Strictly linear O(N) token scanner for echo-loop markers (no nested quantifiers or DOTALL `.*?`).
# Negated character classes exclude opener/closer chars so repeated unclosed tags cannot backtrack
# past the next marker start.
_ECHO_TOKEN_RE = re.compile(
    r"<(?P<tag_close>/)?(?:"
    r"(?P<pb_name>pb_(?:learned_rules|doc_nonce|pitfalls)(?:[_-][^\s<>/]*)?)(?:\s[^<>]*)?/?>"
    r"|(?P<hs_name>hindsight_memory)(?:\s[^<>]*)?/?>"
    r")"
    r"|\[(?P<br_kw>BEGIN|END)\s+LEARNED_RULES[^\[\]]*\]",
    re.IGNORECASE,
)
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def strip_memory_echo_blocks(text: str) -> str:
    """Strip recalled/injected memory echo blocks and stray delimiter tags in linear O(N) time."""
    if not isinstance(text, str):
        return "" if text is None else str(text)
    enabled = os.getenv("PB_M8_ECHO_STRIP_ENABLED", "true").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    if not enabled:
        return text

    tok_starts: List[int] = []
    tok_ends: List[int] = []
    tok_matched: bytearray = bytearray()
    kind_stacks: Dict[str, List[int]] = {}
    exact_stacks: Dict[Tuple[str, str], List[int]] = {}
    removals: List[Tuple[int, int]] = []

    for m in _ECHO_TOKEN_RE.finditer(text):
        start, end = m.span()
        raw_tok = m.group(0)
        pb_name = m.group("pb_name")
        if pb_name is not None:
            pb_lower = pb_name.lower()
            if pb_lower.startswith("pb_learned_rules"):
                kind = "pb_learned_rules"
            elif pb_lower.startswith("pb_doc_nonce"):
                kind = "pb_doc_nonce"
            else:
                kind = "pb_pitfalls"
            is_open = m.group("tag_close") is None
            if is_open and raw_tok.endswith("/>"):
                removals.append((start, end))
                continue
            exact_key = pb_lower
        elif m.group("hs_name") is not None:
            kind = "hindsight_memory"
            is_open = m.group("tag_close") is None
            if is_open and raw_tok.endswith("/>"):
                removals.append((start, end))
                continue
            exact_key = "hindsight_memory"
        else:
            kind = "learned_rules_bracket"
            is_open = (m.group("br_kw") or "").upper() == "BEGIN"
            exact_key = "learned_rules_bracket"

        if is_open:
            tok_idx = len(tok_starts)
            tok_starts.append(start)
            tok_ends.append(end)
            tok_matched.append(0)
            kind_stacks.setdefault(kind, []).append(tok_idx)
            exact_stacks.setdefault((kind, exact_key), []).append(tok_idx)
        else:
            open_idx: Optional[int] = None
            e_stack = exact_stacks.get((kind, exact_key))
            while e_stack:
                cand = e_stack.pop()
                if not tok_matched[cand]:
                    open_idx = cand
                    break
            if open_idx is None:
                k_stack = kind_stacks.get(kind)
                while k_stack:
                    cand = k_stack.pop()
                    if not tok_matched[cand]:
                        open_idx = cand
                        break
            if open_idx is not None:
                tok_matched[open_idx] = 1
                removals.append((tok_starts[open_idx], end))
            else:
                removals.append((start, end))

    for tok_idx in range(len(tok_starts)):
        if not tok_matched[tok_idx]:
            removals.append((tok_starts[tok_idx], tok_ends[tok_idx]))

    if not removals:
        return _MULTI_NEWLINE_RE.sub("\n\n", text).strip()

    removals.sort()
    parts: List[str] = []
    cursor = 0
    for r_start, r_end in removals:
        if r_start > cursor:
            parts.append(text[cursor:r_start])
        if r_end > cursor:
            cursor = r_end
    if cursor < len(text):
        parts.append(text[cursor:])

    cleaned = _MULTI_NEWLINE_RE.sub("\n\n", "".join(parts))
    return cleaned.strip()


def strip_prompt_injection_delimiters(text: str, nonce: str = "") -> str:
    """Strip nonce-bound prompt block tags and common LLM instruction delimiters."""
    if not isinstance(text, str):
        return "" if text is None else str(text)
    cleaned = _PB_DELIMITER_RE.sub("", text)
    cleaned = _LLM_CHATML_RE.sub("", cleaned)
    cleaned = _SYSTEM_TAG_RE.sub("", cleaned)
    if nonce:
        nonce_escaped = re.escape(str(nonce))
        cleaned = re.sub(
            rf"</?[^>]*{nonce_escaped}[^>]*>",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = cleaned.replace(str(nonce), "")
    return cleaned


_EXT_MD_IMAGE_RE = re.compile(
    r"!\[[^\]]*\]\(\s*<?\s*(?:https?:|//|data:)[^)>\s]+(?:\s+[\"'][^\"']*[\"'])?\s*>?\s*\)",
    re.IGNORECASE,
)
_EXT_HTML_IMG_RE = re.compile(
    r"<img\b[^>]*\bsrc\s*=\s*(?:[\"']\s*(?:https?:|//|data:)[^\"']*[\"']|(?:https?:|//|data:)[^\s>]+)[^>]*>",
    re.IGNORECASE,
)


def strip_external_markdown_images(text: str) -> str:
    """Remove external Markdown/HTML image beacons (`http://`, `https://`, `//`, `data:`)."""
    if not isinstance(text, str):
        return "" if text is None else str(text)
    cleaned = _EXT_MD_IMAGE_RE.sub("", text)
    cleaned = _EXT_HTML_IMG_RE.sub("", cleaned)
    return cleaned


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by `(actor, bucket)`."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: Dict[Tuple[str, str], Deque[float]] = {}

    def allow(
        self,
        actor: str,
        bucket: str,
        limit: int,
        window_seconds: float,
    ) -> Tuple[bool, int]:
        if limit <= 0 or window_seconds <= 0:
            return False, max(1, int(math.ceil(max(window_seconds, 1))))

        now = self._clock()
        cutoff = now - window_seconds
        key = (str(actor or "anonymous"), str(bucket or "default"))

        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq

            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= limit:
                retry_after = max(1, int(math.ceil(dq[0] + window_seconds - now)))
                return False, retry_after

            dq.append(now)

            if len(self._buckets) > 10_000:
                stale = [
                    k
                    for k, v in self._buckets.items()
                    if not v or v[-1] <= cutoff
                ]
                for k in stale:
                    self._buckets.pop(k, None)

            return True, 0

    def check_or_raise(
        self,
        actor: str,
        bucket: str,
        limit: int,
        window_seconds: float,
    ) -> None:
        allowed, retry_after = self.allow(actor, bucket, limit, window_seconds)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded for '{bucket}'; retry after {retry_after}s",
                headers={"Retry-After": str(retry_after)},
            )

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


default_rate_limiter = SlidingWindowRateLimiter()

__all__ = [
    "ALLOWED_UPLOAD_EXTENSIONS",
    "MACRO_OFFICE_EXTENSIONS",
    "SlidingWindowRateLimiter",
    "clear_webhook_nonce_cache",
    "compute_hmac_webhook_signature",
    "decrypt_secret",
    "default_rate_limiter",
    "encrypt_secret",
    "resolve_project_jailed_path",
    "safe_parse_xml",
    "sanitize_download_filename",
    "sanitize_project_slug",
    "sanitize_spreadsheet_cell",
    "strip_external_markdown_images",
    "strip_memory_echo_blocks",
    "strip_prompt_injection_delimiters",
    "validate_doc_key",
    "validate_doc_version",
    "validate_no_office_macros",
    "validate_outbound_url",
    "_validate_outbound_url",
    "validate_upload_bytes",
    "validate_zip_archive",
    "verify_hmac_webhook",
]
