#!/usr/bin/env python3
# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Stamp proprietary provenance headers and Ed25519-sign Project-Brain GES sources."""

from __future__ import annotations

import argparse
import base64
import importlib
import json
import os
import re
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Final, List, Tuple

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
SRC_ROOT: Final[Path] = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

import projectbrain.core.ownership_seal as ownership_seal  # noqa: E402

OWNERSHIP_SEAL_FILE: Final[Path] = REPO_ROOT / "src" / "projectbrain" / "core" / "ownership_seal.py"
MANIFEST_FILE: Final[Path] = REPO_ROOT / ownership_seal.MANIFEST_REL_PATH

_SPDX_MARKER: Final[str] = "SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary"
_CODING_COOKIE_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t\f]*#.*?coding[:=][ \t]*[-_.a-zA-Z0-9]+"
)
_PUBLIC_KEY_CONST_RE: Final[re.Pattern[str]] = re.compile(
    r'(SEALED_PUBLIC_KEY_PEM:\s*Final\[str\]\s*=\s*""")[\s\S]*?(""")'
)

LEGAL_DOC_REL_PATHS: Final[tuple[str, ...]] = (
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "SECURITY.md",
    "docs/legal/VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md",
    "docs/legal/LIABILITY_AND_CIRCULATION_TERMS.md",
)

CORE_UI_REL_PATHS: Final[tuple[str, ...]] = (
    "src/projectbrain/server/static/index.html",
    "src/projectbrain/server/static/app.js",
    "src/projectbrain/server/static/style.css",
    "src/projectbrain/server/static/modules/legal_modal.js",
)


def _assert_private_key_location(key_path: Path, allow_in_repo: bool) -> Path:
    """Reject private key paths located inside REPO_ROOT unless explicitly allowed for tests."""
    if key_path.is_symlink():
        raise ValueError(f"Refusing symlink private key path: {key_path}")
    resolved = key_path.resolve(strict=False)
    repo_resolved = REPO_ROOT.resolve(strict=True)
    if not allow_in_repo and resolved.is_relative_to(repo_resolved):
        raise ValueError(
            "Security rule: Ed25519 private key MUST be stored outside the repository root."
        )
    return resolved


def _atomic_write_text(target: Path, content: str, mode: int | None = None) -> None:
    """Atomically write UTF-8 text into target's parent directory without following symlinks."""
    if target.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink: {target}")
    existing_mode = stat.S_IMODE(os.lstat(target).st_mode) if target.exists() else None
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        target_mode = mode if mode is not None else existing_mode
        if target_mode is not None:
            os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_private_key(key_path: Path, allow_in_repo: bool) -> Ed25519PrivateKey:
    """Safely load an unencrypted Ed25519 private key from outside the repository."""
    resolved = _assert_private_key_location(key_path, allow_in_repo)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(resolved), os.O_RDONLY | o_nofollow)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Private key path is not a regular file: {key_path}")
        if st.st_size > 65536:
            raise ValueError(f"Private key file unexpectedly large: {key_path}")
        raw = os.read(fd, 65536)
    finally:
        os.close(fd)

    loaded = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(loaded, Ed25519PrivateKey):
        raise ValueError("Only Ed25519 private keys are supported for source provenance signing.")
    return loaded


def _export_public_key_pem(private_key: Ed25519PrivateKey) -> str:
    return (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
        .strip()
    )


def generate_keypair(key_path: Path, allow_in_repo: bool) -> None:
    """Generate a new Ed25519 private key PEM outside the repo with 0600 permissions."""
    resolved = _assert_private_key_location(key_path, allow_in_repo)
    if resolved.exists():
        raise FileExistsError(f"Refusing to overwrite existing key file: {resolved}")
    resolved.parent.mkdir(parents=True, exist_ok=True)

    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = _export_public_key_pem(private_key)
    fp = ownership_seal.get_public_key_fingerprint(public_pem)

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(resolved), flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        mv = memoryview(private_pem)
        written = 0
        while written < len(mv):
            n = os.write(fd, mv[written:])
            if n <= 0:
                raise OSError("Short write while saving Ed25519 private key")
            written += n
        os.fsync(fd)
    finally:
        os.close(fd)

    print(f"Generated Ed25519 private key: {resolved} (mode 0600)")
    print(f"Public key fingerprint (SHA-256): {fp}")
    print(f"Public key fingerprint (short):   {fp[:16].upper()}")
    print("Store this private key offline outside the repository and back it up securely.")


def embed_public_key(private_key_path: Path, allow_in_repo: bool) -> str:
    """Extract Ed25519 public key PEM and embed it cleanly in ownership_seal.py."""
    private_key = _load_private_key(private_key_path, allow_in_repo)
    public_pem = _export_public_key_pem(private_key)

    source_text = OWNERSHIP_SEAL_FILE.read_text(encoding="utf-8")
    updated_text, count = _PUBLIC_KEY_CONST_RE.subn(
        lambda m: f"{m.group(1)}{public_pem}{m.group(2)}",
        source_text,
        count=1,
    )
    if count != 1:
        raise RuntimeError(
            "Failed to locate SEALED_PUBLIC_KEY_PEM triple-quoted sentinel in ownership_seal.py."
        )

    compile(updated_text, str(OWNERSHIP_SEAL_FILE), "exec")
    _atomic_write_text(OWNERSHIP_SEAL_FILE, updated_text)

    importlib.reload(ownership_seal)
    fp = ownership_seal.get_public_key_fingerprint(public_pem)
    print(f"Embedded Ed25519 public key into {OWNERSHIP_SEAL_FILE.relative_to(REPO_ROOT).as_posix()}")
    print(f"Public key fingerprint (SHA-256): {fp}")
    print(f"Public key fingerprint (short):   {fp[:16].upper()}")
    return public_pem


def _build_header_lines() -> List[str]:
    return [
        f"# Copyright (c) {ownership_seal.SEALED_COPYRIGHT_YEAR} "
        f"{ownership_seal.SEALED_OWNER}. All Rights Reserved.",
        f"# {_SPDX_MARKER}",
        f"# Provenance-ID: {ownership_seal.PROVENANCE_ID}",
    ]


def _stamp_python_source(text: str, header_lines: List[str]) -> Tuple[str, bool]:
    """Idempotently insert the 3-line ownership header respecting shebang and coding cookie."""
    if not text.strip():
        return text, False

    lines = text.splitlines(keepends=True)
    head_preview = "".join(lines[:15])
    if _SPDX_MARKER in head_preview:
        return text, False

    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    insert_at = 0
    if lines and lines[0].startswith("#!"):
        insert_at = 1
        if len(lines) > 1 and _CODING_COOKIE_RE.match(lines[1]):
            insert_at = 2
    elif lines and _CODING_COOKIE_RE.match(lines[0]):
        insert_at = 1
    elif len(lines) > 1 and lines[0].lstrip().startswith("#") and _CODING_COOKIE_RE.match(lines[1]):
        insert_at = 2

    header_block = [f"{line}{newline}" for line in header_lines]
    updated = "".join(lines[:insert_at] + header_block + lines[insert_at:])
    return updated, True


def stamp_headers() -> int:
    """Idempotently stamp proprietary ownership headers on all Python files in src/projectbrain/."""
    target_root = REPO_ROOT / "src" / "projectbrain"
    header_lines = _build_header_lines()
    stamped_count = 0
    skipped_count = 0

    for dirpath, dirnames, filenames in os.walk(target_root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for filename in sorted(filenames):
            if not filename.endswith(".py"):
                continue
            py_path = Path(dirpath) / filename
            if py_path.is_symlink():
                skipped_count += 1
                continue
            original = py_path.read_text(encoding="utf-8")
            updated, changed = _stamp_python_source(original, header_lines)
            if not changed:
                skipped_count += 1
                continue
            compile(updated, str(py_path), "exec")
            _atomic_write_text(py_path, updated)
            stamped_count += 1

    print(f"Stamped headers: {stamped_count} file(s) updated, {skipped_count} skipped.")
    return stamped_count


def collect_sealed_file_rel_paths() -> List[str]:
    """Return the deterministic sorted list of relative paths covered by the source seal."""
    rel_paths: set[str] = set()

    for rel in LEGAL_DOC_REL_PATHS:
        rel_paths.add(rel)
    rel_paths.add("pyproject.toml")
    for rel in CORE_UI_REL_PATHS:
        rel_paths.add(rel)

    pkg_root = REPO_ROOT / "src" / "projectbrain"
    for dirpath, dirnames, filenames in os.walk(pkg_root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for filename in sorted(filenames):
            if not filename.endswith(".py"):
                continue
            py_path = Path(dirpath) / filename
            if py_path.is_symlink():
                raise ValueError(f"Refusing symlink in sealed source tree: {py_path}")
            rel_paths.add(py_path.relative_to(REPO_ROOT).as_posix())

    return sorted(rel_paths)


def sign_source_tree(private_key_path: Path, allow_in_repo: bool) -> None:
    """Hash all sealed files, compute Merkle root, sign with Ed25519, and verify immediately."""
    private_key = _load_private_key(private_key_path, allow_in_repo)
    public_pem = _export_public_key_pem(private_key)

    importlib.reload(ownership_seal)
    embedded_pem = ownership_seal.SEALED_PUBLIC_KEY_PEM
    expected_fp = ownership_seal.get_public_key_fingerprint(public_pem)
    embedded_fp = ownership_seal.get_public_key_fingerprint(embedded_pem)
    if not embedded_fp:
        raise RuntimeError(
            "SEALED_PUBLIC_KEY_PEM is not embedded yet. Run --embed-public-key first."
        )
    if embedded_fp != expected_fp:
        raise ValueError(
            "Private key does not match SEALED_PUBLIC_KEY_PEM embedded in ownership_seal.py."
        )

    rel_paths = collect_sealed_file_rel_paths()
    file_hashes: Dict[str, str] = {}
    for rel in rel_paths:
        digest = ownership_seal.compute_file_sha256(REPO_ROOT / rel, REPO_ROOT)
        if digest is None:
            raise RuntimeError(f"Failed to hash required sealed file (missing or symlink): {rel}")
        file_hashes[rel] = digest

    merkle_root = ownership_seal.compute_merkle_root(file_hashes)
    payload = {
        "schema_version": 1,
        "algorithm": "Ed25519",
        "product_name": ownership_seal.SEALED_PRODUCT_NAME,
        "owner": ownership_seal.SEALED_OWNER,
        "owner_ascii": ownership_seal.SEALED_OWNER_ASCII,
        "copyright_year": ownership_seal.SEALED_COPYRIGHT_YEAR,
        "license_type": ownership_seal.SEALED_LICENSE_TYPE,
        "jurisdiction": ownership_seal.SEALED_JURISDICTION,
        "provenance_id": ownership_seal.PROVENANCE_ID,
        "public_key_fingerprint": embedded_fp,
        "signed_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "merkle_root": merkle_root,
        "sealed_file_count": len(file_hashes),
        "sealed_files": dict(sorted(file_hashes.items())),
    }

    signature_bytes = private_key.sign(ownership_seal.canonical_payload_bytes(payload))
    manifest_obj = {
        "payload": payload,
        "signature_b64": base64.b64encode(signature_bytes).decode("ascii"),
    }
    _atomic_write_text(
        MANIFEST_FILE,
        json.dumps(manifest_obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
    )

    report = ownership_seal.verify_source_seal(
        repo_root=REPO_ROOT,
        public_key_pem=embedded_pem,
        manifest_path=MANIFEST_FILE,
    )
    if not report["verified"] or report["status"] != "VERIFIED":
        raise RuntimeError(
            f"Post-sign self-verification FAILED: status={report['status']}, "
            f"reason={report['reason']}"
        )

    print(f"Wrote signed provenance manifest: {MANIFEST_FILE.relative_to(REPO_ROOT).as_posix()}")
    print(f"Status:       {report['status']}")
    print(f"Owner:        {report['owner']}")
    print(f"Provenance:   {report['provenance_id']}")
    print(f"Fingerprint:  {report['public_key_fingerprint_short']} ({report['public_key_fingerprint']})")
    print(f"Merkle Root:  {report['merkle_root']}")
    print(f"Sealed Files: {report['sealed_file_count']}")


def verify_seal(as_json: bool) -> int:
    """Verify the repository source ownership seal and print report."""
    importlib.reload(ownership_seal)
    report = ownership_seal.verify_source_seal(repo_root=REPO_ROOT)
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Status:                 {report['status']}")
        print(f"Verified:               {report['verified']}")
        print(f"Owner:                  {report['owner']}")
        print(f"Owner Locked in Source: {report['owner_locked_in_source']}")
        print(f"Provenance ID:          {report['provenance_id']}")
        print(f"Algorithm:              {report['algorithm']}")
        if report["public_key_fingerprint"]:
            print(
                f"Key Fingerprint:        {report['public_key_fingerprint_short']} "
                f"({report['public_key_fingerprint']})"
            )
        if report["merkle_root"]:
            print(f"Merkle Root:            {report['merkle_root']}")
        if report["signed_at"]:
            print(f"Signed At:              {report['signed_at']}")
        print(f"Sealed File Count:      {report['sealed_file_count']}")
        print(f"Mismatched Count:       {report['mismatched_count']}")
        print(f"Missing Count:          {report['missing_count']}")
        print(f"Env Override Blocked:   {report['env_override_blocked']}")
        print(f"Reason:                 {report['reason']}")
        if report["mismatched_files"]:
            print("Mismatched Files:")
            for rel in report["mismatched_files"]:
                print(f"  - {rel}")
        if report["missing_files"]:
            print("Missing Files:")
            for rel in report["missing_files"]:
                print(f"  - {rel}")
    return 0 if report["verified"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stamp proprietary ownership headers and Ed25519-sign Project-Brain GES sources."
    )
    parser.add_argument(
        "--generate-key",
        type=Path,
        metavar="PATH",
        help="Generate a new Ed25519 private key PEM outside the repository (mode 0600).",
    )
    parser.add_argument(
        "--embed-public-key",
        type=Path,
        metavar="PRIVATE_KEY_PATH",
        help="Extract the Ed25519 public key PEM and embed it into ownership_seal.py.",
    )
    parser.add_argument(
        "--stamp-headers",
        action="store_true",
        help="Idempotently insert the 3-line ownership header into src/projectbrain/**/*.py.",
    )
    parser.add_argument(
        "--sign",
        type=Path,
        metavar="PRIVATE_KEY_PATH",
        help="Sign the deterministic sealed file set and write _provenance_manifest.json.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify the repository Ed25519 source provenance seal.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON output for --verify.",
    )
    parser.add_argument(
        "--allow-temp-key-for-test",
        action="store_true",
        help="Allow private keys inside REPO_ROOT for isolated unit tests only.",
    )
    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    did_action = False
    try:
        if args.generate_key is not None:
            generate_keypair(args.generate_key, allow_in_repo=args.allow_temp_key_for_test)
            did_action = True
        if args.stamp_headers:
            stamp_headers()
            did_action = True
        if args.embed_public_key is not None:
            embed_public_key(args.embed_public_key, allow_in_repo=args.allow_temp_key_for_test)
            did_action = True
        if args.sign is not None:
            sign_source_tree(args.sign, allow_in_repo=args.allow_temp_key_for_test)
            did_action = True
        if args.verify:
            did_action = True
            return verify_seal(as_json=args.json)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not did_action:
        parser.print_help()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
