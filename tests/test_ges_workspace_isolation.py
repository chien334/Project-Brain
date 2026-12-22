"""Comprehensive tests for Per-Project Workspace Isolation & Upload Disk Sync
(`INV-JAIL-01..05` & `INV-UPL-01..04`).

Strictly uses generic identifiers only:
`parent-program`, `child-alpha`, `child-beta`, `child-gamma`, `web-fe`, `api-be`.
All tests run in isolated SQLite Master/Project DBs and temporary directories.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import build_runner as build_runner_mod
from projectbrain.graphify_engine import doc_build_runner as doc_build_runner_mod
from projectbrain.graphify_engine.doc_taxonomy import FIXED_ROOT_FOLDER_IDS

from ges_helpers import make_ges_client, rotate_admin_token, seed_account

PARENT_PROGRAM = "parent-program"
CHILD_ALPHA = "child-alpha"
CHILD_BETA = "child-beta"
USER_PW = "WsIsoPass!1234"


@pytest.fixture(autouse=True)
def _reset_runners(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PB_PROJECT_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PB_EXTRA_WORKSPACE_ROOTS", raising=False)
    monkeypatch.setenv("PB_GRAPH_BACKEND", "sqlite")
    monkeypatch.setattr(build_runner_mod, "_DEFAULT_RUNNER", None)
    monkeypatch.setattr(doc_build_runner_mod, "_DEFAULT_RUNNER", None)
    yield
    monkeypatch.setattr(build_runner_mod, "_DEFAULT_RUNNER", None)
    monkeypatch.setattr(doc_build_runner_mod, "_DEFAULT_RUNNER", None)


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _error_code(resp) -> str:
    body = resp.json()
    detail = body.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("error") or "")
    return str(detail or "")


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_program_workspace(tmp_path: Path) -> Tuple[Path, Path, Path]:
    """Create `<root>/parent-program/{child-alpha,child-beta}/{source,document}` plus outside dir."""
    ws_root = tmp_path / "srv_ws_root"
    extra_root = tmp_path / "srv_extra_root"
    outside_dir = tmp_path / "outside_host_secret"

    ws_root.mkdir(parents=True, exist_ok=True)
    extra_root.mkdir(parents=True, exist_ok=True)
    outside_dir.mkdir(parents=True, exist_ok=True)

    _write_text(outside_dir / "secret.md", "# Host Secret\nMUST NOT BE ACCESSED OR OVERWRITTEN\n")
    _write_text(extra_root / "other_file.md", "# Extra Root Doc\n")

    alpha_src = ws_root / PARENT_PROGRAM / CHILD_ALPHA / "source"
    alpha_docs = ws_root / PARENT_PROGRAM / CHILD_ALPHA / "document"
    beta_src = ws_root / PARENT_PROGRAM / CHILD_BETA / "source"
    beta_docs = ws_root / PARENT_PROGRAM / CHILD_BETA / "document"

    _write_text(alpha_src / "web-fe" / "app.ts", "export const appName = 'alpha-web';\n")
    _write_text(alpha_src / "api-be" / "main.py", "def health():\n    return {'ok': True}\n")
    _write_text(alpha_docs / "01-requirements" / "alpha_brd.md", "# Alpha BRD\nScoped requirement.\n")

    _write_text(beta_src / "web-fe" / "beta_app.ts", "export const secretBeta = 'BETA_ONLY';\n")
    _write_text(beta_src / "api-be" / "beta_main.py", "def beta_secret():\n    return 'BETA_SECRET'\n")
    _write_text(beta_docs / "01-requirements" / "beta_brd.md", "# Beta BRD\nSibling secret.\n")

    # Symlinks attempting to escape child-alpha into sibling child-beta and outside host dir
    (alpha_src / "link_to_beta").symlink_to(beta_src, target_is_directory=True)
    (alpha_docs / "link_to_outside").symlink_to(outside_dir, target_is_directory=True)

    return ws_root.resolve(), extra_root.resolve(), outside_dir.resolve()


def _create_master_project(client: TestClient, project_id: str, admin_hdr: Dict[str, str]) -> None:
    r = client.post(
        "/master/projects",
        json={"project_id": project_id, "name": project_id, "root_branch": "main"},
        headers=admin_hdr,
    )
    assert r.status_code == 200, r.text


def _bind_project(
    client: TestClient,
    project_id: str,
    admin_hdr: Dict[str, str],
    *,
    parent_program: str = PARENT_PROGRAM,
    workspace_root_id: str = "primary",
    workspace_rel_path: str,
    source_rel_path: str,
    docs_rel_path: str,
    strict_fixed_doc_folders: bool = True,
    sync_uploads_to_disk: bool = True,
) -> Dict[str, Any]:
    r = client.patch(
        f"/master/projects/{project_id}",
        json={
            "parent_program": parent_program,
            "workspace_root_id": workspace_root_id,
            "workspace_rel_path": workspace_rel_path,
            "source_rel_path": source_rel_path,
            "docs_rel_path": docs_rel_path,
            "strict_fixed_doc_folders": strict_fixed_doc_folders,
            "sync_uploads_to_disk": sync_uploads_to_disk,
        },
        headers=admin_hdr,
    )
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# 1. INV-JAIL-01: 503 workspace_root_unconfigured takes precedence before 403
# ---------------------------------------------------------------------------


def test_inv_jail_01_503_precedes_403_when_workspace_root_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _create_master_project(client, CHILD_ALPHA, admin_hdr)

        pm = seed_account(
            "pm_unbound_503",
            password=USER_PW,
            role_preset="pm",
            allowed_projects=[CHILD_ALPHA],
        )
        pm_hdr = _bearer(pm["token"])

        checks = [
            ("GET", f"/graphify/workspace-roots?project_id={CHILD_ALPHA}", None),
            ("GET", f"/graphify/workspace-browse?root_id=project&project_id={CHILD_ALPHA}", None),
            ("GET", f"/sources/workspace/roots?project_id={CHILD_ALPHA}", None),
            ("GET", f"/sources/workspace/browse?root_id=project&project_id={CHILD_ALPHA}", None),
            (
                "POST",
                "/sources/doc-build/dry-run",
                {"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": ""},
            ),
            (
                "POST",
                "/sources/doc-build/jobs",
                {"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": ""},
            ),
        ]
        for method, url, payload in checks:
            resp = (
                client.get(url, headers=pm_hdr)
                if method == "GET"
                else client.post(url, json=payload, headers=pm_hdr)
            )
            assert resp.status_code == 503, f"{method} {url}: {resp.status_code} {resp.text}"
            assert _error_code(resp) == "workspace_root_unconfigured"


# ---------------------------------------------------------------------------
# 2. INV-JAIL-02: Unbound non-admin project fails closed (403)
# ---------------------------------------------------------------------------


def test_inv_jail_02_unbound_non_admin_fails_closed_403(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root, _, _ = _make_program_workspace(tmp_path)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _create_master_project(client, CHILD_ALPHA, admin_hdr)

        pm = seed_account(
            "pm_unbound_403",
            password=USER_PW,
            role_preset="pm",
            allowed_projects=[CHILD_ALPHA],
        )
        pm_hdr = _bearer(pm["token"])

        checks = [
            ("GET", f"/graphify/workspace-roots?project_id={CHILD_ALPHA}", None),
            ("GET", f"/graphify/workspace-browse?root_id=primary&project_id={CHILD_ALPHA}", None),
            ("GET", f"/sources/workspace/roots?project_id={CHILD_ALPHA}", None),
            ("GET", f"/sources/workspace/browse?root_id=primary&project_id={CHILD_ALPHA}", None),
            (
                "POST",
                "/sources/doc-build/dry-run",
                {"project_id": CHILD_ALPHA, "root_id": "primary", "rel_path": ""},
            ),
            (
                "POST",
                "/sources/doc-build/jobs",
                {"project_id": CHILD_ALPHA, "root_id": "primary", "rel_path": ""},
            ),
        ]
        for method, url, payload in checks:
            resp = (
                client.get(url, headers=pm_hdr)
                if method == "GET"
                else client.post(url, json=payload, headers=pm_hdr)
            )
            assert resp.status_code == 403, f"{method} {url}: {resp.status_code} {resp.text}"
            assert _error_code(resp) == "project_workspace_not_bound"

        # Admin can still inspect global roots even for unbound projects
        r_admin_roots = client.get(f"/graphify/workspace-roots?project_id={CHILD_ALPHA}", headers=admin_hdr)
        assert r_admin_roots.status_code == 200, r_admin_roots.text
        assert r_admin_roots.json()["roots"][0]["root_id"] == "primary"


# ---------------------------------------------------------------------------
# 3. INV-JAIL-04: Admin bind + idempotent 1-click scaffold; non-admin 403
# ---------------------------------------------------------------------------


def test_inv_jail_04_admin_bind_and_idempotent_scaffold_vs_non_admin_403(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root, _, _ = _make_program_workspace(tmp_path)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _create_master_project(client, CHILD_ALPHA, admin_hdr)
        _create_master_project(client, CHILD_BETA, admin_hdr)

        pm = seed_account("pm_alpha_mgr", password=USER_PW, role_preset="pm", allowed_projects=[CHILD_ALPHA])
        pm_hdr = _bearer(pm["token"])

        # Non-admin denied on bind & scaffold
        r_non_adm_bind = client.patch(
            f"/master/projects/{CHILD_ALPHA}",
            json={
                "parent_program": PARENT_PROGRAM,
                "workspace_root_id": "primary",
                "workspace_rel_path": f"{PARENT_PROGRAM}/{CHILD_ALPHA}",
            },
            headers=pm_hdr,
        )
        assert r_non_adm_bind.status_code == 403, r_non_adm_bind.text

        r_non_adm_scaf = client.post(
            f"/master/projects/{CHILD_ALPHA}/scaffold-workspace",
            json={"workspace_rel_path": f"{PARENT_PROGRAM}/{CHILD_ALPHA}"},
            headers=pm_hdr,
        )
        assert r_non_adm_scaf.status_code == 403, r_non_adm_scaf.text

        # Admin binds child-alpha & child-beta
        alpha_bind = _bind_project(
            client,
            CHILD_ALPHA,
            admin_hdr,
            workspace_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}",
            source_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}/source",
            docs_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}/document",
        )
        assert alpha_bind["workspace_bound"] is True
        assert alpha_bind["workspace_rel_path"] == f"{PARENT_PROGRAM}/{CHILD_ALPHA}"
        assert alpha_bind["strict_fixed_doc_folders"] == 1
        assert alpha_bind["sync_uploads_to_disk"] == 1

        beta_bind = _bind_project(
            client,
            CHILD_BETA,
            admin_hdr,
            workspace_rel_path=f"{PARENT_PROGRAM}/{CHILD_BETA}",
            source_rel_path=f"{PARENT_PROGRAM}/{CHILD_BETA}/source",
            docs_rel_path=f"{PARENT_PROGRAM}/{CHILD_BETA}/document",
        )
        assert beta_bind["workspace_bound"] is True

        # Reject invalid root-level or escaping bindings (spec §5.1 allows 400/403)
        r_root_bind = client.patch(
            f"/master/projects/{CHILD_ALPHA}",
            json={"workspace_rel_path": "."},
            headers=admin_hdr,
        )
        assert r_root_bind.status_code in (400, 403), r_root_bind.text

        r_esc_child = client.patch(
            f"/master/projects/{CHILD_ALPHA}",
            json={
                "workspace_rel_path": f"{PARENT_PROGRAM}/{CHILD_ALPHA}",
                "docs_rel_path": f"{PARENT_PROGRAM}/{CHILD_BETA}/document",
            },
            headers=admin_hdr,
        )
        assert r_esc_child.status_code == 403, r_esc_child.text

        # Pre-existing BRD file must survive scaffold untouched
        existing_brd = ws_root / PARENT_PROGRAM / CHILD_ALPHA / "document" / "01-requirements" / "alpha_brd.md"
        orig_bytes = existing_brd.read_bytes()

        # First 1-click scaffold creates source/ + document/01..11 + virtual folders + default doc target
        r_s1 = client.post(
            f"/master/projects/{CHILD_ALPHA}/scaffold-workspace",
            json={"branch": "main", "save_doc_target": True},
            headers=admin_hdr,
        )
        assert r_s1.status_code == 200, r_s1.text
        s1 = r_s1.json()
        assert str(ws_root) not in json.dumps(s1)
        alpha_docs_dir = ws_root / PARENT_PROGRAM / CHILD_ALPHA / "document"
        assert (ws_root / PARENT_PROGRAM / CHILD_ALPHA / "source").is_dir()
        for gid in FIXED_ROOT_FOLDER_IDS:
            assert (alpha_docs_dir / gid).is_dir(), f"Missing taxonomy folder {gid}"
        assert existing_brd.read_bytes() == orig_bytes
        assert len(s1.get("created_virtual") or []) == 11
        assert s1.get("doc_build_target") is not None

        # Check virtual folders persisted
        r_fld = client.get(
            "/sources/folders",
            params={"project_id": CHILD_ALPHA, "branch": "main"},
            headers=pm_hdr,
        )
        assert r_fld.status_code == 200, r_fld.text
        folder_paths = {f["folder_path"] for f in r_fld.json()["folders"]}
        for gid in FIXED_ROOT_FOLDER_IDS:
            assert f"/{gid}" in folder_paths

        # Second 1-click scaffold is strictly idempotent
        r_s2 = client.post(
            f"/master/projects/{CHILD_ALPHA}/scaffold-workspace",
            json={"branch": "main", "save_doc_target": True},
            headers=admin_hdr,
        )
        assert r_s2.status_code == 200, r_s2.text
        s2 = r_s2.json()
        assert s2.get("created_virtual") == []
        assert len(s2.get("existing_virtual") or []) == 11
        assert s2.get("created_physical") == []
        assert existing_brd.read_bytes() == orig_bytes


# ---------------------------------------------------------------------------
# 4. INV-JAIL-03 & INV-JAIL-05: Single jailed root, escapes blocked, zero leak
# ---------------------------------------------------------------------------


def test_inv_jail_03_05_jailed_root_traversal_symlink_and_zero_prefix_leak(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root, extra_root, outside_dir = _make_program_workspace(tmp_path)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={
            "PB_PROJECT_WORKSPACE_ROOT": str(ws_root),
            "PB_EXTRA_WORKSPACE_ROOTS": str(extra_root),
        },
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _create_master_project(client, CHILD_ALPHA, admin_hdr)
        _create_master_project(client, CHILD_BETA, admin_hdr)
        _bind_project(
            client,
            CHILD_ALPHA,
            admin_hdr,
            workspace_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}",
            source_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}/source",
            docs_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}/document",
        )
        _bind_project(
            client,
            CHILD_BETA,
            admin_hdr,
            workspace_rel_path=f"{PARENT_PROGRAM}/{CHILD_BETA}",
            source_rel_path=f"{PARENT_PROGRAM}/{CHILD_BETA}/source",
            docs_rel_path=f"{PARENT_PROGRAM}/{CHILD_BETA}/document",
        )
        r_scaf = client.post(
            f"/master/projects/{CHILD_ALPHA}/scaffold-workspace",
            json={"branch": "main", "save_doc_target": True},
            headers=admin_hdr,
        )
        assert r_scaf.status_code == 200, r_scaf.text

        # Register a source with canonical root-relative path for leak check
        r_src = client.post(
            "/master/sources",
            json={
                "project_id": CHILD_ALPHA,
                "source_id": "web-fe",
                "display_name": "Web Frontend",
                "workspace_root_id": "primary",
                "workspace_rel_path": f"{PARENT_PROGRAM}/{CHILD_ALPHA}/source/web-fe",
                "workspace_subpath": f"{PARENT_PROGRAM}/{CHILD_ALPHA}/source/web-fe",
            },
            headers=admin_hdr,
        )
        assert r_src.status_code == 200, r_src.text

        pm = seed_account("pm_alpha_jailed", password=USER_PW, role_preset="pm", allowed_projects=[CHILD_ALPHA])
        pm_hdr = _bearer(pm["token"])

        def _assert_no_leak(text: str, label: str) -> None:
            for forbidden in (str(ws_root), str(extra_root), str(outside_dir), PARENT_PROGRAM, CHILD_BETA):
                assert forbidden not in text, f"Leak of {forbidden!r} in {label}: {text[:500]}"

        # Single jailed project root for source & docs
        r_g_roots = client.get(f"/graphify/workspace-roots?project_id={CHILD_ALPHA}", headers=pm_hdr)
        assert r_g_roots.status_code == 200, r_g_roots.text
        g_roots = r_g_roots.json()["roots"]
        assert len(g_roots) == 1
        assert g_roots[0]["root_id"] == "project"
        _assert_no_leak(r_g_roots.text, "graphify/workspace-roots")

        r_s_roots = client.get(f"/sources/workspace/roots?project_id={CHILD_ALPHA}", headers=pm_hdr)
        assert r_s_roots.status_code == 200, r_s_roots.text
        s_roots = r_s_roots.json()["roots"]
        assert len(s_roots) == 1
        assert s_roots[0]["root_id"] == "project"
        _assert_no_leak(r_s_roots.text, "sources/workspace/roots")

        # Valid jailed browse sees only web-fe / api-be (symlink link_to_beta excluded)
        r_g_browse = client.get(
            f"/graphify/workspace-browse?root_id=project&rel_path=&project_id={CHILD_ALPHA}",
            headers=pm_hdr,
        )
        assert r_g_browse.status_code == 200, r_g_browse.text
        names = {e["name"] for e in r_g_browse.json()["entries"]}
        assert {"web-fe", "api-be"}.issubset(names)
        assert "link_to_beta" not in names
        _assert_no_leak(r_g_browse.text, "graphify/workspace-browse")

        # Valid jailed docs browse hides symlink link_to_outside
        r_d_browse = client.get(
            f"/sources/workspace/browse?root_id=project&rel_path=&project_id={CHILD_ALPHA}",
            headers=pm_hdr,
        )
        assert r_d_browse.status_code == 200, r_d_browse.text
        d_names = {e["name"] for e in r_d_browse.json()["entries"]}
        assert "01-requirements" in d_names
        assert "link_to_outside" not in d_names
        _assert_no_leak(r_d_browse.text, "sources/workspace/browse")

        # Traversal, symlink escape, alternate root_id=primary/extra_1 -> 403!
        for bad_root, bad_rel in (
            ("project", f"../{CHILD_BETA}"),
            ("project", f"../../{PARENT_PROGRAM}/{CHILD_BETA}"),
            ("project", "link_to_beta"),
            ("primary", ""),
            ("extra_1", ""),
        ):
            rg = client.get(
                "/graphify/workspace-browse",
                params={"root_id": bad_root, "rel_path": bad_rel, "project_id": CHILD_ALPHA},
                headers=pm_hdr,
            )
            assert rg.status_code == 403, (
                f"graphify browse ({bad_root}, {bad_rel}): expected 403, got {rg.status_code}: {rg.text}"
            )
            _assert_no_leak(rg.text, f"graphify-denied-{bad_root}-{bad_rel}")

        # Sibling name inside jailed root does not exist -> 400 not_directory (zero sibling-existence oracle)
        rg_sib = client.get(
            "/graphify/workspace-browse",
            params={"root_id": "project", "rel_path": CHILD_BETA, "project_id": CHILD_ALPHA},
            headers=pm_hdr,
        )
        assert rg_sib.status_code == 400, rg_sib.text
        assert _error_code(rg_sib) == "not_directory"

        for bad_root, bad_rel in (
            ("project", f"../{CHILD_BETA}"),
            ("project", "link_to_outside"),
            ("primary", ""),
            ("extra_1", ""),
        ):
            rd = client.get(
                "/sources/workspace/browse",
                params={"root_id": bad_root, "rel_path": bad_rel, "project_id": CHILD_ALPHA},
                headers=pm_hdr,
            )
            assert rd.status_code == 403, (
                f"sources browse ({bad_root}, {bad_rel}): expected 403, got {rd.status_code}: {rd.text}"
            )
            _assert_no_leak(rd.text, f"sources-denied-{bad_root}-{bad_rel}")

        rd_sib = client.get(
            "/sources/workspace/browse",
            params={"root_id": "project", "rel_path": CHILD_BETA, "project_id": CHILD_ALPHA},
            headers=pm_hdr,
        )
        assert rd_sib.status_code == 400, rd_sib.text
        assert _error_code(rd_sib) == "not_directory"

        # Preview, targets, topology, workspace-binding, sources & jobs leak zero parent/sibling/host paths
        r_prev = client.post(
            "/graphify/workspace-preview",
            json={"root_id": "project", "rel_path": "web-fe", "project_id": CHILD_ALPHA},
            headers=pm_hdr,
        )
        assert r_prev.status_code == 200, r_prev.text
        _assert_no_leak(r_prev.text, "graphify/workspace-preview")

        r_tgt = client.get(f"/sources/doc-build/targets?project_id={CHILD_ALPHA}", headers=pm_hdr)
        assert r_tgt.status_code == 200, r_tgt.text
        _assert_no_leak(r_tgt.text, "doc-build/targets")

        r_topo = client.get(f"/master/topology?project_id={CHILD_ALPHA}", headers=pm_hdr)
        assert r_topo.status_code == 200, r_topo.text
        _assert_no_leak(r_topo.text, "master/topology")

        r_bind_get = client.get(f"/master/projects/{CHILD_ALPHA}/workspace-binding", headers=pm_hdr)
        assert r_bind_get.status_code == 200, r_bind_get.text
        assert r_bind_get.json()["workspace_bound"] is True
        _assert_no_leak(r_bind_get.text, "workspace-binding")

        r_sources = client.get(f"/master/sources?project_id={CHILD_ALPHA}", headers=pm_hdr)
        assert r_sources.status_code == 200, r_sources.text
        src_item = r_sources.json()["sources"][0]
        assert src_item["workspace_root_id"] == "project"
        assert src_item["workspace_rel_path"] == "web-fe"
        _assert_no_leak(r_sources.text, "master/sources")

        # Also test non-admin dry-run & jobs contain zero prefix leaks
        r_dry = client.post(
            "/sources/doc-build/dry-run",
            json={"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": ""},
            headers=pm_hdr,
        )
        assert r_dry.status_code == 200, r_dry.text
        _assert_no_leak(r_dry.text, "doc-build/dry-run")

        r_jobs = client.get(f"/sources/doc-build/jobs?project_id={CHILD_ALPHA}", headers=pm_hdr)
        assert r_jobs.status_code == 200, r_jobs.text
        _assert_no_leak(r_jobs.text, "doc-build/jobs")

        r_gjobs = client.get(f"/graphify/build-jobs?project_id={CHILD_ALPHA}", headers=pm_hdr)
        assert r_gjobs.status_code == 200, r_gjobs.text
        _assert_no_leak(r_gjobs.text, "graphify/build-jobs")


# ---------------------------------------------------------------------------
# 5. INV-UPL-01..04: Strict Fixed Folders, Auto-Sync & Atomic Symlink-Safe Disk Write
# ---------------------------------------------------------------------------


def test_inv_upl_01_02_strict_fixed_folder_and_doc_role_alignment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root, _, _ = _make_program_workspace(tmp_path)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _create_master_project(client, CHILD_ALPHA, admin_hdr)
        _bind_project(
            client,
            CHILD_ALPHA,
            admin_hdr,
            workspace_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}",
            source_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}/source",
            docs_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}/document",
            strict_fixed_doc_folders=True,
            sync_uploads_to_disk=True,
        )
        ba = seed_account("ba_upl_alpha", password=USER_PW, role_preset="ba", allowed_projects=[CHILD_ALPHA])
        ba_hdr = _bearer(ba["token"])

        # Bound child-alpha rejects '/' and '/custom' and traversal with 400 invalid_fixed_folder
        for bad_folder in ("/", "/custom", "/docs", "/01-requirements/../secret"):
            r_bad = client.post(
                "/sources/upload",
                files={"file": ("note.md", b"# Bad Folder\nContent\n", "text/markdown")},
                data={"project_id": CHILD_ALPHA, "branch": "main", "folder_path": bad_folder, "doc_role": "general"},
                headers=ba_hdr,
            )
            assert r_bad.status_code == 400, f"{bad_folder}: {r_bad.status_code} {r_bad.text}"
            assert _error_code(r_bad) == "invalid_fixed_folder"

        # Uploading to /01-requirements with mismatched doc_role='runbook' auto-aligns role & sets doc_role_aligned=True
        r_ok = client.post(
            "/sources/upload",
            files={"file": ("spec_alpha.md", b"# Spec Alpha\nRequirement details.\n", "text/markdown")},
            data={
                "project_id": CHILD_ALPHA,
                "branch": "main",
                "folder_path": "/01-requirements",
                "doc_role": "runbook",
            },
            headers=ba_hdr,
        )
        assert r_ok.status_code == 200, r_ok.text
        body = r_ok.json()
        assert body["folder_path"] == "/01-requirements"
        assert body["doc_group"] == "01-requirements"
        assert body["doc_role_aligned"] is True
        assert body["disk_synced"] is True
        assert body["disk_rel_path"] == "01-requirements/spec_alpha.md"
        assert str(ws_root) not in r_ok.text
        assert PARENT_PROGRAM not in r_ok.text

        written_file = ws_root / PARENT_PROGRAM / CHILD_ALPHA / "document" / "01-requirements" / "spec_alpha.md"
        assert written_file.is_file()
        assert written_file.read_bytes() == b"# Spec Alpha\nRequirement details.\n"

        # Legacy unregistered project (no master_projects binding) still allows '/' upload
        legacy_proj = "legacy-unreg-proj"
        leg_ba = seed_account("ba_legacy", password=USER_PW, role_preset="ba", allowed_projects=[legacy_proj])
        r_leg = client.post(
            "/sources/upload",
            files={"file": ("legacy_note.md", b"# Legacy Note\nRoot folder allowed.\n", "text/markdown")},
            data={"project_id": legacy_proj, "branch": "main", "folder_path": "/", "doc_role": "general"},
            headers=_bearer(leg_ba["token"]),
        )
        assert r_leg.status_code == 200, r_leg.text
        assert r_leg.json()["folder_path"] == "/"


def test_inv_upl_03_04_symlink_overwrite_blocked_and_unbound_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root, _, outside_dir = _make_program_workspace(tmp_path)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _create_master_project(client, CHILD_ALPHA, admin_hdr)
        _create_master_project(client, CHILD_BETA, admin_hdr)  # registered in master_projects, but NOT workspace-bound

        _bind_project(
            client,
            CHILD_ALPHA,
            admin_hdr,
            workspace_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}",
            source_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}/source",
            docs_rel_path=f"{PARENT_PROGRAM}/{CHILD_ALPHA}/document",
            strict_fixed_doc_folders=True,
            sync_uploads_to_disk=True,
        )

        ba_a = seed_account("ba_sym_a", password=USER_PW, role_preset="ba", allowed_projects=[CHILD_ALPHA])
        ba_b = seed_account("ba_unb_b", password=USER_PW, role_preset="ba", allowed_projects=[CHILD_BETA])

        # Pre-place symlink at destination pointing outside child-alpha
        target_outside = outside_dir / "secret.md"
        orig_secret = target_outside.read_bytes()
        req_dir = ws_root / PARENT_PROGRAM / CHILD_ALPHA / "document" / "01-requirements"
        req_dir.mkdir(parents=True, exist_ok=True)
        (req_dir / "evil_link.md").symlink_to(target_outside)

        r_sym = client.post(
            "/sources/upload",
            files={"file": ("evil_link.md", b"# Overwrite Attempt\nMalicious.\n", "text/markdown")},
            data={"project_id": CHILD_ALPHA, "branch": "main", "folder_path": "/01-requirements", "doc_role": "prd"},
            headers=_bearer(ba_a["token"]),
        )
        assert r_sym.status_code == 403, r_sym.text
        assert _error_code(r_sym) == "symlink_escape_blocked"
        # Outside symlink target MUST remain unmodified
        assert target_outside.read_bytes() == orig_secret

        # Admin is also jailed on disk writes (INV-UPL-04)
        r_adm_sym = client.post(
            "/sources/upload",
            files={"file": ("evil_link.md", b"# Admin Overwrite\nBlocked.\n", "text/markdown")},
            data={"project_id": CHILD_ALPHA, "branch": "main", "folder_path": "/01-requirements", "doc_role": "prd"},
            headers=admin_hdr,
        )
        assert r_adm_sym.status_code == 403, r_adm_sym.text
        assert _error_code(r_adm_sym) == "symlink_escape_blocked"
        assert target_outside.read_bytes() == orig_secret

        # Unbound registered project succeeds in DB with disk_synced=False, disk_sync_reason='project_workspace_not_bound'
        r_unb = client.post(
            "/sources/upload",
            files={"file": ("beta_unbound.md", b"# Unbound Upload\nStored in DB only.\n", "text/markdown")},
            data={"project_id": CHILD_BETA, "branch": "main", "folder_path": "/01-requirements", "doc_role": "prd"},
            headers=_bearer(ba_b["token"]),
        )
        assert r_unb.status_code == 200, r_unb.text
        unb_body = r_unb.json()
        assert unb_body["disk_synced"] is False
        assert unb_body["disk_sync_reason"] == "project_workspace_not_bound"
