"""Comprehensive test suite for Legal, Proprietary License, Source-Locked Ownership,
Ed25519 Cryptographic Source Provenance Seal, Vietnam Security/Data Compliance,
Rule-1 Auth Boundary, and Frontend Air-Gap UI invariants.

Covers:
1. Legal & compliance document integrity (`LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`,
   `SECURITY.md`, `docs/legal/VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md`,
   `docs/legal/LIABILITY_AND_CIRCULATION_TERMS.md`, `pyproject.toml`, `.env.example`,
   `.env.prod.example`, `.gitignore`).
2. Backend `/legal/info`, `/legal/seal`, and `/legal/document/{doc_key}` API contracts,
   SHA-256 verification, Rule-1 auth boundary (`PB_REQUIRE_REST_AUTH=true` vs `false`),
   path-traversal / multi-segment rejection, non-GET fail-closed behavior, source-locked
   ownership immutability against `PB_LEGAL_OWNER` / license / jurisdiction env tampering,
   and live `PB_LEGAL_EMAIL/PHONE/ADDRESS` sanitization.
3. Ed25519 Cryptographic Source Provenance Seal verification, isolated `tmp_path`
   anti-tamper tests, strict startup enforcement (`PB_SEAL_ENFORCE_STRICT=true`),
   `projectbrain verify-seal --json` CLI check, and core Python SPDX header checks.
4. Frontend UI (`index.html`, `legal_modal.js`, `style.css`) DOM contract, Ed25519 seal
   UI markers, `node --check` syntax verification, XSS safety, and air-gap hygiene.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ges_helpers import make_ges_client
from projectbrain.core import ownership_seal
from projectbrain.core.config import env
from projectbrain.core.ownership_seal import (
    MANIFEST_REL_PATH,
    PROVENANCE_ID,
    SEALED_COPYRIGHT_YEAR,
    SEALED_JURISDICTION,
    SEALED_LICENSE_NAME,
    SEALED_LICENSE_TYPE,
    SEALED_OWNER,
    SEALED_OWNER_ASCII,
    SEALED_PRODUCT_NAME,
    canonical_payload_bytes,
    compute_merkle_root,
    enforce_startup_seal,
    get_public_key_fingerprint,
    verify_source_seal,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static"

LEGAL_DOC_FILES: Dict[str, Path] = {
    "license": REPO_ROOT / "LICENSE",
    "notice": REPO_ROOT / "NOTICE",
    "third_party": REPO_ROOT / "THIRD_PARTY_NOTICES.md",
    "security": REPO_ROOT / "SECURITY.md",
    "vn_compliance": REPO_ROOT / "docs" / "legal" / "VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md",
    "circulation": REPO_ROOT / "docs" / "legal" / "LIABILITY_AND_CIRCULATION_TERMS.md",
}

EXPECTED_OWNER = "LÊ QUYẾT CHIẾN"
EXPECTED_PROVENANCE_ID = "PB-LQC-1B84CA5BC61D750F"
EXPECTED_VN_LAWS: Tuple[str, ...] = (
    "86/2015/QH13",
    "85/2016/NĐ-CP",
    "24/2018/QH14",
    "53/2022/NĐ-CP",
    "91/2025/QH15",
    "71/2025/QH15",
)
LOCKED_LEGAL_ENV_KEYS: Tuple[str, ...] = (
    "PB_LEGAL_OWNER",
    "PB_LEGAL_COPYRIGHT_YEAR",
    "PB_LEGAL_LICENSE_NAME",
    "PB_LEGAL_JURISDICTION",
)
REQUIRED_DEPLOY_LEGAL_ENV_KEYS: Tuple[str, ...] = (
    "PB_LEGAL_EMAIL",
    "PB_LEGAL_PHONE",
    "PB_LEGAL_ADDRESS",
    "PB_SEAL_ENFORCE_STRICT",
)
ALL_LEGAL_ENV_KEYS: Tuple[str, ...] = (
    *LOCKED_LEGAL_ENV_KEYS,
    *REQUIRED_DEPLOY_LEGAL_ENV_KEYS,
)
CORE_SPDX_SPOT_CHECK_FILES: Tuple[Path, ...] = (
    REPO_ROOT / "src" / "projectbrain" / "server" / "api.py",
    REPO_ROOT / "src" / "projectbrain" / "core" / "legal_metadata.py",
    REPO_ROOT / "src" / "projectbrain" / "core" / "ownership_seal.py",
    REPO_ROOT / "src" / "projectbrain" / "graphify_engine" / "kb_linker.py",
    REPO_ROOT / "src" / "projectbrain" / "core" / "db.py",
)

_EXTERNAL_URL_RE = re.compile(r"https?://[^\s)'\"`]+", re.I)
_INLINE_EVENT_ATTR_RE = re.compile(
    r"(?<!\.)\bon(?:click|change|input|submit|load|error|focus|blur|keyup|keydown|"
    r"mousedown|mouseup|mouseover|mouseout|dblclick|contextmenu)\s*=\s*[\"']",
    re.I,
)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _clear_legal_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ALL_LEGAL_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _generate_ed25519_keypair() -> Tuple[Ed25519PrivateKey, str]:
    private_key = Ed25519PrivateKey.generate()
    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    return private_key, public_pem


def _build_signed_mini_repo(
    base_dir: Path,
) -> Tuple[Path, Path, Ed25519PrivateKey, str, Dict[str, Any]]:
    """Create an isolated mini repo tree signed with a fresh Ed25519 keypair in tmp_path."""
    mini_repo = base_dir / "mini_repo"
    src_file = mini_repo / "src" / "app.py"
    license_file = mini_repo / "LICENSE"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text(
        "# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.\n"
        "VALUE = 42\n",
        encoding="utf-8",
    )
    license_file.write_text(
        f"Copyright (c) {SEALED_COPYRIGHT_YEAR} {SEALED_OWNER}. All Rights Reserved.\n",
        encoding="utf-8",
    )

    private_key, public_pem = _generate_ed25519_keypair()
    sealed_files = {
        "LICENSE": hashlib.sha256(license_file.read_bytes()).hexdigest(),
        "src/app.py": hashlib.sha256(src_file.read_bytes()).hexdigest(),
    }
    payload: Dict[str, Any] = {
        "algorithm": "Ed25519",
        "copyright_year": SEALED_COPYRIGHT_YEAR,
        "jurisdiction": SEALED_JURISDICTION,
        "license_type": SEALED_LICENSE_TYPE,
        "merkle_root": compute_merkle_root(sealed_files),
        "owner": SEALED_OWNER,
        "owner_ascii": SEALED_OWNER_ASCII,
        "product_name": SEALED_PRODUCT_NAME,
        "provenance_id": PROVENANCE_ID,
        "public_key_fingerprint": get_public_key_fingerprint(public_pem),
        "schema_version": 1,
        "sealed_file_count": len(sealed_files),
        "sealed_files": sealed_files,
        "signed_at": "2026-01-01T00:00:00+00:00",
    }
    signature_b64 = base64.b64encode(
        private_key.sign(canonical_payload_bytes(payload))
    ).decode("ascii")
    manifest_obj: Dict[str, Any] = {
        "payload": payload,
        "signature_b64": signature_b64,
    }
    manifest_path = mini_repo / MANIFEST_REL_PATH
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest_obj, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return mini_repo, manifest_path, private_key, public_pem, manifest_obj


# ---------------------------------------------------------------------------
# 1. Legal & Compliance Document Integrity
# ---------------------------------------------------------------------------


def test_all_six_legal_compliance_files_exist_and_non_empty() -> None:
    assert len(LEGAL_DOC_FILES) == 6
    for key, doc_path in LEGAL_DOC_FILES.items():
        assert doc_path.exists(), f"Missing legal document '{key}': {doc_path}"
        assert doc_path.is_file(), f"Legal document '{key}' is not a regular file: {doc_path}"
        assert not doc_path.is_symlink(), f"Legal document '{key}' must not be a symlink: {doc_path}"
        content = doc_path.read_text(encoding="utf-8")
        assert len(content.strip()) > 200, f"Legal document '{key}' is unexpectedly short"


def test_license_ownership_proprietary_terms_and_vietnam_ip_law() -> None:
    text = LEGAL_DOC_FILES["license"].read_text(encoding="utf-8")

    assert EXPECTED_OWNER in text
    assert "All Rights Reserved" in text
    assert "LicenseRef-ProjectBrain-Proprietary" in text
    assert "Proprietary" in text or "Độc quyền" in text

    # Vietnam IP Law citations
    assert "50/2005/QH11" in text
    assert "07/2022/QH15" in text

    # Vietnam governing law & dispute jurisdiction
    assert "Cộng hòa Xã hội Chủ nghĩa Việt Nam" in text
    assert "Tòa án" in text
    assert "VIAC" in text


def test_notice_and_third_party_preserve_openmemory_apache2_and_owner() -> None:
    for key in ("notice", "third_party"):
        text = LEGAL_DOC_FILES[key].read_text(encoding="utf-8")
        assert EXPECTED_OWNER in text, f"{key} missing owner attribution"
        assert "OpenMemory" in text, f"{key} missing upstream OpenMemory attribution"
        assert "nullure" in text, f"{key} missing upstream nullure copyright holder"
        assert (
            "Apache License 2.0" in text
            or "Apache License, Version 2.0" in text
            or "Apache-2.0" in text
        ), f"{key} missing Apache-2.0 license attribution"


@pytest.mark.parametrize("doc_key", ("security", "vn_compliance"))
def test_security_and_vn_compliance_cite_key_vietnamese_laws(doc_key: str) -> None:
    text = LEGAL_DOC_FILES[doc_key].read_text(encoding="utf-8")
    assert EXPECTED_OWNER in text
    for law_ref in EXPECTED_VN_LAWS:
        assert law_ref in text, f"{doc_key} missing required Vietnam law citation: {law_ref}"


def test_circulation_terms_reference_owner_and_vn_frameworks() -> None:
    text = LEGAL_DOC_FILES["circulation"].read_text(encoding="utf-8")
    assert EXPECTED_OWNER in text
    assert "50/2005/QH11" in text
    assert "07/2022/QH15" in text
    assert "85/2016/NĐ-CP" in text
    assert "91/2025/QH15" in text
    assert "Cục Bản quyền tác giả" in text


def test_pyproject_toml_proprietary_metadata_via_tomllib() -> None:
    pyproject_path = REPO_ROOT / "pyproject.toml"
    assert pyproject_path.is_file()
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

    project = data.get("project")
    assert isinstance(project, dict)

    authors = project.get("authors") or []
    author_names = [a.get("name", "") for a in authors if isinstance(a, dict)]
    assert EXPECTED_OWNER in author_names, f"Owner missing in pyproject.toml authors: {authors!r}"

    assert project.get("license") == {"file": "LICENSE"}, (
        f"Expected license = {{ file = 'LICENSE' }}, got {project.get('license')!r}"
    )

    classifiers = project.get("classifiers") or []
    assert any("Proprietary" in c for c in classifiers), (
        f"Missing Proprietary classifier in pyproject.toml: {classifiers!r}"
    )
    assert "License :: Other/Proprietary License" in classifiers


@pytest.mark.parametrize("env_filename", (".env.example", ".env.prod.example"))
def test_env_templates_include_legal_contact_variables(env_filename: str) -> None:
    env_path = REPO_ROOT / env_filename
    assert env_path.is_file(), f"Missing {env_filename}"
    text = env_path.read_text(encoding="utf-8")

    # Source-locked ownership/license keys MUST NOT be defined as active KEY= assignments.
    for locked_var in LOCKED_LEGAL_ENV_KEYS:
        assert not re.search(rf"(?m)^\s*{re.escape(locked_var)}\s*=", text), (
            f"{env_filename} must NOT expose source-locked {locked_var} as an active KEY= assignment"
        )

    # Deployment contact & strict-seal toggles MUST be present as active KEY= assignments.
    for deploy_var in REQUIRED_DEPLOY_LEGAL_ENV_KEYS:
        assert re.search(rf"(?m)^\s*{re.escape(deploy_var)}\s*=", text), (
            f"{env_filename} missing active {deploy_var}= assignment"
        )
    assert EXPECTED_OWNER in text


def test_gitignore_protects_ed25519_owner_signing_keys() -> None:
    gitignore_path = REPO_ROOT / ".gitignore"
    assert gitignore_path.is_file(), "Missing .gitignore"
    lines = {line.strip() for line in gitignore_path.read_text(encoding="utf-8").splitlines()}
    for required_pattern in (
        "*.ed25519.pem",
        ".projectbrain-keys/",
        "le_quyet_chien_*.pem",
    ):
        assert required_pattern in lines, (
            f".gitignore missing owner signing key ignore rule: {required_pattern!r}"
        )


# ---------------------------------------------------------------------------
# 2. Backend API & Rule-1 Security Boundary
# ---------------------------------------------------------------------------


def test_legal_info_unauthenticated_under_rest_auth_and_no_path_leak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_legal_env(monkeypatch)
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        resp = client.get("/legal/info")
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.headers.get("x-content-type-options") == "nosniff"

        body = resp.json()
        assert body["owner"] == EXPECTED_OWNER
        assert body["license_type"] == "Proprietary"

        docs = body.get("documents")
        assert isinstance(docs, list)
        docs_by_key = {item["key"]: item for item in docs}
        assert set(docs_by_key.keys()) == set(LEGAL_DOC_FILES.keys())

        for key, disk_path in LEGAL_DOC_FILES.items():
            entry = docs_by_key[key]
            assert entry["available"] is True, f"Document '{key}' marked unavailable"
            sha_short = entry.get("sha256_short")
            assert isinstance(sha_short, str) and len(sha_short) >= 12
            expected_prefix = hashlib.sha256(disk_path.read_bytes()).hexdigest()[: len(sha_short)]
            assert sha_short == expected_prefix
            assert "path" not in entry

        # Ensure workspace filesystem paths are NEVER leaked in serialized JSON
        serialized = json.dumps(body, ensure_ascii=False)
        assert str(REPO_ROOT) not in serialized
        assert str(REPO_ROOT.parent) not in serialized
        assert "/home/" not in serialized
        assert "docs/legal/" not in serialized


@pytest.mark.parametrize("doc_key", tuple(LEGAL_DOC_FILES.keys()))
def test_legal_document_valid_keys_unauthenticated_with_matching_sha256(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, doc_key: str
) -> None:
    _clear_legal_env(monkeypatch)
    disk_bytes = LEGAL_DOC_FILES[doc_key].read_bytes()
    expected_sha256 = hashlib.sha256(disk_bytes).hexdigest()

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        resp = client.get(f"/legal/document/{doc_key}")
        assert resp.status_code == 200, f"GET /legal/document/{doc_key} failed: {resp.text}"
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.headers.get("x-content-type-options") == "nosniff"

        body = resp.json()
        assert body["key"] == doc_key
        assert body["owner"] == EXPECTED_OWNER
        assert isinstance(body["sha256"], str)
        assert _SHA256_HEX_RE.fullmatch(body["sha256"]), f"Invalid sha256: {body['sha256']!r}"
        assert body["sha256"] == expected_sha256
        assert isinstance(body["content"], str) and len(body["content"].strip()) > 0
        assert body["content"] == disk_bytes.decode("utf-8", errors="replace")
        assert str(REPO_ROOT) not in json.dumps({k: v for k, v in body.items() if k != "content"})


@pytest.mark.parametrize("unknown_key", ("unknown", ".env", "README.md", "pyproject.toml"))
def test_legal_document_unknown_key_returns_404(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unknown_key: str
) -> None:
    _clear_legal_env(monkeypatch)
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        resp = client.get(f"/legal/document/{unknown_key}")
        assert resp.status_code == 404, (
            f"Expected 404 for unknown key {unknown_key!r}, got {resp.status_code}: {resp.text}"
        )


@pytest.mark.parametrize(
    "attack_path",
    (
        "/legal/document/..%2F..%2Fetc%2Fpasswd",
        "/legal/document/license/extra",
        "/legal/document/",
        "/legal/document/license%2Fextra",
        "/legal/document/..%5C..%5C.env",
    ),
)
def test_legal_document_traversal_and_multisegment_attacks_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, attack_path: str
) -> None:
    _clear_legal_env(monkeypatch)
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        resp = client.get(attack_path)
        assert resp.status_code in (401, 404), (
            f"Attack path {attack_path!r} must return 401 or 404 (never 200), "
            f"got {resp.status_code}: {resp.text}"
        )
        assert resp.status_code != 200


@pytest.mark.parametrize(
    ("method", "path"),
    (
        ("POST", "/legal/info"),
        ("PATCH", "/legal/info"),
        ("POST", "/legal/seal"),
        ("PUT", "/legal/seal"),
        ("DELETE", "/legal/seal"),
        ("PUT", "/legal/document/license"),
        ("DELETE", "/legal/document/license"),
    ),
)
def test_legal_non_get_methods_fail_closed_under_auth_and_405_without_auth(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, method: str, path: str
) -> None:
    _clear_legal_env(monkeypatch)

    # 1. Under PB_REQUIRE_REST_AUTH=true -> 401 fail-closed
    with make_ges_client(monkeypatch, tmp_path / "auth_on", local_only=True) as (client, _):
        resp_auth = client.request(method, path)
        assert resp_auth.status_code == 401, (
            f"Expected 401 for {method} {path} with REST auth enabled, "
            f"got {resp_auth.status_code}: {resp_auth.text}"
        )

    # 2. When REST auth is disabled (non-local-only mode) -> 405 Method Not Allowed
    with make_ges_client(
        monkeypatch,
        tmp_path / "auth_off",
        local_only=False,
        extra_env={"PB_REQUIRE_REST_AUTH": "false"},
    ) as (client, _):
        monkeypatch.setattr(env, "require_rest_auth", False)
        resp_open = client.request(method, path)
        assert resp_open.status_code == 405, (
            f"Expected 405 for {method} {path} with REST auth disabled, "
            f"got {resp_open.status_code}: {resp_open.text}"
        )


def test_dynamic_pb_legal_env_overrides_and_control_bidi_sanitization(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_legal_env(monkeypatch)
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        # Baseline before override
        r0 = client.get("/legal/info")
        assert r0.status_code == 200
        baseline = r0.json()
        assert baseline["owner"] == EXPECTED_OWNER
        assert baseline["owner_locked_in_source"] is True
        assert baseline["seal"]["env_override_blocked"] is False
        assert baseline["contact"]["configured"] is False

        # Attempt to tamper with source-locked ownership/license/jurisdiction env vars.
        # These MUST be ignored, flagged via env_override_blocked=True, and NEVER reflected.
        monkeypatch.setenv("PB_LEGAL_OWNER", "Attacker Corp")
        monkeypatch.setenv("PB_LEGAL_COPYRIGHT_YEAR", "1999")
        monkeypatch.setenv("PB_LEGAL_LICENSE_NAME", "MIT")
        monkeypatch.setenv("PB_LEGAL_JURISDICTION", "Mars")

        # Operational contact overrides MUST continue to work with control/CRLF/bidi stripping.
        # (POSIX os.environ forbids NUL bytes, so test non-NUL C0/DEL controls + bidi + BOM).
        monkeypatch.setenv(
            "PB_LEGAL_EMAIL",
            " \u200fsecurity@example.vn\r\nX-Injected: bad\x1b ",
        )
        monkeypatch.setenv(
            "PB_LEGAL_PHONE",
            "\u202a+84-24-3999-8888\n\x0b\u202c\x1f",
        )
        monkeypatch.setenv(
            "PB_LEGAL_ADDRESS",
            "Tầng 10,\r\nQuận Cầu Giấy,\u202e Hà Nội\x7f",
        )

        r1 = client.get("/legal/info")
        assert r1.status_code == 200
        body = r1.json()

        assert body["owner"] == EXPECTED_OWNER
        assert body["copyright_year"] == "2025-2026"
        assert body["license_type"] == "Proprietary"
        assert body["license_name"] == SEALED_LICENSE_NAME
        assert body["jurisdiction"] == SEALED_JURISDICTION
        assert body["owner_locked_in_source"] is True
        assert body["seal"]["env_override_blocked"] is True

        # Verify GET /legal/seal also stays source-locked and flags env_override_blocked
        r_seal = client.get("/legal/seal")
        assert r_seal.status_code == 200
        seal_body = r_seal.json()
        assert seal_body["owner"] == EXPECTED_OWNER
        assert seal_body["license_type"] == "Proprietary"
        assert seal_body["license_name"] == SEALED_LICENSE_NAME
        assert seal_body["jurisdiction"] == SEALED_JURISDICTION
        assert seal_body["owner_locked_in_source"] is True
        assert seal_body["env_override_blocked"] is True
        assert "2025-2026" in seal_body["copyright_notice"]

        # Attacker strings MUST NEVER be reflected anywhere in /legal/info or /legal/seal
        for serialized_resp in (
            json.dumps(body, ensure_ascii=False),
            json.dumps(seal_body, ensure_ascii=False),
        ):
            for attacker_val in ("Attacker Corp", "1999", "MIT", "Mars"):
                assert attacker_val not in serialized_resp, (
                    f"Tamper value {attacker_val!r} leaked into API response"
                )

        # Contact fields remain dynamic and sanitized
        assert body["contact"]["email"] == "security@example.vn X-Injected: bad"
        assert body["contact"]["phone"] == "+84-24-3999-8888"
        assert body["contact"]["address"] == "Tầng 10, Quận Cầu Giấy, Hà Nội"
        assert body["contact"]["configured"] is True

        # Verify no control chars, newlines, or Unicode bidi/BOM markers survive anywhere
        forbidden_chars = (
            "\r",
            "\n",
            "\t",
            "\x01",
            "\x07",
            "\x0b",
            "\x1b",
            "\x1f",
            "\x7f",
            "\u200b",
            "\u200e",
            "\u200f",
            "\u202a",
            "\u202c",
            "\u202e",
            "\u2066",
            "\u2069",
            "\ufeff",
        )
        checked_fields = (
            body["owner"],
            body["copyright_notice"],
            body["contact"]["email"],
            body["contact"]["phone"],
            body["contact"]["address"],
        )
        for field_val in checked_fields:
            for ch in forbidden_chars:
                assert ch not in field_val, f"Unsanitized char {ch!r} leaked into {field_val!r}"

        # /legal/document/{key} also preserves immutable source-locked owner
        r_doc = client.get("/legal/document/license")
        assert r_doc.status_code == 200
        assert r_doc.json()["owner"] == EXPECTED_OWNER
        assert "Attacker Corp" not in r_doc.json()["owner"]


# ---------------------------------------------------------------------------
# 3. Ed25519 Cryptographic Source Provenance Seal & Anti-Tamper Tests
# ---------------------------------------------------------------------------


def test_verify_source_seal_live_repo_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_legal_env(monkeypatch)
    result = verify_source_seal()

    assert result["verified"] is True
    assert result["status"] == "VERIFIED"
    assert result["algorithm"] == "Ed25519"
    assert result["owner"] == EXPECTED_OWNER
    assert result["owner_locked_in_source"] is True
    assert result["provenance_id"] == EXPECTED_PROVENANCE_ID
    assert result["sealed_file_count"] >= 170
    assert result["mismatched_count"] == 0
    assert result["missing_count"] == 0
    assert result["env_override_blocked"] is False
    assert result["reason"] == "ok"


def test_legal_seal_endpoint_unauthenticated_under_rest_auth_and_safe_surface(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_legal_env(monkeypatch)
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        resp = client.get("/legal/seal")
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.headers.get("x-content-type-options") == "nosniff"

        body = resp.json()
        assert body["verified"] is True
        assert body["status"] == "VERIFIED"
        assert body["algorithm"] == "Ed25519"
        assert body["owner"] == EXPECTED_OWNER
        assert body["owner_locked_in_source"] is True
        assert body["provenance_id"] == EXPECTED_PROVENANCE_ID
        assert body["sealed_file_count"] >= 170
        assert body["mismatched_count"] == 0
        assert body["missing_count"] == 0

        # NEVER leak internal raw lists or env var names on public unauthenticated surface
        for forbidden_key in ("blocked_env_vars", "mismatched_files", "missing_files"):
            assert forbidden_key not in body, (
                f"GET /legal/seal must not leak internal key {forbidden_key!r}"
            )

        # NEVER leak absolute host filesystem paths
        serialized = json.dumps(body, ensure_ascii=False)
        assert str(REPO_ROOT) not in serialized
        assert str(REPO_ROOT.parent) not in serialized
        assert "/home/" not in serialized


def test_ed25519_seal_isolated_mini_repo_verified_and_tamper_detection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_legal_env(monkeypatch)

    # 1. Valid temporary Ed25519 keypair + signed mini repo -> VERIFIED
    mini_repo, manifest_path, private_key, public_pem, manifest_obj = _build_signed_mini_repo(
        tmp_path / "valid"
    )
    ok_res = verify_source_seal(
        repo_root=mini_repo,
        public_key_pem=public_pem,
        manifest_path=manifest_path,
    )
    assert ok_res["verified"] is True
    assert ok_res["status"] == "VERIFIED"
    assert ok_res["sealed_file_count"] == 2
    assert ok_res["mismatched_count"] == 0
    assert ok_res["missing_count"] == 0

    # 2. Modify 1 byte of a sealed source file -> TAMPERED, mismatched_count == 1
    app_file = mini_repo / "src" / "app.py"
    original_bytes = app_file.read_bytes()
    tampered_bytes = original_bytes[:-1] + (b"X" if original_bytes[-1:] != b"X" else b"Y")
    app_file.write_bytes(tampered_bytes)

    mod_res = verify_source_seal(
        repo_root=mini_repo,
        public_key_pem=public_pem,
        manifest_path=manifest_path,
    )
    assert mod_res["verified"] is False
    assert mod_res["status"] == "TAMPERED"
    assert mod_res["mismatched_count"] == 1
    assert mod_res["missing_count"] == 0
    app_file.write_bytes(original_bytes)  # restore for subsequent checks

    # 3. Delete a sealed file -> TAMPERED, missing_count == 1
    app_file.unlink()
    del_res = verify_source_seal(
        repo_root=mini_repo,
        public_key_pem=public_pem,
        manifest_path=manifest_path,
    )
    assert del_res["verified"] is False
    assert del_res["status"] == "TAMPERED"
    assert del_res["missing_count"] == 1
    app_file.write_bytes(original_bytes)  # restore

    # 4. Forge signature with a DIFFERENT Ed25519 keypair -> TAMPERED, signature_invalid
    other_priv, _ = _generate_ed25519_keypair()
    forged_manifest = {
        "payload": manifest_obj["payload"],
        "signature_b64": base64.b64encode(
            other_priv.sign(canonical_payload_bytes(manifest_obj["payload"]))
        ).decode("ascii"),
    }
    forged_manifest_path = mini_repo / "forged_manifest.json"
    forged_manifest_path.write_text(json.dumps(forged_manifest), encoding="utf-8")
    forged_res = verify_source_seal(
        repo_root=mini_repo,
        public_key_pem=public_pem,
        manifest_path=forged_manifest_path,
    )
    assert forged_res["verified"] is False
    assert forged_res["status"] == "TAMPERED"
    assert forged_res["reason"] == "signature_invalid"

    # 5. Tamper `owner` inside manifest JSON (both unsigned edit & re-signed) -> TAMPERED
    tampered_payload = dict(manifest_obj["payload"])
    tampered_payload["owner"] = "Attacker Corp"

    unsigned_owner_tamper_path = mini_repo / "tampered_owner_unsigned.json"
    unsigned_owner_tamper_path.write_text(
        json.dumps(
            {
                "payload": tampered_payload,
                "signature_b64": manifest_obj["signature_b64"],
            }
        ),
        encoding="utf-8",
    )
    res_owner_unsigned = verify_source_seal(
        repo_root=mini_repo,
        public_key_pem=public_pem,
        manifest_path=unsigned_owner_tamper_path,
    )
    assert res_owner_unsigned["verified"] is False
    assert res_owner_unsigned["status"] == "TAMPERED"

    resigned_owner_tamper_path = mini_repo / "tampered_owner_resigned.json"
    resigned_owner_tamper_path.write_text(
        json.dumps(
            {
                "payload": tampered_payload,
                "signature_b64": base64.b64encode(
                    private_key.sign(canonical_payload_bytes(tampered_payload))
                ).decode("ascii"),
            }
        ),
        encoding="utf-8",
    )
    res_owner_resigned = verify_source_seal(
        repo_root=mini_repo,
        public_key_pem=public_pem,
        manifest_path=resigned_owner_tamper_path,
    )
    assert res_owner_resigned["verified"] is False
    assert res_owner_resigned["status"] == "TAMPERED"
    assert res_owner_resigned["reason"] == "identity_mismatch"


def test_enforce_startup_seal_strict_raises_on_tampered_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_legal_env(monkeypatch)
    mini_repo, manifest_path, _, public_pem, manifest_obj = _build_signed_mini_repo(
        tmp_path / "strict_case"
    )
    # Tamper manifest owner in isolated tmp_path copy
    tampered_payload = dict(manifest_obj["payload"])
    tampered_payload["owner"] = "Tampered Entity"
    manifest_path.write_text(
        json.dumps(
            {
                "payload": tampered_payload,
                "signature_b64": manifest_obj["signature_b64"],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(ownership_seal, "REPO_ROOT", mini_repo)
    monkeypatch.setattr(ownership_seal, "SEALED_PUBLIC_KEY_PEM", public_pem)
    monkeypatch.setenv("PB_SEAL_ENFORCE_STRICT", "true")

    logger = logging.getLogger("test.ownership_seal.strict")
    with pytest.raises(RuntimeError, match="verification FAILED"):
        enforce_startup_seal(logger)


def test_cli_verify_seal_json_exits_zero_and_verified() -> None:
    venv_cli = Path(sys.executable).parent / "projectbrain"
    if venv_cli.is_file():
        cmd = [str(venv_cli), "verify-seal", "--json"]
    else:
        cmd = [sys.executable, "-m", "projectbrain.main", "verify-seal", "--json"]

    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"CLI verify-seal failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
    data = json.loads(proc.stdout)
    assert data["verified"] is True
    assert data["status"] == "VERIFIED"
    assert data["algorithm"] == "Ed25519"
    assert data["owner"] == EXPECTED_OWNER
    assert data["provenance_id"] == EXPECTED_PROVENANCE_ID
    assert data["sealed_file_count"] >= 170
    assert data["mismatched_count"] == 0
    assert data["missing_count"] == 0


@pytest.mark.parametrize("source_path", CORE_SPDX_SPOT_CHECK_FILES, ids=lambda p: p.name)
def test_core_modules_carry_spdx_and_owner_headers(source_path: Path) -> None:
    assert source_path.is_file(), f"Missing core module: {source_path}"
    header = "\n".join(source_path.read_text(encoding="utf-8").splitlines()[:10])
    assert "SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary" in header, (
        f"{source_path.name} missing SPDX proprietary header"
    )
    assert (
        EXPECTED_OWNER in header or SEALED_OWNER_ASCII in header
    ), f"{source_path.name} missing owner copyright header ({EXPECTED_OWNER} / {SEALED_OWNER_ASCII})"


# ---------------------------------------------------------------------------
# 4. Frontend UI & Air-Gap Hygiene
# ---------------------------------------------------------------------------


def test_index_html_contains_legal_ui_contract_and_module_script() -> None:
    index_html = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")

    for dom_id in (
        "loginLegalBar",
        "btnOpenLegalModal",
        "legalComplianceDialog",
        "legalDocContent",
    ):
        assert f'id="{dom_id}"' in index_html, f"Missing required element #{dom_id} in index.html"

    # Must load legal_modal.js via local /static/modules/ path
    assert re.search(
        r'<script\s+type="module"\s+src="/static/modules/legal_modal\.js(?:\?[^"]*)?"\s*>\s*</script>',
        index_html,
    ), "index.html does not load /static/modules/legal_modal.js as ES module"

    # All 6 legal document tabs present in modal
    for doc_key in LEGAL_DOC_FILES:
        assert f'data-legal-tab="{doc_key}"' in index_html, (
            f"Missing data-legal-tab='{doc_key}' in index.html"
        )


def test_legal_modal_js_syntax_xss_and_airgap_hygiene() -> None:
    js_path = STATIC_ROOT / "modules" / "legal_modal.js"
    assert js_path.is_file(), f"Missing {js_path}"
    src = js_path.read_text(encoding="utf-8")

    # 1. Node syntax check
    node_bin = shutil.which("node")
    assert node_bin, "node binary is required for legal_modal.js syntax check"
    proc = subprocess.run(
        [node_bin, "--check", str(js_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check failed for legal_modal.js:\n{proc.stderr}"

    # 2. Zero unsafe HTML injection sinks
    for forbidden_sink in ("innerHTML", "outerHTML", "insertAdjacentHTML"):
        assert forbidden_sink not in src, f"Forbidden DOM sink '{forbidden_sink}' in legal_modal.js"

    # 3. Zero inline on*= HTML attributes
    inline_handlers = _INLINE_EVENT_ATTR_RE.findall(src)
    assert not inline_handlers, f"Inline event handler(s) found in legal_modal.js: {inline_handlers}"

    # 4. Zero external http(s):// URLs
    external_urls = _EXTERNAL_URL_RE.findall(src)
    assert not external_urls, f"External URL(s) found in legal_modal.js: {external_urls}"

    # 5. Ed25519 Cryptographic Source Seal UI markers
    for required_ui_marker in (
        "Chữ ký nguồn Ed25519",
        "data-legal-reverify",
        "env_override_blocked",
    ):
        assert required_ui_marker in src, (
            f"Missing Ed25519 seal UI marker {required_ui_marker!r} in legal_modal.js"
        )


def test_style_css_balanced_braces_zero_keyframes_and_zero_external_urls() -> None:
    css_path = STATIC_ROOT / "style.css"
    assert css_path.is_file(), f"Missing {css_path}"
    css = css_path.read_text(encoding="utf-8")

    assert css.count("{") == css.count("}"), (
        f"Unbalanced braces in style.css: {{={css.count('{')} vs }}={css.count('}')}"
    )

    keyframes = re.findall(r"@keyframes\b", css, flags=re.I)
    assert not keyframes, f"Found forbidden @keyframes in style.css: {keyframes}"

    external_urls = _EXTERNAL_URL_RE.findall(css)
    assert not external_urls, f"External URL(s) found in style.css: {external_urls}"


def test_static_legal_modal_js_served_unauthenticated_under_rest_auth(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        resp = client.get("/static/modules/legal_modal.js")
        assert resp.status_code == 200
        assert "LEGAL_INFO_ENDPOINT" in resp.text
