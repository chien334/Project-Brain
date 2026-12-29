# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Immutable source-locked ownership metadata and Ed25519 provenance seal verifier."""

from __future__ import annotations

import base64
import binascii
import errno
import hashlib
import hmac
import json
import logging
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Final, List, Mapping, Optional, Tuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]

# Immutable source-locked ownership & license constants (NEVER read from os.environ).
SEALED_PRODUCT_NAME: Final[str] = "Project-Brain GES"
SEALED_OWNER: Final[str] = "LÊ QUYẾT CHIẾN"
SEALED_OWNER_ASCII: Final[str] = "LE QUYET CHIEN"
SEALED_COPYRIGHT_YEAR: Final[str] = "2025-2026"
SEALED_COPYRIGHT_NOTICE: Final[str] = (
    "Copyright © 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved."
)
SEALED_LICENSE_TYPE: Final[str] = "Proprietary"
SEALED_LICENSE_NAME: Final[str] = "Giấy phép Bản quyền Độc quyền — All Rights Reserved"
SEALED_JURISDICTION: Final[str] = "Cộng hòa Xã hội Chủ nghĩa Việt Nam"
PROVENANCE_ID: Final[str] = (
    "PB-LQC-"
    + hashlib.sha256(b"LE QUYET CHIEN::Project-Brain-GES::VN::Proprietary")
    .hexdigest()[:16]
    .upper()
)

LOCKED_ENV_VARS: Final[tuple[str, ...]] = (
    "PB_LEGAL_OWNER",
    "PB_LEGAL_COPYRIGHT_YEAR",
    "PB_LEGAL_LICENSE_NAME",
    "PB_LEGAL_JURISDICTION",
)

_LOCKED_ENV_CANONICAL: Final[Dict[str, str]] = {
    "PB_LEGAL_OWNER": SEALED_OWNER,
    "PB_LEGAL_COPYRIGHT_YEAR": SEALED_COPYRIGHT_YEAR,
    "PB_LEGAL_LICENSE_NAME": SEALED_LICENSE_NAME,
    "PB_LEGAL_JURISDICTION": SEALED_JURISDICTION,
}

SEALED_PUBLIC_KEY_PLACEHOLDER: Final[str] = "__PENDING_PUBLIC_KEY__"
SEALED_PUBLIC_KEY_PEM: Final[str] = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAvFzhsGgJxOWZ+KE31HZ70S60B2hs83bQQCG8xlFJngU=
-----END PUBLIC KEY-----"""

MANIFEST_REL_PATH: Final[str] = "src/projectbrain/core/_provenance_manifest.json"
_SEAL_ALGORITHM: Final[str] = "Ed25519"
_MAX_MANIFEST_BYTES: Final[int] = 4 * 1024 * 1024  # 4 MiB hard cap
_MAX_SEALED_FILE_BYTES: Final[int] = 128 * 1024 * 1024  # 128 MiB hard cap per file
_MAX_REPORTED_FILES: Final[int] = 50
_SHA256_HEX_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_STRICT_TRUE_VALUES: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})


def detect_blocked_env_overrides() -> list[str]:
    """Return locked env var names whose non-empty values conflict with sealed constants."""
    blocked: List[str] = []
    for var_name in LOCKED_ENV_VARS:
        raw = os.environ.get(var_name)
        if raw is None:
            continue
        cleaned = raw.strip()
        if not cleaned:
            continue
        if cleaned != _LOCKED_ENV_CANONICAL[var_name]:
            blocked.append(var_name)
    return blocked


def _normalize_pem(pem: str) -> str:
    """Normalize PEM line endings and surrounding whitespace for stable fingerprinting."""
    if not isinstance(pem, str):
        return ""
    lines = [line.strip() for line in pem.strip().splitlines() if line.strip()]
    return "\n".join(lines)


def get_public_key_fingerprint(public_key_pem: str = SEALED_PUBLIC_KEY_PEM) -> str:
    """Return full lowercase SHA-256 hex fingerprint of normalized public key PEM bytes."""
    normalized = _normalize_pem(public_key_pem)
    if not normalized or SEALED_PUBLIC_KEY_PLACEHOLDER in normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _parse_safe_rel_parts(rel_path: str) -> Optional[tuple[str, ...]]:
    """Validate a POSIX relative path with no traversal, backslashes, or NUL bytes."""
    if not isinstance(rel_path, str) or not rel_path:
        return None
    if "\x00" in rel_path or "\\" in rel_path or rel_path.startswith("/"):
        return None
    pure = PurePosixPath(rel_path)
    if pure.is_absolute():
        return None
    parts = rel_path.split("/")
    if not parts:
        return None
    for part in parts:
        if part in ("", ".", ".."):
            return None
    return tuple(parts)


def _walk_open_nofollow(
    rel_parts: tuple[str, ...], root_resolved: Path
) -> Tuple[Optional[int], str]:
    """Open a regular file inside root_resolved rejecting symlinks at every segment."""
    if not rel_parts:
        return None, "mismatch"
    for part in rel_parts:
        if part in ("", ".", "..") or "\x00" in part or "/" in part or "\\" in part:
            return None, "mismatch"

    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_dir = getattr(os, "O_DIRECTORY", 0)
    use_dir_fd = (
        bool(o_dir)
        and hasattr(os, "supports_dir_fd")
        and (os.open in os.supports_dir_fd)
    )

    if use_dir_fd:
        try:
            cur_fd = os.open(str(root_resolved), os.O_RDONLY | o_dir)
        except OSError:
            return None, "mismatch"
        try:
            for part in rel_parts[:-1]:
                try:
                    next_fd = os.open(
                        part, os.O_RDONLY | o_dir | o_nofollow, dir_fd=cur_fd
                    )
                except FileNotFoundError:
                    return None, "missing"
                except OSError:
                    return None, "mismatch"
                os.close(cur_fd)
                cur_fd = next_fd

            leaf = rel_parts[-1]
            try:
                file_fd = os.open(leaf, os.O_RDONLY | o_nofollow, dir_fd=cur_fd)
            except FileNotFoundError:
                return None, "missing"
            except OSError:
                return None, "mismatch"
        finally:
            os.close(cur_fd)
    else:
        current = root_resolved
        for part in rel_parts:
            current = current / part
            try:
                st_link = os.lstat(current)
            except FileNotFoundError:
                return None, "missing"
            except OSError:
                return None, "mismatch"
            if stat.S_ISLNK(st_link.st_mode):
                return None, "mismatch"
        try:
            resolved = current.resolve(strict=False)
        except OSError:
            return None, "mismatch"
        if not resolved.is_relative_to(root_resolved):
            return None, "mismatch"
        try:
            file_fd = os.open(str(resolved), os.O_RDONLY | o_nofollow)
        except FileNotFoundError:
            return None, "missing"
        except OSError:
            return None, "mismatch"

    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(file_fd)
            return None, "mismatch"
    except OSError:
        os.close(file_fd)
        return None, "mismatch"

    return file_fd, "ok"


def _hash_fd_sha256(fd: int, max_bytes: int = _MAX_SEALED_FILE_BYTES) -> Optional[str]:
    """Compute SHA-256 hex digest of an already-opened regular file descriptor."""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        hasher = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            hasher.update(chunk)
        return hasher.hexdigest()
    except OSError:
        return None
    finally:
        os.close(fd)


def _read_fd_bytes(fd: int, max_bytes: int) -> Optional[bytes]:
    """Read an already-opened regular file descriptor up to max_bytes."""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        chunks: List[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _inspect_and_hash_rel_path(
    rel_path: str, root_resolved: Path
) -> Tuple[Optional[str], str]:
    """Safely validate, open (no symlinks), and SHA-256 hash a repo-relative file."""
    parts = _parse_safe_rel_parts(rel_path)
    if parts is None:
        return None, "mismatch"
    fd, state = _walk_open_nofollow(parts, root_resolved)
    if fd is None:
        return None, state
    digest = _hash_fd_sha256(fd)
    if digest is None:
        return None, "mismatch"
    return digest, "ok"


def compute_file_sha256(path: Path, repo_root: Path) -> Optional[str]:
    """Compute SHA-256 hex digest of a regular file within repo_root without following symlinks."""
    try:
        root_resolved = Path(repo_root).resolve(strict=True)
    except OSError:
        return None

    candidate = Path(path)
    if candidate.is_absolute():
        rel: Optional[Path] = None
        for base in (Path(repo_root), root_resolved):
            try:
                rel = candidate.relative_to(base)
                break
            except ValueError:
                continue
        if rel is None:
            return None
        rel_str = rel.as_posix()
    else:
        rel_str = candidate.as_posix()

    digest, state = _inspect_and_hash_rel_path(rel_str, root_resolved)
    return digest if state == "ok" else None


def compute_merkle_root(file_hashes: Mapping[str, str]) -> str:
    """Compute deterministic SHA-256 Merkle root over sorted 'rel_path:sha256' entries."""
    material = "\n".join(f"{k}:{file_hashes[k]}" for k in sorted(file_hashes))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def canonical_payload_bytes(manifest_payload: Mapping[str, Any]) -> bytes:
    """Serialize a manifest payload canonically for deterministic Ed25519 signing."""
    return json.dumps(
        manifest_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _read_manifest_bytes(
    manifest_path: Path, repo_root: Path, use_default_location: bool
) -> Tuple[Optional[bytes], str]:
    """Read manifest bytes safely with O_NOFOLLOW, regular-file check, and 4 MiB cap."""
    if use_default_location:
        try:
            root_resolved = repo_root.resolve(strict=True)
        except OSError:
            return None, "missing"
        parts = _parse_safe_rel_parts(MANIFEST_REL_PATH)
        if parts is None:
            return None, "invalid"
        fd, state = _walk_open_nofollow(parts, root_resolved)
        if fd is None:
            return None, "missing" if state == "missing" else "invalid"
        raw = _read_fd_bytes(fd, _MAX_MANIFEST_BYTES)
        return (raw, "ok") if raw is not None else (None, "invalid")

    # Explicit manifest_path override (e.g., isolated test fixtures).
    candidate = Path(manifest_path)
    try:
        root_resolved = repo_root.resolve(strict=True)
    except OSError:
        root_resolved = None

    if root_resolved is not None:
        rel: Optional[Path] = None
        for base in (repo_root, root_resolved):
            try:
                rel = candidate.relative_to(base)
                break
            except ValueError:
                continue
        if rel is not None:
            parts = _parse_safe_rel_parts(rel.as_posix())
            if parts is None:
                return None, "invalid"
            fd, state = _walk_open_nofollow(parts, root_resolved)
            if fd is None:
                return None, "missing" if state == "missing" else "invalid"
            raw = _read_fd_bytes(fd, _MAX_MANIFEST_BYTES)
            return (raw, "ok") if raw is not None else (None, "invalid")

    try:
        st_link = os.lstat(candidate)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "invalid"
    if stat.S_ISLNK(st_link.st_mode) or not stat.S_ISREG(st_link.st_mode):
        return None, "invalid"

    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(candidate), os.O_RDONLY | o_nofollow)
    except FileNotFoundError:
        return None, "missing"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, "invalid"
        return None, "invalid"

    raw = _read_fd_bytes(fd, _MAX_MANIFEST_BYTES)
    return (raw, "ok") if raw is not None else (None, "invalid")


def _load_ed25519_public_key(public_key_pem: str) -> Tuple[Optional[Ed25519PublicKey], str]:
    """Load and validate an Ed25519 public key PEM."""
    normalized = _normalize_pem(public_key_pem)
    if not normalized or SEALED_PUBLIC_KEY_PLACEHOLDER in normalized:
        return None, "missing"
    try:
        loaded = serialization.load_pem_public_key(normalized.encode("utf-8"))
    except (ValueError, TypeError):
        return None, "invalid"
    if not isinstance(loaded, Ed25519PublicKey):
        return None, "invalid"
    return loaded, "ok"


def _build_seal_result(
    *,
    verified: bool,
    status: str,
    reason: str,
    blocked_env_vars: List[str],
    public_key_fingerprint: str = "",
    merkle_root: str = "",
    signed_at: str = "",
    sealed_file_count: int = 0,
    mismatched_files: Optional[List[str]] = None,
    missing_files: Optional[List[str]] = None,
) -> Dict[str, Any]:
    mm = mismatched_files or []
    ms = missing_files or []
    return {
        "verified": bool(verified),
        "status": status,
        "algorithm": _SEAL_ALGORITHM,
        "owner": SEALED_OWNER,
        "owner_locked_in_source": True,
        "provenance_id": PROVENANCE_ID,
        "public_key_fingerprint": public_key_fingerprint,
        "public_key_fingerprint_short": (
            public_key_fingerprint[:16].upper() if public_key_fingerprint else ""
        ),
        "merkle_root": merkle_root,
        "signed_at": signed_at,
        "sealed_file_count": int(sealed_file_count),
        "mismatched_count": len(mm),
        "missing_count": len(ms),
        "mismatched_files": mm[:_MAX_REPORTED_FILES],
        "missing_files": ms[:_MAX_REPORTED_FILES],
        "env_override_blocked": bool(blocked_env_vars),
        "blocked_env_vars": list(blocked_env_vars),
        "reason": reason,
    }


def verify_source_seal(
    repo_root: Optional[Path] = None,
    public_key_pem: Optional[str] = None,
    manifest_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify Ed25519 provenance signature, ownership identity, Merkle root, and file hashes."""
    blocked_vars = detect_blocked_env_overrides()
    root = REPO_ROOT if repo_root is None else Path(repo_root)
    pk_pem = SEALED_PUBLIC_KEY_PEM if public_key_pem is None else public_key_pem
    use_default_manifest = manifest_path is None
    m_path = (root / MANIFEST_REL_PATH) if use_default_manifest else Path(manifest_path)

    public_key, pk_state = _load_ed25519_public_key(pk_pem)
    pk_fp = get_public_key_fingerprint(pk_pem) if pk_state == "ok" else ""
    if pk_state == "missing":
        return _build_seal_result(
            verified=False,
            status="UNSIGNED",
            reason="public_key_missing",
            blocked_env_vars=blocked_vars,
        )
    if pk_state != "ok" or public_key is None:
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="public_key_invalid",
            blocked_env_vars=blocked_vars,
        )

    raw_manifest, m_state = _read_manifest_bytes(m_path, root, use_default_manifest)
    if m_state == "missing":
        return _build_seal_result(
            verified=False,
            status="UNSIGNED",
            reason="manifest_missing",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
        )
    if m_state != "ok" or raw_manifest is None:
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="manifest_unreadable",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
        )

    try:
        manifest_obj = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="manifest_invalid_json",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
        )

    if not isinstance(manifest_obj, dict):
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="manifest_invalid_structure",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
        )

    payload = manifest_obj.get("payload")
    signature_b64 = manifest_obj.get("signature_b64")
    if (
        not isinstance(payload, dict)
        or not isinstance(signature_b64, str)
        or not signature_b64.strip()
    ):
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="manifest_invalid_structure",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
        )

    merkle_raw = payload.get("merkle_root")
    merkle_root = merkle_raw if isinstance(merkle_raw, str) else ""
    signed_at_raw = payload.get("signed_at")
    signed_at = signed_at_raw if isinstance(signed_at_raw, str) else ""
    sealed_files = payload.get("sealed_files")
    sealed_file_count = len(sealed_files) if isinstance(sealed_files, dict) else 0

    # Verify cryptographic signature first against exact canonical payload bytes.
    try:
        sig_bytes = base64.b64decode(signature_b64.strip(), validate=True)
    except (binascii.Error, ValueError):
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="signature_invalid",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
            merkle_root=merkle_root,
            signed_at=signed_at,
            sealed_file_count=sealed_file_count,
        )
    if len(sig_bytes) != 64:
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="signature_invalid",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
            merkle_root=merkle_root,
            signed_at=signed_at,
            sealed_file_count=sealed_file_count,
        )
    try:
        public_key.verify(sig_bytes, canonical_payload_bytes(payload))
    except InvalidSignature:
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="signature_invalid",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
            merkle_root=merkle_root,
            signed_at=signed_at,
            sealed_file_count=sealed_file_count,
        )

    # Verify immutable identity & public key fingerprint inside signed payload.
    payload_fp = payload.get("public_key_fingerprint")
    identity_ok = (
        payload.get("owner") == SEALED_OWNER
        and payload.get("owner_ascii") == SEALED_OWNER_ASCII
        and payload.get("provenance_id") == PROVENANCE_ID
        and isinstance(payload_fp, str)
        and hmac.compare_digest(payload_fp, pk_fp)
    )
    if "product_name" in payload and payload["product_name"] != SEALED_PRODUCT_NAME:
        identity_ok = False
    if "algorithm" in payload and payload["algorithm"] != _SEAL_ALGORITHM:
        identity_ok = False
    if "license_type" in payload and payload["license_type"] != SEALED_LICENSE_TYPE:
        identity_ok = False
    if not identity_ok:
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="identity_mismatch",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
            merkle_root=merkle_root,
            signed_at=signed_at,
            sealed_file_count=sealed_file_count,
        )

    # Validate sealed_files structure and Merkle root.
    if not isinstance(sealed_files, dict) or not sealed_files:
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="merkle_invalid",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
            merkle_root=merkle_root,
            signed_at=signed_at,
            sealed_file_count=sealed_file_count,
        )

    normalized_hashes: Dict[str, str] = {}
    for rel_key, expected_hash in sealed_files.items():
        if not isinstance(rel_key, str) or not isinstance(expected_hash, str):
            return _build_seal_result(
                verified=False,
                status="TAMPERED",
                reason="manifest_invalid_entries",
                blocked_env_vars=blocked_vars,
                public_key_fingerprint=pk_fp,
                merkle_root=merkle_root,
                signed_at=signed_at,
                sealed_file_count=sealed_file_count,
            )
        if not _SHA256_HEX_RE.fullmatch(expected_hash):
            return _build_seal_result(
                verified=False,
                status="TAMPERED",
                reason="manifest_invalid_entries",
                blocked_env_vars=blocked_vars,
                public_key_fingerprint=pk_fp,
                merkle_root=merkle_root,
                signed_at=signed_at,
                sealed_file_count=sealed_file_count,
            )
        normalized_hashes[rel_key] = expected_hash

    recomputed_merkle = compute_merkle_root(normalized_hashes)
    if not _SHA256_HEX_RE.fullmatch(merkle_root) or not hmac.compare_digest(
        recomputed_merkle, merkle_root
    ):
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="merkle_mismatch",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
            merkle_root=merkle_root,
            signed_at=signed_at,
            sealed_file_count=len(normalized_hashes),
        )

    # Verify every sealed file on disk without symlink escapes.
    try:
        root_resolved = root.resolve(strict=True)
    except OSError:
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason="files_missing",
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
            merkle_root=merkle_root,
            signed_at=signed_at,
            sealed_file_count=len(normalized_hashes),
            missing_files=sorted(normalized_hashes.keys()),
        )

    mismatched_files: List[str] = []
    missing_files: List[str] = []
    for rel_key in sorted(normalized_hashes.keys()):
        expected_hash = normalized_hashes[rel_key]
        if _parse_safe_rel_parts(rel_key) is None:
            safe_label = "<invalid_rel_path>"
            mismatched_files.append(safe_label)
            continue
        actual_hash, file_state = _inspect_and_hash_rel_path(rel_key, root_resolved)
        if file_state == "missing":
            missing_files.append(rel_key)
        elif actual_hash is None or not hmac.compare_digest(actual_hash, expected_hash):
            mismatched_files.append(rel_key)

    if mismatched_files or missing_files:
        reason = "files_modified" if mismatched_files else "files_missing"
        return _build_seal_result(
            verified=False,
            status="TAMPERED",
            reason=reason,
            blocked_env_vars=blocked_vars,
            public_key_fingerprint=pk_fp,
            merkle_root=merkle_root,
            signed_at=signed_at,
            sealed_file_count=len(normalized_hashes),
            mismatched_files=mismatched_files,
            missing_files=missing_files,
        )

    return _build_seal_result(
        verified=True,
        status="VERIFIED",
        reason="ok",
        blocked_env_vars=blocked_vars,
        public_key_fingerprint=pk_fp,
        merkle_root=merkle_root,
        signed_at=signed_at,
        sealed_file_count=len(normalized_hashes),
    )


def enforce_startup_seal(logger: logging.Logger) -> Dict[str, Any]:
    """Verify source ownership seal on startup and optionally fail closed in strict mode."""
    result = verify_source_seal()
    if result["env_override_blocked"]:
        logger.warning(
            "Ignored attempt to override locked ownership/license via env vars: %s "
            "(source-locked owner '%s' enforced).",
            ", ".join(result["blocked_env_vars"]),
            SEALED_OWNER,
        )

    if result["verified"]:
        logger.info(
            "Source ownership seal VERIFIED (owner=%s, provenance_id=%s, files=%d, fp=%s).",
            result["owner"],
            result["provenance_id"],
            result["sealed_file_count"],
            result["public_key_fingerprint_short"],
        )
        return result

    logger.critical(
        "Project-Brain GES source ownership seal %s "
        "(reason=%s, provenance_id=%s, mismatched=%d, missing=%d).",
        result["status"],
        result["reason"],
        result["provenance_id"],
        result["mismatched_count"],
        result["missing_count"],
    )

    strict_val = os.environ.get("PB_SEAL_ENFORCE_STRICT", "").strip().lower()
    if strict_val in _STRICT_TRUE_VALUES:
        raise RuntimeError(
            "Project-Brain GES source ownership seal verification FAILED "
            f"(status={result['status']}, reason={result['reason']}, "
            f"mismatched={result['mismatched_count']}, missing={result['missing_count']})."
        )
    return result
