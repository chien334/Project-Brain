"""Comprehensive static, routing & API tests for GES IAM Consolidation
(`INV-IAM-01..05`).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict

import pytest

from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.gateway.presets import ODC_ROLE_PRESETS

from ges_helpers import make_ges_client, rotate_admin_token, seed_account

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static"
MODULES_ROOT = STATIC_ROOT / "modules"

USER_PW = "IamConsol!1234"
PROJECT_ID = "proj-iam-consol"

_CDN_RE = re.compile(
    r"https?://(?:cdn\.|unpkg\.|cdnjs\.|fonts\.googleapis|fonts\.gstatic|jsdelivr)",
    re.I,
)
_INLINE_EVENT_ATTR_RE = re.compile(
    r"(?<!\.)\bon(?:click|change|input|submit|load|error|focus|blur|keyup|keydown|"
    r"mousedown|mouseup|mouseover|mouseout|dblclick|contextmenu)\s*=\s*[\"']",
    re.I,
)


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# 1. Static UI & Routing Consolidation Invariants (INV-IAM-01, INV-IAM-02)
# ---------------------------------------------------------------------------


def test_static_iam_consolidation_and_zero_cdn_or_inline_handlers():
    index_html = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
    persona_nav_js = (MODULES_ROOT / "persona_nav.js").read_text(encoding="utf-8")
    help_guide_js = (MODULES_ROOT / "help_guide.js").read_text(encoding="utf-8")
    app_js = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")
    audit_console_js = (MODULES_ROOT / "audit_console.js").read_text(encoding="utf-8")

    # Duplicate sidebar entry retired
    assert "btnTabAuth" not in index_html
    assert "Identity RBAC (cũ)" not in index_html
    assert "btnTabAuth" not in persona_nav_js
    assert "Identity RBAC (cũ)" not in persona_nav_js
    assert "/app/settings/iam" not in persona_nav_js
    assert "/app/settings/iam" not in help_guide_js
    assert "/app/pm/team" in help_guide_js

    # SPA redirect /app/settings/iam -> /app/pm/team (with /app/iam, /app/auth aliases)
    assert "'/app/iam': '/app/settings/iam'" in app_js
    assert "'/app/auth': '/app/settings/iam'" in app_js
    assert "navigateTo(`/app/pm/team" in app_js
    assert "replace: true" in app_js
    assert "isLegacyIamRedirect" in app_js

    # Global Auth Policy strictly gated to admin inside audit_console.js
    assert "/auth/settings" in audit_console_js
    assert "function isAdminAccount()" in audit_console_js
    assert "=== 'admin'" in audit_console_js
    assert "if (!isAdminAccount()) return '';" in audit_console_js
    assert "if (!isAdminAccount())" in audit_console_js

    # Zero external CDN URLs and zero HTML inline event handlers across target assets
    for rel_name in (
        "doc_server_picker.js",
        "doc_server_picker.css",
        "doc_hub.js",
        "pm_team_workbench.js",
        "audit_console.js",
    ):
        txt = (MODULES_ROOT / rel_name).read_text(encoding="utf-8")
        cdn_hits = _CDN_RE.findall(txt)
        inline_hits = _INLINE_EVENT_ATTR_RE.findall(txt)
        assert not cdn_hits, f"Unexpected CDN URL(s) in {rel_name}: {cdn_hits}"
        assert not inline_hits, f"Unexpected inline event handler(s) in {rel_name}: {inline_hits}"


def test_legacy_iam_route_returns_200_spa_and_auth_settings_admin_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        pm = seed_account("pm_pol", password=USER_PW, role_preset="pm", allowed_projects=[PROJECT_ID])
        aud = seed_account("aud_pol", password=USER_PW, role_preset="auditor", allowed_projects="*")

        # Server keeps serving 200 text/html for /app/settings/iam (SPA redirects client-side)
        r_html = client.get("/app/settings/iam")
        assert r_html.status_code == 200
        assert "text/html" in r_html.headers.get("content-type", "")

        # INV-IAM-02: Global Auth Policy (/auth/settings) locked to admin only
        assert client.get("/auth/settings", headers=_bearer(admin_tok)).status_code == 200
        assert client.put("/auth/settings", json={"session_ttl_hours": 24}, headers=_bearer(admin_tok)).status_code == 200
        assert client.get("/auth/settings", headers=_bearer(aud["token"])).status_code == 403
        assert client.put("/auth/settings", json={"session_ttl_hours": 24}, headers=_bearer(aud["token"])).status_code == 403
        assert client.get("/auth/settings", headers=_bearer(pm["token"])).status_code == 403
        assert client.put("/auth/settings", json={"session_ttl_hours": 24}, headers=_bearer(pm["token"])).status_code == 403


# ---------------------------------------------------------------------------
# 2. Presets, Legacy Client Role & Arbitrary Admin Grants (INV-IAM-04, INV-IAM-05)
# ---------------------------------------------------------------------------


def test_admin_presets_legacy_client_provision_all_and_live_doc_cap_grant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    ws_root = tmp_path / "ws_iam"
    ws_dir = ws_root / "docs"
    ws_dir.mkdir(parents=True)
    (ws_dir / "srs_v1.md").write_text("# SRS\nSystem requirements.\n", encoding="utf-8")
    monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", str(ws_root))
    monkeypatch.delenv("PB_EXTRA_WORKSPACE_ROOTS", raising=False)

    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        tenant_manager.ensure_project_database(PROJECT_ID, name=PROJECT_ID)
        r_bind = client.patch(
            f"/master/projects/{PROJECT_ID}",
            json={
                "workspace_root_id": "primary",
                "workspace_rel_path": "docs",
                "docs_rel_path": "docs",
            },
            headers=admin_hdr,
        )
        assert r_bind.status_code == 200, r_bind.text
        pm = seed_account("pm_presets", password=USER_PW, role_preset="pm", allowed_projects=[PROJECT_ID])

        # INV-IAM-05: Admin sees 10 DB-seeded presets + legacy_roles=[client]
        r_admin_p = client.get("/pm/team/presets", headers=admin_hdr)
        assert r_admin_p.status_code == 200, r_admin_p.text
        admin_p = r_admin_p.json()
        assert len(admin_p["presets"]) == 10
        assert "legacy_roles" in admin_p
        legacy_ids = [r["role_id"] for r in admin_p["legacy_roles"]]
        assert legacy_ids == ["client"]

        # PM does NOT see legacy_roles
        r_pm_p = client.get("/pm/team/presets", headers=_bearer(pm["token"]))
        assert r_pm_p.status_code == 200, r_pm_p.text
        assert "legacy_roles" not in r_pm_p.json()

        # Admin can provision all 10 presets + legacy client
        all_11_roles = [r["role_id"] for r in admin_p["presets"]] + ["client"]
        assert len(all_11_roles) == 11
        for role_id in all_11_roles:
            r_cr = client.post(
                "/pm/team/users",
                json={
                    "username": f"u_{role_id}",
                    "password": USER_PW,
                    "role_preset": role_id,
                    "allowed_projects": [PROJECT_ID],
                },
                headers=admin_hdr,
            )
            assert r_cr.status_code == 201, f"Failed provisioning {role_id}: {r_cr.text}"
            assert r_cr.json()["user"]["role_preset"] == role_id

        # Baseline developer cannot scan server docs or manage folders
        dev_acct = seed_account("dev_live", password=USER_PW, role_preset="developer", allowed_projects=[PROJECT_ID])
        dev_hdr = _bearer(dev_acct["token"])
        assert (
            client.post(
                "/sources/workspace/scan-docs",
                json={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
                headers=dev_hdr,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/sources/folders",
                json={"project_id": PROJECT_ID, "folder_path": "/dev-custom"},
                headers=dev_hdr,
            ).status_code
            == 403
        )

        # Admin grants docs:import_server + docs:manage_folders to developer_live
        dev_caps = list(ODC_ROLE_PRESETS["developer"].capabilities) + [
            "docs:import_server",
            "docs:manage_folders",
        ]
        r_grant = client.put(
            "/pm/team/users/dev_live/permissions",
            json={"capabilities": dev_caps},
            headers=admin_hdr,
        )
        assert r_grant.status_code == 200, r_grant.text

        # Verified live via GET /auth/me AND POST /sources/workspace/scan-docs AND POST /sources/folders
        me_caps = set(client.get("/auth/me", headers=dev_hdr).json()["account"]["capabilities"])
        assert {"docs:import_server", "docs:manage_folders"}.issubset(me_caps)
        assert (
            client.post(
                "/sources/workspace/scan-docs",
                json={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
                headers=dev_hdr,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/sources/folders",
                json={"project_id": PROJECT_ID, "folder_path": "/dev-custom"},
                headers=dev_hdr,
            ).status_code
            == 201
        )

        # GET /pm/team/users reports effective_capabilities, added_capabilities, removed_capabilities, is_customized
        r_users = client.get("/pm/team/users", headers=admin_hdr)
        assert r_users.status_code == 200, r_users.text
        users_by_name = {u["username"]: u for u in r_users.json()["users"]}
        dev_row = users_by_name["dev_live"]
        assert dev_row["is_customized"] is True
        assert set(dev_row["added_capabilities"]) == {"docs:import_server", "docs:manage_folders"}
        assert dev_row["removed_capabilities"] == []
        assert {"docs:import_server", "docs:manage_folders"}.issubset(set(dev_row["effective_capabilities"]))

        plain_row = users_by_name["u_developer"]
        assert plain_row["is_customized"] is False
        assert plain_row["added_capabilities"] == []
        assert plain_row["removed_capabilities"] == []
        assert set(plain_row["effective_capabilities"]) == set(ODC_ROLE_PRESETS["developer"].capabilities)

        # Revoke docs:import_server back off -> 403 immediately
        r_rev = client.put(
            "/pm/team/users/dev_live/permissions",
            json={"capabilities": list(ODC_ROLE_PRESETS["developer"].capabilities)},
            headers=admin_hdr,
        )
        assert r_rev.status_code == 200, r_rev.text
        me_caps_after = set(client.get("/auth/me", headers=dev_hdr).json()["account"]["capabilities"])
        assert "docs:import_server" not in me_caps_after
        assert (
            client.post(
                "/sources/workspace/scan-docs",
                json={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
                headers=dev_hdr,
            ).status_code
            == 403
        )


# ---------------------------------------------------------------------------
# 3. Strict PM Non-Escalation Across Create / Patch / PUT Permissions (INV-IAM-03)
# ---------------------------------------------------------------------------


def test_pm_non_escalation_across_create_patch_and_put_permissions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        pm = seed_account("pm_guard", password=USER_PW, role_preset="pm", allowed_projects=[PROJECT_ID])
        pm_hdr = _bearer(pm["token"])

        # PM can still create standard developer & qc accounts (template defaults not falsely blocked)
        for std_role in ("developer", "qc"):
            r_std = client.post(
                "/pm/team/users",
                json={
                    "username": f"std_{std_role}",
                    "password": USER_PW,
                    "role_preset": std_role,
                    "allowed_projects": [PROJECT_ID],
                },
                headers=pm_hdr,
            )
            assert r_std.status_code == 201, f"{std_role}: {r_std.text}"

        # PM CAN grant capability PM holds (docs:import_server) to a developer via POST, PATCH & PUT
        dev_base_caps = list(ODC_ROLE_PRESETS["developer"].capabilities)
        r_post_ok = client.post(
            "/pm/team/users",
            json={
                "username": "dev_held_grant",
                "password": USER_PW,
                "role_preset": "developer",
                "allowed_projects": [PROJECT_ID],
                "custom_capabilities": dev_base_caps + ["docs:import_server"],
            },
            headers=pm_hdr,
        )
        assert r_post_ok.status_code == 201, r_post_ok.text
        assert r_post_ok.json()["user"]["added_capabilities"] == ["docs:import_server"]
        assert r_post_ok.json()["user"]["is_customized"] is True

        r_patch_ok = client.patch(
            "/pm/team/users/std_developer",
            json={"custom_capabilities": dev_base_caps + ["docs:import_server"]},
            headers=pm_hdr,
        )
        assert r_patch_ok.status_code == 200, r_patch_ok.text

        r_put_ok = client.put(
            "/pm/team/users/std_developer/permissions",
            json={"capabilities": dev_base_caps + ["docs:import_server", "docs:manage_folders"]},
            headers=pm_hdr,
        )
        assert r_put_ok.status_code == 200, r_put_ok.text
        assert set(r_put_ok.json()["added_capabilities"]) == {"docs:import_server", "docs:manage_folders"}

        # PM CANNOT grant unheld non-admin capabilities (qa:run, qa:etl) on trainee across all 3 endpoints
        trainee_base = list(ODC_ROLE_PRESETS["trainee"].capabilities)
        r_tr = client.post(
            "/pm/team/users",
            json={
                "username": "tr_target",
                "password": USER_PW,
                "role_preset": "trainee",
                "allowed_projects": [PROJECT_ID],
            },
            headers=pm_hdr,
        )
        assert r_tr.status_code == 201, r_tr.text

        for unheld_cap in ("qa:run", "qa:etl"):
            # POST create -> 403 role_escalation_denied + atomic rollback (no orphan row)
            r_cr_bad = client.post(
                "/pm/team/users",
                json={
                    "username": "tr_orphan_try",
                    "password": USER_PW,
                    "role_preset": "trainee",
                    "allowed_projects": [PROJECT_ID],
                    "custom_capabilities": trainee_base + [unheld_cap],
                },
                headers=pm_hdr,
            )
            assert r_cr_bad.status_code == 403, f"POST {unheld_cap}: {r_cr_bad.text}"
            assert "role_escalation_denied" in r_cr_bad.text
            assert (
                db.fetchone("SELECT username FROM mcp_accounts WHERE username = ?", ("tr_orphan_try",))
                is None
            )

            # PATCH update -> 403 role_escalation_denied
            r_pa_bad = client.patch(
                "/pm/team/users/tr_target",
                json={"custom_capabilities": trainee_base + [unheld_cap]},
                headers=pm_hdr,
            )
            assert r_pa_bad.status_code == 403, f"PATCH {unheld_cap}: {r_pa_bad.text}"
            assert "role_escalation_denied" in r_pa_bad.text

            # PUT permissions -> 403 role_escalation_denied
            r_pu_bad = client.put(
                "/pm/team/users/tr_target/permissions",
                json={"capabilities": trainee_base + [unheld_cap]},
                headers=pm_hdr,
            )
            assert r_pu_bad.status_code == 403, f"PUT {unheld_cap}: {r_pu_bad.text}"
            assert "role_escalation_denied" in r_pu_bad.text

        # PM CANNOT grant admin-only capabilities across all 3 endpoints -> 403 admin_capability_forbidden
        for admin_cap in ("gateway:admin", "iam:admin", "admin:superuser"):
            r_cr_adm = client.post(
                "/pm/team/users",
                json={
                    "username": "adm_orphan_try",
                    "password": USER_PW,
                    "role_preset": "developer",
                    "allowed_projects": [PROJECT_ID],
                    "custom_capabilities": dev_base_caps + [admin_cap],
                },
                headers=pm_hdr,
            )
            assert r_cr_adm.status_code == 403, f"POST {admin_cap}: {r_cr_adm.text}"
            assert "admin_capability_forbidden" in r_cr_adm.text
            assert (
                db.fetchone("SELECT username FROM mcp_accounts WHERE username = ?", ("adm_orphan_try",))
                is None
            )

            r_pa_adm = client.patch(
                "/pm/team/users/std_developer",
                json={"custom_capabilities": dev_base_caps + [admin_cap]},
                headers=pm_hdr,
            )
            assert r_pa_adm.status_code == 403, f"PATCH {admin_cap}: {r_pa_adm.text}"
            assert "admin_capability_forbidden" in r_pa_adm.text

            r_pu_adm = client.put(
                "/pm/team/users/std_developer/permissions",
                json={"capabilities": dev_base_caps + [admin_cap]},
                headers=pm_hdr,
            )
            assert r_pu_adm.status_code == 403, f"PUT {admin_cap}: {r_pu_adm.text}"
            assert "admin_capability_forbidden" in r_pu_adm.text

        # Admin revokes docs:import_server from PM -> PM can NO LONGER grant docs:import_server!
        pm_without_import = [c for c in ODC_ROLE_PRESETS["pm"].capabilities if c != "docs:import_server"]
        r_rev_pm = client.put(
            "/pm/team/users/pm_guard/permissions",
            json={"capabilities": pm_without_import},
            headers=admin_hdr,
        )
        assert r_rev_pm.status_code == 200, r_rev_pm.text

        r_cr_rev = client.post(
            "/pm/team/users",
            json={
                "username": "rev_orphan_try",
                "password": USER_PW,
                "role_preset": "trainee",
                "allowed_projects": [PROJECT_ID],
                "custom_capabilities": trainee_base + ["docs:import_server"],
            },
            headers=pm_hdr,
        )
        assert r_cr_rev.status_code == 403, r_cr_rev.text
        assert "role_escalation_denied" in r_cr_rev.text

        r_pa_rev = client.patch(
            "/pm/team/users/tr_target",
            json={"custom_capabilities": trainee_base + ["docs:import_server"]},
            headers=pm_hdr,
        )
        assert r_pa_rev.status_code == 403, r_pa_rev.text
        assert "role_escalation_denied" in r_pa_rev.text

        r_pu_rev = client.put(
            "/pm/team/users/tr_target/permissions",
            json={"capabilities": trainee_base + ["docs:import_server"]},
            headers=pm_hdr,
        )
        assert r_pu_rev.status_code == 403, r_pu_rev.text
        assert "role_escalation_denied" in r_pu_rev.text

        # F-06: PM reset_to_role_default=true CANNOT restore a capability PM lacks
        qc_target = seed_account(
            "qc_f06_target",
            password=USER_PW,
            role_preset="qc",
            allowed_projects=[PROJECT_ID],
        )
        assert qc_target["username"] == "qc_f06_target"
        qc_without_import = [
            c for c in ODC_ROLE_PRESETS["qc"].capabilities if c != "docs:import_server"
        ]
        r_rev_qc = client.put(
            "/pm/team/users/qc_f06_target/permissions",
            json={"capabilities": qc_without_import},
            headers=admin_hdr,
        )
        assert r_rev_qc.status_code == 200, r_rev_qc.text

        r_pm_reset = client.put(
            "/pm/team/users/qc_f06_target/permissions",
            json={"reset_to_role_default": True},
            headers=pm_hdr,
        )
        assert r_pm_reset.status_code == 403, r_pm_reset.text
        assert "role_escalation_denied" in r_pm_reset.text

        # Confirm target still lacks docs:import_server
        qc_me = client.get("/auth/me", headers=_bearer(qc_target["token"])).json()["account"]
        assert "docs:import_server" not in qc_me["capabilities"]

        # Admin reset succeeds and restores docs:import_server + doc:write
        r_adm_reset = client.put(
            "/pm/team/users/qc_f06_target/permissions",
            json={"reset_to_role_default": True},
            headers=admin_hdr,
        )
        assert r_adm_reset.status_code == 200, r_adm_reset.text
        qc_me_after = client.get("/auth/me", headers=_bearer(qc_target["token"])).json()["account"]
        assert "docs:import_server" in qc_me_after["capabilities"]
        assert "doc:write" in qc_me_after["capabilities"]
