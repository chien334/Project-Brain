"""Static, routing & DOM contract tests for GES UI Cleanup & Zero Animations.

Covers invariants ``INV-CLEAN-01``..``INV-CLEAN-04`` and Smart Context Filter
Admin Console UI security posture (XSS safety, zero CDN URLs, zero inline
handlers, zero decorative animations, and ``node --check`` syntax gates).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ges_helpers import make_ges_client

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static"
MODULES_ROOT = STATIC_ROOT / "modules"

RETIRED_DOM_IDS = (
    "btnTabMcp",
    "btnTabAiSettings",
    "btnTabPlugins",
    "btnTabMemories",
    "btnTabSearch",
    "btnTabV3",
    "authAdminTab",
)

RETIRED_SPA_ROUTES = (
    "/app/platform/mcp",
    "/app/settings/ai",
    "/app/platform/plugins",
    "/app/workspace/memories",
    "/app/workspace/search",
    "/app/platform/qa",
    "/app/settings/iam",
)

SECONDARY_DRAWER_IDS = (
    "btnTabCompare",
    "btnTabClientPortal",
    "btnTabPmReleaseHub",
    "btnTabBaWorkspace",
    "btnTabBaRtm",
    "btnTabBaSpecStudio",
)

QUALITY_ASSURANCE_IDS = (
    "btnTabQcWorkbench",
    "btnTabQcCompare",
    "btnTabQcUat",
    "btnTabQcRca",
    "btnTabTranslate",
    "btnTabTemplates",
)

DECORATIVE_KEYFRAMES = (
    "fadeIn",
    "pcopStreamPulse",
    "pcopCursorBlink",
    "ges-live-pulse",
    "gbPulse",
)

_CDN_RE = re.compile(
    r"https?://(?:cdn\.|unpkg\.|cdnjs\.|fonts\.googleapis|fonts\.gstatic|jsdelivr)",
    re.I,
)
_EXTERNAL_URL_RE = re.compile(r"https?://[^\s)'\"`]+", re.I)
_INLINE_EVENT_ATTR_RE = re.compile(
    r"(?<!\.)\bon(?:click|change|input|submit|load|error|focus|blur|keyup|keydown|"
    r"mousedown|mouseup|mouseover|mouseout|dblclick|contextmenu)\s*=\s*[\"']",
    re.I,
)


def _read_static(rel_path: str) -> str:
    return (STATIC_ROOT / rel_path).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. INV-CLEAN-01 & INV-CLEAN-02: Retired DOM IDs, SPA Routes & Redirects
# ---------------------------------------------------------------------------


def test_retired_dom_ids_removed_and_no_stale_links() -> None:
    index_html = _read_static("index.html")
    persona_nav_js = _read_static("modules/persona_nav.js")
    pm_copilot_js = _read_static("modules/pm_copilot.js")
    help_guide_js = _read_static("modules/help_guide.js")

    for dom_id in RETIRED_DOM_IDS:
        assert dom_id not in index_html, f"Retired DOM ID '{dom_id}' still in index.html"
        assert dom_id not in persona_nav_js, f"Retired DOM ID '{dom_id}' still in persona_nav.js"

    # Legacy IAM sidebar entry stays retired
    assert "btnTabAuth" not in index_html
    assert "btnTabAuth" not in persona_nav_js
    assert "Identity RBAC (cũ)" not in index_html
    assert "Identity RBAC (cũ)" not in persona_nav_js
    assert "/app/settings/iam" not in persona_nav_js

    # Zero stale active links to retired routes in shell/copilot/help docs
    for name, src in (
        ("index.html", index_html),
        ("persona_nav.js", persona_nav_js),
        ("pm_copilot.js", pm_copilot_js),
        ("help_guide.js", help_guide_js),
    ):
        for stale in ("/app/settings/ai", "/app/platform/plugins", "/app/platform/mcp"):
            assert stale not in src, f"Stale link '{stale}' remains in {name}"

    assert "/app/admin/gateway" in index_html
    assert "/app/admin/gateway" in help_guide_js
    assert "/app/overview" in help_guide_js


@pytest.mark.parametrize("route", RETIRED_SPA_ROUTES)
def test_retired_routes_still_return_200_html_from_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: str
) -> None:
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        resp = client.get(route)
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "").lower()
        assert len(resp.text.strip()) > 100


def test_app_js_defines_replace_redirects_and_excludes_from_palette() -> None:
    app_js = _read_static("app.js")

    # Preserve IAM consolidation redirect contract verbatim
    assert "'/app/iam': '/app/settings/iam'" in app_js
    assert "'/app/auth': '/app/settings/iam'" in app_js
    assert "navigateTo(`/app/pm/team" in app_js
    assert "isLegacyIamRedirect" in app_js

    # All 6 retired routes + /app/settings/iam marked hiddenFromNav with redirectTo
    for route in RETIRED_SPA_ROUTES:
        route_line = next(
            (ln for ln in app_js.splitlines() if f"path: '{route}'" in ln),
            "",
        )
        assert route_line, f"Missing ROUTES entry for {route}"
        assert "hiddenFromNav: true" in route_line, f"{route} missing hiddenFromNav: true"
        assert "redirectTo:" in route_line, f"{route} missing redirectTo"

    # Client-side replace: true redirects in navigateTo & resolveRetiredRouteRedirect
    assert "function resolveRetiredRouteRedirect(normPath)" in app_js
    for route in RETIRED_SPA_ROUTES[:-1]:
        assert f"if (normPath === '{route}')" in app_js, f"Missing redirect branch for {route}"
    assert "const retiredRedirect = resolveRetiredRouteRedirect(normPath);" in app_js
    assert "navigateTo(`${retiredRedirect.targetPath}${parsed.search || ''}`, { replace: true" in app_js

    # Cmd+K palette excludes redirectTo & hiddenFromNav entries and retired action
    assert ".filter(route => !route.redirectTo && !route.hiddenFromNav && canAccessRoute(route))" in app_js
    assert "action:ai-settings-modal" not in app_js


# ---------------------------------------------------------------------------
# 2. INV-CLEAN-03: 3 Core Sections, Collapsed Secondary Drawer & Portal Isolation
# ---------------------------------------------------------------------------


def test_persona_nav_grouping_secondary_drawer_and_portal_isolation() -> None:
    index_html = _read_static("index.html")
    persona_nav_js = _read_static("modules/persona_nav.js")

    # Collapsed disclosure drawer defaults aria-expanded="false" and hidden
    assert 'id="gesMoreNavWrap"' in index_html
    assert 'id="gesMoreNavToggle"' in index_html
    assert 'aria-expanded="false"' in index_html
    assert 'aria-controls="gesMoreNavList"' in index_html
    assert re.search(r'<div[^>]*id="gesMoreNavList"[^>]*\bhidden\b', index_html)

    # localStorage persistence key
    assert "const MORE_NAV_STORAGE_KEY = 'pb_nav_more_expanded';" in persona_nav_js

    # 4 core primary sections (QC/Tools promoted out of secondary drawer)
    for section_key in ("knowledge_base", "quality_assurance", "automation", "gateway_iam"):
        assert f"key: '{section_key}'" in persona_nav_js

    qa_match = re.search(
        r"key:\s*'quality_assurance'.*?items:\s*\[(?P<body>.*?)\]",
        persona_nav_js,
        re.S,
    )
    assert qa_match, "quality_assurance section missing from CORE_NAV_SECTIONS"
    qa_ids = re.findall(r"id:\s*'([^']+)'", qa_match.group("body"))
    assert qa_ids == list(QUALITY_ASSURANCE_IDS)

    # QC / Tester default route, labels & tester alias normalization
    persona_meta_match = re.search(
        r"const\s+PERSONA_META\s*=\s*\{(?P<body>.*?)\n\};",
        persona_nav_js,
        re.S,
    )
    assert persona_meta_match, "PERSONA_META missing from persona_nav.js"
    qc_meta_match = re.search(
        r"\bqc:\s*\{(?P<body>.*?)\n\s*\},",
        persona_meta_match.group("body"),
        re.S,
    )
    assert qc_meta_match, "PERSONA_META.qc missing from persona_nav.js"
    assert "defaultRoute: '/app/qa/workbench'" in qc_meta_match.group("body")
    assert "QC / Tester" in qc_meta_match.group("body")
    assert "qc: { vi: 'QC / Tester', en: 'QC / Tester' }" in persona_nav_js
    assert "normalizePersonaAlias" in persona_nav_js
    assert "return clean === 'tester' ? 'qc' : clean;" in persona_nav_js

    # Remaining 6 secondary items reside inside SECONDARY_NAV_ORDER in exact spec order
    sec_match = re.search(
        r"const\s+SECONDARY_NAV_ORDER\s*=\s*\[(?P<body>.*?)\];",
        persona_nav_js,
        re.S,
    )
    assert sec_match, "SECONDARY_NAV_ORDER missing from persona_nav.js"
    secondary_ids = re.findall(r"id:\s*'([^']+)'", sec_match.group("body"))
    assert secondary_ids == list(SECONDARY_DRAWER_IDS)

    # Shell hosts & routes for new QC Compare, Translation Studio & Template Hub modules
    for nav_id, tab_id, mod_path in (
        ("btnTabQcCompare", "qcCompareTab", "./modules/qc_compare.js"),
        ("btnTabTranslate", "translationStudioTab", "./modules/translator_studio.js"),
        ("btnTabTemplates", "templateHubTab", "./modules/template_hub.js"),
    ):
        assert f'id="{nav_id}"' in index_html, f"Missing nav item {nav_id} in index.html"
        assert f'id="{tab_id}"' in index_html, f"Missing tab host {tab_id} in index.html"
        assert f'data-module="{mod_path}"' in index_html, f"Missing module attr {mod_path} in index.html"

    app_js = _read_static("app.js")
    for route_path, tab_id in (
        ("/app/qa/compare", "qcCompareTab"),
        ("/app/translate", "translationStudioTab"),
        ("/app/templates", "templateHubTab"),
    ):
        assert f"path: '{route_path}'" in app_js, f"Missing route {route_path} in app.js"
        assert f"tabId: '{tab_id}'" in app_js, f"Missing tabId {tab_id} in app.js"

    # Client portal:only isolation & hidden secondary drawer for restricted roles
    assert "if (isPortalOnly)" in persona_nav_js
    assert "return linkId === 'btnTabClientPortal';" in persona_nav_js
    assert "AUDITOR_ALLOWED_IDS" in persona_nav_js
    assert "TRAINEE_ALLOWED_IDS" in persona_nav_js
    assert "CLIENT_STANDALONE_ITEM" in persona_nav_js


# ---------------------------------------------------------------------------
# 3. INV-CLEAN-04: Zero Graph Physics & Decorative CSS Animations
# ---------------------------------------------------------------------------


def test_app_js_physics_default_off_and_zero_animations() -> None:
    app_js = _read_static("app.js")

    assert "let cgPhysicsEnabled = false;" in app_js
    assert not re.search(r"animation\s*:\s*\{", app_js), "Found animated object option in app.js"
    assert "animation: false" in app_js
    assert "stabilizationIterationsDone" in app_js
    assert "iterations: 60" in app_js or "stabilizationIterations = 60" in app_js
    assert "cgNetwork.setOptions({ physics: { enabled: false } });" in app_js


@pytest.mark.parametrize("css_rel", ("style.css", "modules/graph_builder.css"))
def test_css_zero_decorative_keyframes_balanced_braces_and_no_external_urls(css_rel: str) -> None:
    css = _read_static(css_rel)

    for kf in DECORATIVE_KEYFRAMES:
        assert not re.search(rf"@keyframes\s+{re.escape(kf)}\b", css), (
            f"Decorative keyframe '{kf}' still in {css_rel}"
        )
        assert not re.search(rf"animation(?:-name)?\s*:[^;}}]*\b{re.escape(kf)}\b", css), (
            f"Decorative animation reference '{kf}' still in {css_rel}"
        )

    # Verify zero @keyframes remain in these stylesheets
    assert not re.findall(r"@keyframes\s+[A-Za-z0-9_-]+", css)

    # Verify balanced braces
    assert css.count("{") == css.count("}"), f"Unbalanced braces in {css_rel}"

    # Zero external http(s) URLs (air-gap invariant)
    urls = _EXTERNAL_URL_RE.findall(css)
    assert not urls, f"External URL(s) found in {css_rel}: {urls}"


def test_vendor_airgap_icons_preserves_functional_spinner() -> None:
    icons_css = _read_static("vendor/airgap-icons.css")
    assert ".fa-spin" in icons_css
    assert "pb-fa-spin" in icons_css
    assert "@keyframes pb-fa-spin" in icons_css


# ---------------------------------------------------------------------------
# 4. Admin Gateway Console Smart Context Filter & Security Posture
# ---------------------------------------------------------------------------


def test_admin_gateway_console_smart_context_ui_and_hygiene() -> None:
    src = _read_static("modules/admin_gateway_console.js")

    for token in (
        "smart_context_profile",
        "smart_context_target_tokens",
        "smart_context_auto_enrich",
        "smart_context_enrich_max_tokens",
        "locked_fields",
        "smart_context_stats",
        "escapeHTML",
    ):
        assert token in src, f"Missing '{token}' in admin_gateway_console.js"

    # Zero animations & keyframes
    assert not re.findall(r"@keyframes\s+[A-Za-z0-9_-]+", src)
    assert not re.findall(r"animation\s*:", src)

    # Zero CDN URLs and zero inline HTML event handlers
    assert not _CDN_RE.findall(src)
    assert not _INLINE_EVENT_ATTR_RE.findall(src)


# ---------------------------------------------------------------------------
# 5. JS Syntax Validation Gate (node --check)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "js_rel",
    (
        "app.js",
        "modules/persona_nav.js",
        "modules/pm_copilot.js",
        "modules/help_guide.js",
        "modules/admin_gateway_console.js",
        "modules/qc_compare.js",
        "modules/translator_studio.js",
        "modules/template_hub.js",
        "modules/qc_workbench.js",
        "modules/spec_studio.js",
        "modules/i18n.js",
    ),
)
def test_touched_js_files_pass_node_syntax_check(js_rel: str) -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not installed")
    target = STATIC_ROOT / js_rel
    proc = subprocess.run(
        [node_bin, "--check", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check failed for {js_rel}:\n{proc.stderr}"
