"""Phase 3 Air-Gap, Strict CSP, RBAC & Workflow Studio API Tests (P3-07 / INV-WF-12).

Verifies all Phase 3 air-gap, Content-Security-Policy, static-asset integrity,
Workflow Studio versioning/template-cloning, and role-based access control
guarantees:

1. **Static Zero-CDN & Zero-Inline-Script Audit**:
   - Scans ``index.html``, ``api.py``, ``modules/workflow_studio.js``,
     ``modules/workflow_canvas.js``, ``modules/workflow_inspector.js``,
     ``modules/workflow_studio.css``, ``modules/theme_boot.js``,
     ``vendor/airgap-icons.css``, and ``vendor/vis-network.min.js`` to assert:
     - Zero occurrences of ``unpkg.com``, ``fonts.googleapis.com``,
       ``fonts.gstatic.com``, ``cdnjs.cloudflare.com``, ``cdn.jsdelivr.net``.
     - Zero inline ``<script>`` bodies and zero inline ``on*=`` event handler
       attributes (``onclick=``, ``onchange=``, ``onerror=``, etc.) in ``index.html``.
     - All ``<script>`` and stylesheet ``<link>`` tags in ``index.html`` reference
       local ``/static/...`` paths only.
     - Zero ``EventSource``, zero ``?token=``/``&token=``/``access_token=``/``api_key=``,
       zero raw ``navigator.clipboard.writeText``, zero ``eval(`` or ``new Function(``
       in ``workflow_studio.js``, ``workflow_canvas.js``, ``workflow_inspector.js``.
     - ``workflow_studio.js`` loads artifacts via authenticated ``fetch`` +
       ``URL.createObjectURL`` (with ``URL.revokeObjectURL`` cleanup) and streams
       SSE via ``fetch`` + ``ReadableStream`` (``getReader`` + ``Last-Event-ID``),
       never via tokenized ``<img src>`` or ``EventSource``.
2. **Strict Zero-CDN CSP Header & Local Static Asset Tests**
   (both ``PB_SERVER_MODE=dedicated_project`` and ``PB_SERVER_MODE=standard``):
   - ``GET /app/workflows``, ``GET /app/graph/explorer``, ``GET /health`` return
     ``200 OK`` with strict zero-CDN CSP (``default-src 'self'``,
     ``script-src 'self'`` without ``'unsafe-inline'`` or ``'unsafe-eval'``,
     ``img-src 'self' data: blob:``, ``font-src 'self' data:``,
     ``connect-src 'self' ws: wss:``, ``frame-ancestors 'none'``,
     ``object-src 'none'``).
   - All Phase 3 static assets under ``/static/modules/*`` and ``/static/vendor/*``
     serve ``200 OK`` with non-empty payloads.
3. **Workflow Studio API Tests (Capabilities, Template Clone, Immutable Versions,
   Rollback-by-Republish, RBAC)**:
   - ``qc`` and ``ba`` can list capabilities & built-in templates
     (``GET /workflows/capabilities``), clone the built-in Web AE template
     (``POST /workflows/templates/tpl_web_ae_extract_to_hub/clone``), publish v2
     (``PUT /workflows/{id}``), verify v1 & v2 remain immutable via
     ``GET /workflows/{id}/versions``, and rollback by republishing v1 as v3.
   - ``dev_fe``, ``developer``, ``auditor``, and ``client`` receive ``403`` on
     ``POST /workflows``, ``POST /workflows/templates/.../clone``,
     ``PUT /workflows/{id}``, and ``POST /workflows/{id}/runs``.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.db import db
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.workflows import builtin_nodes
from projectbrain.workflows.client_registry import get_client_hub
from projectbrain.workflows.dag_engine import get_workflow_engine

from tests.ges_helpers import (
    login_session,
    make_ges_env,
    rotate_admin_token,
    seed_account,
)

# ---------------------------------------------------------------------------
# Paths & Constants
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = REPO_ROOT / "src" / "projectbrain" / "server"
STATIC_DIR = SERVER_DIR / "static"
MODULES_DIR = STATIC_DIR / "modules"
VENDOR_DIR = STATIC_DIR / "vendor"
DEFAULT_ROLES_SEED_PATH = (
    REPO_ROOT / "src" / "projectbrain" / "gateway" / "default_roles_seed.json"
)

TEST_SIGNING_KEY = "wf-studio-airgap-signing-key-0123456789abcdef0123456789abcdef"
BUILTIN_WEB_AE_TEMPLATE_ID = "tpl_web_ae_extract_to_hub"

FORBIDDEN_CDN_DOMAINS: Tuple[str, ...] = (
    "unpkg.com",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "cdnjs.cloudflare.com",
    "cdn.jsdelivr.net",
)

STATIC_AUDIT_FILES: Tuple[Path, ...] = (
    SERVER_DIR / "api.py",
    STATIC_DIR / "index.html",
    MODULES_DIR / "workflow_studio.js",
    MODULES_DIR / "workflow_canvas.js",
    MODULES_DIR / "workflow_inspector.js",
    MODULES_DIR / "workflow_studio.css",
    MODULES_DIR / "theme_boot.js",
    VENDOR_DIR / "airgap-icons.css",
    VENDOR_DIR / "vis-network.min.js",
)

WORKFLOW_JS_MODULES: Tuple[Path, ...] = (
    MODULES_DIR / "workflow_studio.js",
    MODULES_DIR / "workflow_canvas.js",
    MODULES_DIR / "workflow_inspector.js",
)

REQUIRED_STATIC_ASSET_URLS: Tuple[str, ...] = (
    "/static/modules/workflow_studio.js",
    "/static/modules/workflow_canvas.js",
    "/static/modules/workflow_inspector.js",
    "/static/modules/workflow_studio.css",
    "/static/modules/theme_boot.js",
    "/static/vendor/airgap-icons.css",
    "/static/vendor/vis-network.min.js",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _auth(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _parse_csp(header_value: str) -> Dict[str, List[str]]:
    directives: Dict[str, List[str]] = {}
    for raw_part in (header_value or "").split(";"):
        part = raw_part.strip()
        if not part:
            continue
        tokens = part.split()
        directives[tokens[0].lower()] = tokens[1:]
    return directives


def _strip_js_comments(source: str) -> str:
    """Strip /* ... */ block comments and // full-line comments for runtime checks."""
    no_block = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", no_block)


def _seed_catalog_role(
    username: str,
    role_id: str,
    allowed_projects: str = "proj_a",
    password: str = "Password!1234",
) -> Dict[str, Any]:
    """Seed a dynamic role-catalog preset (e.g. ``dev_fe``) from default_roles_seed.json."""
    auth_routes.ensure_auth_schema()
    catalog = json.loads(DEFAULT_ROLES_SEED_PATH.read_text(encoding="utf-8"))
    matched = next(r for r in catalog["roles"] if r["role_id"] == role_id)
    now = int(time.time())
    token = f"pb_tok_{secrets.token_hex(12)}"
    pw_hash = auth_routes._hash_password(password)
    primary_proj = (
        allowed_projects.split(",")[0].strip()
        if allowed_projects not in ("*", "__none__")
        else None
    )
    db.execute(
        """
        INSERT INTO mcp_accounts (
            username, token, role, allowed_tools, allowed_projects,
            email, display_name, password_hash, status,
            failed_login_count, locked_until,
            managed_by, role_preset, primary_project_id,
            disabled_at, disabled_by, disabled_reason,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 'active', 0, 0, 'admin', ?, ?, NULL, NULL, NULL, ?, ?)
        """,
        (
            username,
            token,
            matched["base_role"],
            matched["allowed_tools"],
            allowed_projects,
            username,
            pw_hash,
            role_id,
            primary_proj,
            now,
            now,
        ),
    )
    caps = list(matched["capabilities"])
    db.execute(
        """
        INSERT INTO account_persona_profiles (
            username, primary_persona, allowed_personas_json,
            capabilities_json, default_route, ui_preferences_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, '{}', ?)
        """,
        (
            username,
            role_id,
            json.dumps([role_id]),
            json.dumps(caps),
            matched["default_route"],
            now,
        ),
    )
    db.execute(
        """
        INSERT INTO user_llm_policies (
            username, llm_enabled, allowed_models_json,
            rpm_limit, tpm_limit, daily_token_limit,
            max_concurrent_requests, notes, updated_by, created_at, updated_at
        ) VALUES (?, 1, NULL, 40, 80000, 500000, 2, NULL, 'admin', ?, ?)
        """,
        (username, now, now),
    )
    db.commit()
    return {
        "username": username,
        "password": password,
        "token": token,
        "role": matched["base_role"],
        "role_preset": role_id,
        "capabilities": caps,
        "allowed_projects": allowed_projects,
    }


def _make_simple_server_dag(summary_prefix: str = "Studio Run") -> Dict[str, Any]:
    return {
        "nodes": [
            {"node_id": "start", "node_type": "trigger", "label": "Manual Trigger"},
            {
                "node_id": "summarize",
                "node_type": "ai_kb",
                "capability_id": "server.ai.summarize",
                "label": f"{summary_prefix} Summarize",
                "input": {
                    "content": "{{trigger.input.text}}",
                    "output_format": "markdown",
                },
            },
            {"node_id": "done", "node_type": "sink", "label": "Done"},
        ],
        "edges": [
            {"from": "start", "to": "summarize"},
            {"from": "summarize", "to": "done"},
        ],
    }


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def csp_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Dict[str, Any]]:
    """Lightweight isolated FastAPI TestClient for read-only CSP & static asset checks."""
    env_info = make_ges_env(
        monkeypatch,
        tmp_path,
        extra_env={
            "PB_WF_LEASE_SIGNING_KEY": TEST_SIGNING_KEY,
            "PB_SERVER_MODE": "standard",
        },
    )
    app = create_app()
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        yield {
            **env_info,
            "app": app,
            "client": client,
            "monkeypatch": monkeypatch,
        }


@pytest.fixture()
def studio_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Dict[str, Any]]:
    """Isolated FastAPI TestClient + SQLite Master DB with on-demand persona session login."""
    artifacts_root = tmp_path / "wf_artifacts"
    env_info = make_ges_env(
        monkeypatch,
        tmp_path,
        extra_env={
            "PB_WF_LEASE_SIGNING_KEY": TEST_SIGNING_KEY,
            "PB_WF_ARTIFACTS_ROOT": str(artifacts_root),
            "PB_WF_ALLOWED_CLIENT_CIDRS": "127.0.0.1/32,192.168.80.0/24",
            "PB_WF_REQUIRE_TWO_PERSON_APPROVAL": "false",
            "PB_SERVER_MODE": "standard",
        },
    )
    monkeypatch.setattr(
        builtin_nodes,
        "get_effective_ai_settings",
        lambda: {"provider": "local_rag"},
    )
    get_client_hub().reset()
    get_workflow_engine().reset()

    seed_account("admin", role_preset="admin", allowed_projects="*")
    app = create_app()
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)

        seeded_tokens: Dict[str, str] = {"admin": admin_tok}

        def get_token(persona: str) -> str:
            if persona in seeded_tokens:
                return seeded_tokens[persona]
            username = f"{persona}_user"
            if persona == "dev_fe":
                _seed_catalog_role(username, role_id="dev_fe", allowed_projects="proj_a")
            else:
                seed_account(username, role_preset=persona, allowed_projects="proj_a")
            tok = login_session(client, username)
            seeded_tokens[persona] = tok
            return tok

        try:
            yield {
                **env_info,
                "app": app,
                "client": client,
                "get_token": get_token,
                "monkeypatch": monkeypatch,
            }
        finally:
            get_workflow_engine().reset()
            get_client_hub().reset()


# ===========================================================================
# 1. Static Zero-CDN & Zero-Inline-Script Audit (INV-WF-12)
# ===========================================================================


class TestStaticAirgapAndZeroInlineAudit:
    """Static guarantees across index.html, api.py, workflow_*, theme_boot, and vendor assets."""

    @pytest.mark.parametrize("target_file", STATIC_AUDIT_FILES, ids=lambda p: p.name)
    def test_zero_cdn_domains_in_airgap_files(self, target_file: Path) -> None:
        assert target_file.is_file(), f"Expected air-gap asset missing: {target_file}"
        content = target_file.read_text(encoding="utf-8", errors="replace")
        assert len(content.strip()) > 0, f"Asset is empty: {target_file}"

        lower = content.lower()
        hits = [domain for domain in FORBIDDEN_CDN_DOMAINS if domain in lower]
        assert hits == [], (
            f"Forbidden external CDN domain(s) {hits} found in {target_file.relative_to(REPO_ROOT)}"
        )

    def test_index_html_zero_inline_scripts_and_local_tags_only(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

        # 1. Every <script> tag must reference a local /static/ src and have an empty body.
        script_tags = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, flags=re.S | re.I)
        assert len(script_tags) >= 1, "index.html must load local scripts"
        for attrs, body in script_tags:
            assert body.strip() == "", (
                f"Inline <script> body forbidden by strict CSP (INV-WF-12): "
                f"attrs={attrs!r}, body={body.strip()[:120]!r}"
            )
            src_match = re.search(r"""\bsrc\s*=\s*["']([^"']+)["']""", attrs, flags=re.I)
            assert src_match is not None, f"<script> missing src attribute: {attrs!r}"
            src = src_match.group(1).strip()
            assert src.startswith("/static/"), (
                f"<script src> must be local /static/ path, got {src!r}"
            )
            assert not re.match(r"^(?:https?:)?//", src, flags=re.I)

        # 2. Every <link> tag must be local (/static/...) or inline data: URI (favicon).
        link_tags = re.findall(r"<link\b([^>]*)>", html, flags=re.S | re.I)
        assert len(link_tags) >= 4, "index.html must include local CSS stylesheets"
        for attrs in link_tags:
            href_match = re.search(r"""\bhref\s*=\s*["']([^"']+)["']""", attrs, flags=re.I)
            if href_match is None:
                continue
            href = href_match.group(1).strip()
            assert href.startswith(("/static/", "data:")), (
                f"<link href> must be local /static/ or data: URI, got {href!r}"
            )

        # 3. Verify Phase 3 air-gap assets are wired into index.html.
        assert "/static/modules/theme_boot.js" in html
        assert "/static/vendor/airgap-icons.css" in html
        assert "/static/modules/workflow_studio.css" in html
        assert "/static/vendor/vis-network.min.js" in html

    def test_index_html_zero_inline_event_handlers(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

        # Explicitly check onclick=, onchange=, onerror= and all standard HTML inline handlers.
        explicit_hits = re.findall(
            r"""\s(onclick|onchange|onerror)\s*=""", html, flags=re.I
        )
        assert explicit_hits == [], (
            f"Forbidden inline handler attribute(s) in index.html: {explicit_hits}"
        )

        # Broader audit across all DOM inline on*= attributes on HTML tags.
        tag_bodies = re.findall(r"<[a-zA-Z][^>]*>", html, flags=re.S)
        broad_hits: List[str] = []
        for tag in tag_bodies:
            for attr in re.findall(
                r"""\s(on(?:click|dblclick|change|input|error|load|submit|reset|focus|blur|keydown|keyup|keypress|mousedown|mouseup|mouseover|mouseout|mouseenter|mouseleave|contextmenu|drag\w*|drop))\s*=""",
                tag,
                flags=re.I,
            ):
                broad_hits.append(f"{attr} in {tag[:100]}")
        assert broad_hits == [], f"Inline event handler attributes found in index.html: {broad_hits}"

    def test_airgap_icons_css_has_zero_external_urls(self) -> None:
        css = (VENDOR_DIR / "airgap-icons.css").read_text(encoding="utf-8")
        # Parse CSS url("..."), url('...'), and unquoted url(...) safely when SVG data URIs
        # contain nested single quotes inside double-quoted url("data:image/svg+xml,...").
        url_refs = [
            (m.group(1) or m.group(2) or m.group(3) or "").strip()
            for m in re.finditer(
                r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)'"\s]+))\s*\)""",
                css,
                flags=re.I,
            )
        ]
        assert len(url_refs) > 0, "airgap-icons.css should define offline icon data URIs"
        external_refs = [
            ref for ref in url_refs
            if re.match(r"^(?:https?:)?//", ref, flags=re.I)
        ]
        assert external_refs == [], f"External url() found in airgap-icons.css: {external_refs}"
        assert all(ref.startswith(("data:image/svg+xml", "/static/", "./", "../")) for ref in url_refs)

    def test_vis_network_vendor_has_no_runtime_cdn_fetches(self) -> None:
        raw = (VENDOR_DIR / "vis-network.min.js").read_text(encoding="utf-8", errors="replace")
        code_only = _strip_js_comments(raw)
        lower = code_only.lower()
        for domain in FORBIDDEN_CDN_DOMAINS:
            assert domain not in lower, f"CDN domain {domain} found in vis-network.min.js"
        # Ensure it does not issue runtime fetch/XHR calls to external URLs.
        ext_fetches = re.findall(
            r"""(?:fetch|XMLHttpRequest)\s*\([^)]*https?://""", code_only, flags=re.I
        )
        assert ext_fetches == [], f"Unexpected external fetch in vis-network.min.js: {ext_fetches}"

    @pytest.mark.parametrize("js_file", WORKFLOW_JS_MODULES, ids=lambda p: p.name)
    def test_workflow_js_modules_forbidden_runtime_primitives(self, js_file: Path) -> None:
        source = js_file.read_text(encoding="utf-8")
        forbidden_patterns: List[Tuple[str, str]] = [
            (r"\bEventSource\b", "EventSource (must use fetch + ReadableStream SSE)"),
            (r"\?token=", "?token= query-string token leak (INV-WF-12)"),
            (r"&token=", "&token= query-string token leak (INV-WF-12)"),
            (r"[?&]access_token=", "access_token= query-string token leak"),
            (r"[?&]api_key=", "api_key= query-string token leak"),
            (
                r"navigator\.clipboard\.writeText",
                "raw navigator.clipboard.writeText (fails on HTTP LAN; use PBWorkbench.copyText)",
            ),
            (r"\beval\s*\(", "eval() forbidden by strict CSP & INV-WF-10"),
            (r"\bnew\s+Function\s*\(", "new Function() forbidden by strict CSP"),
        ]
        for pattern, description in forbidden_patterns:
            matches = re.findall(pattern, source)
            assert matches == [], (
                f"{js_file.name} violated INV-WF-12: found {description} ({matches[:3]})"
            )

    def test_workflow_studio_loads_artifacts_via_authenticated_blob_url_and_fetch_sse(self) -> None:
        studio_js = (MODULES_DIR / "workflow_studio.js").read_text(encoding="utf-8")

        # 1. Artifacts fetched via authenticated API call -> Blob -> URL.createObjectURL + cleanup.
        assert "URL.createObjectURL(" in studio_js, (
            "workflow_studio.js must render/download artifacts via URL.createObjectURL(blob)"
        )
        assert "URL.revokeObjectURL(" in studio_js, (
            "workflow_studio.js must revoke blob object URLs to prevent memory leaks"
        )
        assert "/workflows/artifacts/" in studio_js
        assert "PBWorkbench.apiFetch(" in studio_js

        # Never embed <img src="/workflows/artifacts/..."> or tokenized <img src="...?token=...">
        bad_img_tags = re.findall(
            r"""<img\b[^>]*\bsrc\s*=\s*['"][^'"]*(?:/workflows/artifacts|[?&]token=)""",
            studio_js,
            flags=re.I,
        )
        assert bad_img_tags == [], (
            f"workflow_studio.js must never use direct/tokenized <img src>: {bad_img_tags}"
        )

        # 2. Live run SSE stream uses fetch + ReadableStream reader + Last-Event-ID.
        assert "getReader()" in studio_js, (
            "workflow_studio.js must stream SSE via fetch + ReadableStream.getReader()"
        )
        assert "Last-Event-ID" in studio_js, (
            "workflow_studio.js must support Last-Event-ID reconnect resume"
        )


# ===========================================================================
# 2. Strict Zero-CDN CSP Header & Local Static Asset Serving Tests
# ===========================================================================


class TestStrictZeroCdnCspAndStaticAssets:
    """Strict CSP verification across dedicated_project & standard server modes."""

    @pytest.mark.parametrize("server_mode", ["dedicated_project", "standard"])
    @pytest.mark.parametrize("route", ["/app/workflows", "/app/graph/explorer", "/health"])
    def test_strict_zero_cdn_csp_headers(
        self,
        csp_ctx: Dict[str, Any],
        server_mode: str,
        route: str,
    ) -> None:
        mp = csp_ctx["monkeypatch"]
        client: TestClient = csp_ctx["client"]
        mp.setenv("PB_SERVER_MODE", server_mode)

        resp = client.get(route)
        assert resp.status_code == 200, f"{route} failed in mode={server_mode}: {resp.text}"

        csp_raw = resp.headers.get("content-security-policy") or ""
        assert csp_raw, f"Missing Content-Security-Policy header on {route} (mode={server_mode})"

        # Zero CDN hostnames permitted in CSP header itself.
        csp_lower = csp_raw.lower()
        for domain in FORBIDDEN_CDN_DOMAINS:
            assert domain not in csp_lower, (
                f"CDN domain {domain!r} leaked into CSP on {route}: {csp_raw}"
            )

        directives = _parse_csp(csp_raw)
        assert directives.get("default-src") == ["'self'"], f"Bad default-src: {csp_raw}"

        script_src = directives.get("script-src") or []
        assert "'self'" in script_src, f"script-src missing 'self': {csp_raw}"
        assert "'unsafe-inline'" not in script_src, (
            f"script-src MUST NOT allow 'unsafe-inline' (mode={server_mode}): {csp_raw}"
        )
        assert "'unsafe-eval'" not in script_src, (
            f"script-src MUST NOT allow 'unsafe-eval' (mode={server_mode}): {csp_raw}"
        )
        assert script_src == ["'self'"], f"Unexpected extra script-src tokens: {script_src}"

        img_src = directives.get("img-src") or []
        assert {"'self'", "data:", "blob:"}.issubset(set(img_src)), (
            f"img-src must include 'self' data: blob:, got {img_src}"
        )

        font_src = directives.get("font-src") or []
        assert {"'self'", "data:"}.issubset(set(font_src)), (
            f"font-src must include 'self' data:, got {font_src}"
        )

        connect_src = directives.get("connect-src") or []
        assert {"'self'", "ws:", "wss:"}.issubset(set(connect_src)), (
            f"connect-src must include 'self' ws: wss:, got {connect_src}"
        )

        assert directives.get("frame-ancestors") == ["'none'"], (
            f"frame-ancestors must be 'none', got {directives.get('frame-ancestors')}"
        )
        assert directives.get("object-src") == ["'none'"], (
            f"object-src must be 'none', got {directives.get('object-src')}"
        )
        assert directives.get("base-uri") == ["'self'"], (
            f"base-uri must be 'self', got {directives.get('base-uri')}"
        )

        # Companion hardening headers.
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("x-frame-options") == "DENY"

    def test_app_workflows_spa_html_serves_airgap_assets(self, csp_ctx: Dict[str, Any]) -> None:
        client: TestClient = csp_ctx["client"]
        resp = client.get("/app/workflows")
        assert resp.status_code == 200
        body = resp.text
        assert "/static/modules/theme_boot.js" in body
        assert "/static/vendor/airgap-icons.css" in body
        assert "/static/modules/workflow_studio.css" in body
        assert "/static/vendor/vis-network.min.js" in body
        for domain in FORBIDDEN_CDN_DOMAINS:
            assert domain not in body.lower()

    @pytest.mark.parametrize("asset_url", REQUIRED_STATIC_ASSET_URLS)
    def test_all_phase3_static_assets_serve_200_ok(
        self,
        csp_ctx: Dict[str, Any],
        asset_url: str,
    ) -> None:
        client: TestClient = csp_ctx["client"]
        resp = client.get(asset_url)
        assert resp.status_code == 200, f"Static asset {asset_url} returned {resp.status_code}"
        assert len(resp.content) > 100, f"Static asset {asset_url} unexpectedly tiny"
        ctype = (resp.headers.get("content-type") or "").lower()
        if asset_url.endswith(".js"):
            assert "javascript" in ctype or "ecmascript" in ctype, (
                f"Expected JS content-type for {asset_url}, got {ctype!r}"
            )
        elif asset_url.endswith(".css"):
            assert "text/css" in ctype, f"Expected text/css for {asset_url}, got {ctype!r}"


# ===========================================================================
# 3. Workflow Studio API Tests (Capabilities, Clone, Immutable Versions, RBAC)
# ===========================================================================


class TestWorkflowStudioApiAndRbac:
    """Studio capabilities, template clone, immutable versions, rollback-by-republish & RBAC."""

    @pytest.mark.parametrize("persona", ["qc", "ba"])
    def test_qc_and_ba_studio_lifecycle_capabilities_clone_immutable_versions_and_rollback(
        self,
        studio_ctx: Dict[str, Any],
        persona: str,
    ) -> None:
        client: TestClient = studio_ctx["client"]
        headers = _auth(studio_ctx["get_token"](persona))

        # 1. List capabilities & built-in templates for proj_a.
        cap_resp = client.get(
            "/workflows/capabilities",
            params={"project_id": "proj_a"},
            headers=headers,
        )
        assert cap_resp.status_code == 200, cap_resp.text
        cap_body = cap_resp.json()
        assert cap_body["project_id"] == "proj_a"
        assert isinstance(cap_body.get("capabilities"), list)
        assert len(cap_body["capabilities"]) >= 5
        cap_ids = {c.get("capability_id") for c in cap_body["capabilities"]}
        assert "server.ai.summarize" in cap_ids
        assert "gate.human_approval" in cap_ids

        templates = cap_body.get("templates") or []
        tpl_ids = {t.get("template_id") for t in templates}
        assert BUILTIN_WEB_AE_TEMPLATE_ID in tpl_ids, (
            f"Built-in Web AE template missing from capabilities templates: {tpl_ids}"
        )

        # 2. Clone built-in Web AE template into proj_a -> v1.
        clone_resp = client.post(
            f"/workflows/templates/{BUILTIN_WEB_AE_TEMPLATE_ID}/clone",
            headers=headers,
            json={
                "project_id": "proj_a",
                "name": f"{persona.upper()} Cloned Web AE Flow",
                "description": f"Cloned by {persona} in Studio test",
            },
        )
        assert clone_resp.status_code == 201, clone_resp.text
        wf_v1 = clone_resp.json()
        wf_id = wf_v1["workflow_id"]
        assert wf_v1["project_id"] == "proj_a"
        assert wf_v1["latest_version"] == 1
        assert wf_v1["active_version"] == 1
        assert wf_v1["cloned_from_workflow_id"] == BUILTIN_WEB_AE_TEMPLATE_ID
        v1_dag = copy.deepcopy(wf_v1["dag"])
        v1_sha256 = wf_v1["dag_sha256"]
        v1_version_id = wf_v1["version_id"]
        assert v1_sha256 and v1_version_id

        # 3. Publish modified v2 via PUT /workflows/{id}.
        v2_dag = copy.deepcopy(v1_dag)
        for node in v2_dag["nodes"]:
            if node.get("node_id") == "save_doc":
                node["label"] = f"Save {persona.upper()} Report v2"
                node["input"]["title"] = f"Web AE Report v2 ({persona})"
        v2_resp = client.put(
            f"/workflows/{wf_id}",
            headers=headers,
            json={
                "project_id": "proj_a",
                "dag": v2_dag,
                "change_note": f"{persona} studio publish v2",
            },
        )
        assert v2_resp.status_code == 200, v2_resp.text
        wf_v2 = v2_resp.json()
        assert wf_v2["latest_version"] == 2
        assert wf_v2["active_version"] == 2
        v2_sha256 = wf_v2["dag_sha256"]
        v2_version_id = wf_v2["version_id"]
        assert v2_sha256 != v1_sha256
        assert v2_version_id != v1_version_id

        # 4. Inspect GET /workflows/{id}/versions -> both v1 and v2 are immutable!
        vers_after_v2 = client.get(
            f"/workflows/{wf_id}/versions",
            params={"project_id": "proj_a"},
            headers=headers,
        )
        assert vers_after_v2.status_code == 200, vers_after_v2.text
        versions_list = vers_after_v2.json()["versions"]
        assert [v["version_num"] for v in versions_list] == [2, 1]
        by_num = {v["version_num"]: v for v in versions_list}

        assert by_num[1]["version_id"] == v1_version_id
        assert by_num[1]["dag_sha256"] == v1_sha256
        assert by_num[1]["dag"] == v1_dag

        assert by_num[2]["version_id"] == v2_version_id
        assert by_num[2]["dag_sha256"] == v2_sha256
        assert by_num[2]["dag"] == v2_dag
        assert by_num[2]["change_note"] == f"{persona} studio publish v2"

        # 5. Rollback-by-republish: republish v1's immutable DAG as v3!
        v3_resp = client.put(
            f"/workflows/{wf_id}",
            headers=headers,
            json={
                "project_id": "proj_a",
                "dag": by_num[1]["dag"],
                "change_note": "Rollback to v1 via republish",
            },
        )
        assert v3_resp.status_code == 200, v3_resp.text
        wf_v3 = v3_resp.json()
        assert wf_v3["latest_version"] == 3
        assert wf_v3["active_version"] == 3
        assert wf_v3["dag_sha256"] == v1_sha256
        assert wf_v3["version_id"] not in (v1_version_id, v2_version_id)

        # Verify all 3 immutable versions exist in descending order and v1/v2 did not mutate.
        vers_after_v3 = client.get(
            f"/workflows/{wf_id}/versions",
            params={"project_id": "proj_a"},
            headers=headers,
        )
        assert vers_after_v3.status_code == 200, vers_after_v3.text
        versions_v3 = vers_after_v3.json()["versions"]
        assert [v["version_num"] for v in versions_v3] == [3, 2, 1]
        by_num_v3 = {v["version_num"]: v for v in versions_v3}

        assert by_num_v3[1]["version_id"] == v1_version_id
        assert by_num_v3[1]["dag_sha256"] == v1_sha256
        assert by_num_v3[1]["dag"] == v1_dag

        assert by_num_v3[2]["version_id"] == v2_version_id
        assert by_num_v3[2]["dag_sha256"] == v2_sha256
        assert by_num_v3[2]["dag"] == v2_dag

        assert by_num_v3[3]["version_id"] == wf_v3["version_id"]
        assert by_num_v3[3]["dag_sha256"] == v1_sha256
        assert by_num_v3[3]["dag"] == v1_dag
        assert by_num_v3[3]["change_note"] == "Rollback to v1 via republish"

        # Active workflow definition now serves v3 matching v1's DAG.
        get_resp = client.get(
            f"/workflows/{wf_id}",
            params={"project_id": "proj_a"},
            headers=headers,
        )
        assert get_resp.status_code == 200, get_resp.text
        active_wf = get_resp.json()
        assert active_wf["active_version"] == 3
        assert active_wf["dag_sha256"] == v1_sha256

    @pytest.mark.parametrize("persona", ["qc", "ba"])
    def test_qc_and_ba_can_trigger_workflow_run(
        self,
        studio_ctx: Dict[str, Any],
        persona: str,
    ) -> None:
        client: TestClient = studio_ctx["client"]
        headers = _auth(studio_ctx["get_token"](persona))

        create_resp = client.post(
            "/workflows",
            headers=headers,
            json={
                "project_id": "proj_a",
                "name": f"{persona.upper()} Server Workflow",
                "dag": _make_simple_server_dag(persona.upper()),
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        wf_id = create_resp.json()["workflow_id"]

        run_resp = client.post(
            f"/workflows/{wf_id}/runs",
            headers=headers,
            json={
                "project_id": "proj_a",
                "trigger_input": {"text": "Air-gap studio verification summary."},
            },
        )
        assert run_resp.status_code == 202, run_resp.text
        assert run_resp.json().get("run_id")

    @pytest.mark.parametrize("denied_persona", ["dev_fe", "developer", "auditor", "client"])
    def test_denied_roles_get_403_on_studio_design_clone_publish_and_run(
        self,
        studio_ctx: Dict[str, Any],
        denied_persona: str,
    ) -> None:
        client: TestClient = studio_ctx["client"]
        qc_headers = _auth(studio_ctx["get_token"]("qc"))
        denied_headers = _auth(studio_ctx["get_token"](denied_persona))

        # Seed a target workflow in proj_a as QC so PUT /workflows/{id} and POST /workflows/{id}/runs
        # target a real existing workflow rather than 404.
        seed_resp = client.post(
            "/workflows",
            headers=qc_headers,
            json={
                "project_id": "proj_a",
                "name": f"Target WF for {denied_persona}",
                "dag": _make_simple_server_dag("Target"),
            },
        )
        assert seed_resp.status_code == 201, seed_resp.text
        wf_id = seed_resp.json()["workflow_id"]

        # 1. POST /workflows -> 403
        r_create = client.post(
            "/workflows",
            headers=denied_headers,
            json={
                "project_id": "proj_a",
                "name": f"Forbidden Create by {denied_persona}",
                "dag": _make_simple_server_dag("Forbidden"),
            },
        )
        assert r_create.status_code == 403, (
            f"{denied_persona} should get 403 on POST /workflows, got {r_create.status_code}: {r_create.text}"
        )

        # 2. POST /workflows/templates/{tpl}/clone -> 403
        r_clone = client.post(
            f"/workflows/templates/{BUILTIN_WEB_AE_TEMPLATE_ID}/clone",
            headers=denied_headers,
            json={
                "project_id": "proj_a",
                "name": f"Forbidden Clone by {denied_persona}",
            },
        )
        assert r_clone.status_code == 403, (
            f"{denied_persona} should get 403 on template clone, got {r_clone.status_code}: {r_clone.text}"
        )

        # 3. PUT /workflows/{id} -> 403
        r_update = client.put(
            f"/workflows/{wf_id}",
            headers=denied_headers,
            json={
                "project_id": "proj_a",
                "dag": _make_simple_server_dag("Mutated"),
                "change_note": f"Forbidden update by {denied_persona}",
            },
        )
        assert r_update.status_code == 403, (
            f"{denied_persona} should get 403 on PUT /workflows/{{id}}, got {r_update.status_code}: {r_update.text}"
        )

        # 4. POST /workflows/{id}/runs -> 403
        r_run = client.post(
            f"/workflows/{wf_id}/runs",
            headers=denied_headers,
            json={
                "project_id": "proj_a",
                "trigger_input": {"text": "Unauthorized trigger"},
            },
        )
        assert r_run.status_code == 403, (
            f"{denied_persona} should get 403 on POST /workflows/{{id}}/runs, got {r_run.status_code}: {r_run.text}"
        )

        # Confirm the target workflow stayed cleanly at v1 with zero unauthorized versions.
        vers_resp = client.get(
            f"/workflows/{wf_id}/versions",
            params={"project_id": "proj_a"},
            headers=qc_headers,
        )
        assert vers_resp.status_code == 200
        assert [v["version_num"] for v in vers_resp.json()["versions"]] == [1]

    def test_client_portal_account_blocked_on_workflow_reads_while_internal_viewers_allowed(
        self,
        studio_ctx: Dict[str, Any],
    ) -> None:
        client: TestClient = studio_ctx["client"]
        client_headers = _auth(studio_ctx["get_token"]("client"))

        # Client (portal:only) is blocked on internal workflow reads as well.
        r_caps = client.get(
            "/workflows/capabilities",
            params={"project_id": "proj_a"},
            headers=client_headers,
        )
        assert r_caps.status_code == 403, r_caps.text

        r_list = client.get(
            "/workflows",
            params={"project_id": "proj_a"},
            headers=client_headers,
        )
        assert r_list.status_code == 403, r_list.text

        # Internal project members (dev_fe, developer, auditor) have read-only visibility.
        for viewer in ("dev_fe", "developer", "auditor"):
            v_headers = _auth(studio_ctx["get_token"](viewer))
            r_v = client.get(
                "/workflows/capabilities",
                params={"project_id": "proj_a"},
                headers=v_headers,
            )
            assert r_v.status_code == 200, (
                f"Internal viewer {viewer} should read capabilities, got {r_v.status_code}: {r_v.text}"
            )
