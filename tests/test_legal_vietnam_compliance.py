"""Comprehensive test suite for Legal, Proprietary License, Vietnam Security/Data
Compliance, Rule-1 Auth Boundary, and Frontend Air-Gap UI invariants.

Covers:
1. Legal & compliance document integrity (`LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`,
   `SECURITY.md`, `docs/legal/VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md`,
   `docs/legal/LIABILITY_AND_CIRCULATION_TERMS.md`, `pyproject.toml`, `.env.example`,
   `.env.prod.example`).
2. Backend `/legal/info` and `/legal/document/{doc_key}` API contracts, SHA-256
   verification, Rule-1 auth boundary (`PB_REQUIRE_REST_AUTH=true` vs `false`),
   path-traversal / multi-segment rejection, non-GET fail-closed behavior, and
   live `PB_LEGAL_*` environment overrides with control/newline/bidi stripping.
3. Frontend UI (`index.html`, `legal_modal.js`, `style.css`) DOM contract,
   `node --check` syntax verification, XSS safety, and air-gap hygiene.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Dict, Tuple

import pytest

from ges_helpers import make_ges_client
from projectbrain.core.config import env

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
EXPECTED_VN_LAWS: Tuple[str, ...] = (
    "86/2015/QH13",
    "85/2016/NĐ-CP",
    "24/2018/QH14",
    "53/2022/NĐ-CP",
    "91/2025/QH15",
    "71/2025/QH15",
)
REQUIRED_LEGAL_ENV_KEYS: Tuple[str, ...] = (
    "PB_LEGAL_OWNER",
    "PB_LEGAL_EMAIL",
    "PB_LEGAL_PHONE",
    "PB_LEGAL_ADDRESS",
)
ALL_LEGAL_ENV_KEYS: Tuple[str, ...] = (
    "PB_LEGAL_OWNER",
    "PB_LEGAL_COPYRIGHT_YEAR",
    "PB_LEGAL_LICENSE_NAME",
    "PB_LEGAL_EMAIL",
    "PB_LEGAL_PHONE",
    "PB_LEGAL_ADDRESS",
    "PB_LEGAL_JURISDICTION",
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

    for var_name in REQUIRED_LEGAL_ENV_KEYS:
        assert re.search(rf"(?m)^#?\s*{re.escape(var_name)}\s*=", text), (
            f"{env_filename} missing {var_name}"
        )
    assert EXPECTED_OWNER in text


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
        ("PUT", "/legal/document/license"),
        ("DELETE", "/legal/document/license"),
        ("PATCH", "/legal/info"),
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
        assert r0.json()["owner"] == EXPECTED_OWNER
        assert r0.json()["contact"]["configured"] is False

        # Apply live overrides containing control chars, CRLF newlines, and Unicode bidi spoofing
        # (POSIX os.environ forbids NUL bytes, so test non-NUL C0/DEL controls + bidi + BOM).
        monkeypatch.setenv(
            "PB_LEGAL_OWNER",
            "\ufeff\u202eCONG TY ABC\x01\r\n\t\u2066VIET NAM\u2069\x07",
        )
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

        assert body["owner"] == "CONG TY ABC VIET NAM"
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

        # Live override also reflects immediately in /legal/document/{key}
        r_doc = client.get("/legal/document/license")
        assert r_doc.status_code == 200
        assert r_doc.json()["owner"] == "CONG TY ABC VIET NAM"


# ---------------------------------------------------------------------------
# 3. Frontend UI & Air-Gap Hygiene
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
