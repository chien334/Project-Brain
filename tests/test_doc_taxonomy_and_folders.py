"""Comprehensive unit, security & API tests for GES 11-Group Document Taxonomy,
Dual Virtual + Physical Folder Scaffolding, Workspace Server Document Picker,
and Taxonomy/Subtree Filtering (`INV-DOC-01..08`).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import doc_folders, doc_taxonomy, doc_versioning

from ges_helpers import make_ges_client, rotate_admin_token, seed_account

USER_PW = "DocTaxPass!1234"
PROJECT_ID = "proj-tax-alpha"


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _bind_project_docs_ws(
    client: TestClient,
    admin_headers: Dict[str, str],
    project_id: str,
    ws_rel: str,
    *,
    docs_rel: str | None = None,
) -> None:
    tenant_manager.ensure_project_database(project_id, name=project_id)
    r = client.patch(
        f"/master/projects/{project_id}",
        json={
            "workspace_root_id": "primary",
            "workspace_rel_path": ws_rel,
            "docs_rel_path": docs_rel or ws_rel,
            "strict_fixed_doc_folders": False,
        },
        headers=admin_headers,
    )
    assert r.status_code == 200, f"Failed binding workspace for {project_id}: {r.status_code} {r.text}"


def _error_code(resp) -> str:
    body = resp.json()
    detail = body.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("error") or "")
    return str(detail or "")


def _make_env_and_actors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    configure_workspace: bool = True,
) -> Tuple[Path, Path]:
    ws_root = tmp_path / "workspace_root"
    outside_root = tmp_path / "outside_secret_dir"
    ws_root.mkdir(parents=True, exist_ok=True)
    outside_root.mkdir(parents=True, exist_ok=True)
    (outside_root / "secret.md").write_text("# Top Secret\nOutside root.\n", encoding="utf-8")

    if configure_workspace:
        monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", str(ws_root))
    else:
        monkeypatch.delenv("PB_PROJECT_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PB_EXTRA_WORKSPACE_ROOTS", raising=False)
    return ws_root, outside_root


def _seed_actors(client: TestClient, project_id: str = PROJECT_ID) -> Dict[str, Dict[str, str]]:
    admin_tok = rotate_admin_token(client, "pb_tok_admin")
    actors: Dict[str, Dict[str, str]] = {"admin": _bearer(admin_tok)}
    for role in ("pm", "tech_lead", "ba", "qc", "developer", "trainee"):
        acct = seed_account(
            f"{role}_user",
            password=USER_PW,
            role_preset=role,
            allowed_projects=[project_id],
        )
        actors[role] = _bearer(acct["token"])
    return actors


def _seed_doc_fixture(
    project_id: str,
    *,
    doc_key: str,
    filename: str,
    markdown: str,
    doc_role: str,
    folder_path: str,
    branch: str = "main",
    approval_status: str = "approved",
) -> Dict[str, Any]:
    return asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename=filename,
            markdown_content=markdown,
            project_id=project_id,
            branch=branch,
            author="ba_user",
            created_by_username="ba_user",
            doc_key=doc_key,
            doc_version="v1.0.0",
            scope="source",
            doc_role=doc_role,
            initial_status="active",
            title=filename,
            folder_path=folder_path,
            change_summary="Seeded fixture",
        )
    )


# ---------------------------------------------------------------------------
# 1. Pure Taxonomy Unit Tests (AC-TAX-01, AC-TAX-02)
# ---------------------------------------------------------------------------


def test_taxonomy_catalog_counts_aliases_and_backwards_compat():
    assert len(doc_taxonomy.DOC_GROUPS) == 11
    assert len(doc_taxonomy.ALL_DOC_GROUP_IDS) == 11
    assert len(doc_taxonomy.DOC_TYPES) == 36
    assert doc_taxonomy.LEGACY_ROLE_ALIASES == {"spec": "tech_spec"}
    assert len(doc_taxonomy.ALL_DOC_ROLE_IDS) == 37
    assert "spec" in doc_taxonomy.ALL_DOC_ROLE_IDS

    # Group 10: Client Q&A exact contract
    grp_map = {g["id"]: g for g in doc_taxonomy.DOC_GROUPS}
    assert grp_map["10-client-qa"]["folder_path"] == "/10-client-qa"
    assert set(grp_map["10-client-qa"]["roles"]) == {
        "qa_log",
        "clarification",
        "client_decision",
    }

    # All 11 legacy pre-existing doc_roles remain valid
    legacy_11 = {
        "general",
        "prd",
        "srs",
        "brd",
        "adr",
        "architecture",
        "api_contract",
        "spec",
        "test_plan",
        "release_notes",
        "runbook",
    }
    for role in legacy_11:
        assert doc_taxonomy.is_valid_doc_role(role) is True
        assert doc_taxonomy.normalize_doc_role(role, strict=True) == role

    # Alias resolution preserves DB value "spec" while mapping to 03-architecture
    assert doc_taxonomy.resolve_doc_group("spec") == "03-architecture"
    assert doc_taxonomy.default_folder_for_role("spec") == "/03-architecture"
    arch_roles = doc_taxonomy.get_roles_for_group("03-architecture")
    assert arch_roles == {"architecture", "adr", "api_contract", "tech_spec", "spec"}

    # Fallback and strict validation
    assert doc_taxonomy.resolve_doc_group("") == "11-general"
    assert doc_taxonomy.resolve_doc_group(None) == "11-general"
    assert doc_taxonomy.resolve_doc_group("totally_unknown_role") == "11-general"
    assert doc_taxonomy.normalize_doc_role("unknown_role", strict=False) == "general"
    with pytest.raises(ValueError):
        doc_taxonomy.normalize_doc_role("unknown_role", strict=True)

    # Virtual path normalization & strict rejection
    assert doc_taxonomy.normalize_virtual_folder_path(r"\02-design\\billing/") == "/02-design/billing"
    assert doc_taxonomy.normalize_virtual_folder_path("/") == "/"
    assert doc_taxonomy.normalize_virtual_folder_path("") == "/"
    assert doc_taxonomy.normalize_virtual_folder_path("/02-design/./sub//") == "/02-design/sub"
    for bad_path in (
        "../escape",
        "/02-design/../secret",
        "/02-design/bad\x00name",
        "/02-design/bad\nname",
        "/02-design/bad\x7fname",
        "C:\\Windows\\System32",
        "\\\\server\\share\\docs",
    ):
        assert doc_taxonomy.normalize_virtual_folder_path(bad_path, strict=False) == "/"
        with pytest.raises(ValueError):
            doc_taxonomy.normalize_virtual_folder_path(bad_path, strict=True)

    payload = doc_taxonomy.export_taxonomy_payload()
    assert payload["total_groups"] == 11
    assert payload["total_types"] == 36
    assert payload["total_doc_roles"] == 37
    assert payload["aliases"] == {"spec": "tech_spec"}
    assert len(payload["groups"]) == 11
    assert len(payload["types"]) == 36


@pytest.mark.parametrize(
    "rel_path,expected_group,expected_role",
    [
        # requirements
        ("requirements/BRD_v1.docx", "01-requirements", "brd"),
        ("requirements/PRD_checkout.md", "01-requirements", "prd"),
        ("requirements/US-42_login.md", "01-requirements", "user_story"),
        # design
        ("design/erd_billing.md", "02-design", "db_design"),
        ("design/ui_ux_wireframe.fig", "02-design", "ui_ux_design"),
        ("design/screen_spec_home.md", "02-design", "screen_spec"),
        ("design/system_design_hld.md", "02-design", "system_design"),
        # api / architecture
        ("api/openapi_v3.yaml", "03-architecture", "api_contract"),
        ("adr/ADR-004_postgres.md", "03-architecture", "adr"),
        ("specs/tech_spec_sync.md", "03-architecture", "tech_spec"),
        ("arch/topology_diagram.md", "03-architecture", "architecture"),
        # development
        ("dev/coding_guideline.md", "04-development", "coding_guideline"),
        ("dev/local_setup.md", "04-development", "setup_guide"),
        ("dev/module_billing.md", "04-development", "module_doc"),
        # checklist / testing-qa
        ("qa/release_checklist.xlsx", "05-testing-qa", "checklist"),
        ("qa/TC-101_auth.md", "05-testing-qa", "test_case"),
        ("qa/uat_report.xlsx", "05-testing-qa", "uat_report"),
        ("qa/test_plan_sprint1.md", "05-testing-qa", "test_plan"),
        # user-guide
        ("docs/user_guide_v1.pdf", "06-user-guide", "user_guide"),
        ("docs/admin_guide.md", "06-user-guide", "admin_guide"),
        ("docs/onboarding.md", "06-user-guide", "onboarding_guide"),
        ("docs/faq.md", "06-user-guide", "faq"),
        # operations
        ("ops/runbook_incident.md", "07-operations", "runbook"),
        ("ops/deploy_helm.md", "07-operations", "deployment_guide"),
        ("ops/release_notes_v3.md", "07-operations", "release_notes"),
        # security
        ("security/pentest_audit_report.pdf", "08-security-compliance", "audit_report"),
        ("security/infosec_policy.md", "08-security-compliance", "security_policy"),
        # project management
        ("pm/meeting_minutes.md", "09-project-management", "meeting_notes"),
        ("pm/handover_notes.md", "09-project-management", "handover"),
        ("pm/project_plan_q4.xlsx", "09-project-management", "project_plan"),
        # client-qa
        ("client-qa/clarification_log.md", "10-client-qa", "clarification"),
        ("client-qa/qa_log.xlsx", "10-client-qa", "qa_log"),
        ("client-qa/client_decision_log.md", "10-client-qa", "client_decision"),
        # general fallback
        ("misc/notes_12345.txt", "11-general", "general"),
    ],
)
def test_auto_classify_document_across_all_11_groups(
    rel_path: str, expected_group: str, expected_role: str
):
    result = doc_taxonomy.auto_classify_document(rel_path)
    assert result["suggested_doc_group"] == expected_group
    assert result["suggested_doc_role"] == expected_role
    assert result["suggested_folder_path"] == f"/{expected_group}"
    assert 0.0 < float(result["confidence"]) <= 1.0
    if expected_group == "11-general":
        assert result["matched_rule"] == "fallback:general"
        assert result["confidence"] == 0.25

    # Separate (dir, filename) invocation produces identical result
    parts = rel_path.rsplit("/", 1)
    if len(parts) == 2:
        by_pair = doc_taxonomy.auto_classify_document(parts[0], parts[1])
        assert by_pair == result


def test_get_sources_taxonomy_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    _make_env_and_actors(monkeypatch, tmp_path)
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        actors = _seed_actors(client)
        r = client.get("/sources/taxonomy", headers=actors["developer"])
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "ok"
        assert body["total_groups"] == 11
        assert body["total_types"] == 36
        assert body["total_doc_roles"] == 37
        assert body["aliases"] == {"spec": "tech_spec"}
        assert len(body["groups"]) == 11
        assert len(body["types"]) == 36


# ---------------------------------------------------------------------------
# 2. Dual Virtual + Physical Folder Scaffolding & Security (INV-DOC-01..06)
# ---------------------------------------------------------------------------


def test_dual_folder_scaffold_idempotent_preserve_files_and_virtual_delete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    ws_root, _ = _make_env_and_actors(monkeypatch, tmp_path, configure_workspace=True)
    target_phys = ws_root / "acme" / "docs"
    keep_dir = target_phys / "01-requirements"
    keep_dir.mkdir(parents=True, exist_ok=True)
    keep_file = keep_dir / "existing_brd.md"
    keep_bytes = b"# Existing BRD\nMust NEVER be overwritten or deleted.\n"
    keep_file.write_bytes(keep_bytes)

    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        actors = _seed_actors(client)
        _bind_project_docs_ws(client, actors["admin"], PROJECT_ID, "acme", docs_rel="acme/docs")

        # Verify DB schema table and index exist
        with tenant_context(PROJECT_ID, "main"):
            ensure_doc_versioning_tables()
            tbl = db.fetchone(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='project_doc_folders'"
            )
            idx = db.fetchone(
                "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_proj_doc_folders_lookup'"
            )
            assert tbl is not None
            assert idx is not None

        # First scaffold: 11 standard groups x (1 + 2 sub-modules) = 33 folders
        r1 = client.post(
            "/sources/folders/scaffold",
            json={
                "project_id": PROJECT_ID,
                "branch": "main",
                "sub_modules": ["web-frontend", "billing-api"],
                "create_physical": True,
                "root_id": "project",
                "rel_path": "",
            },
            headers=actors["ba"],
        )
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert len(b1["created_virtual"]) == 33
        assert b1["existing_virtual"] == []
        # 01-requirements already existed physically; remaining 32 created
        assert len(b1["created_physical"]) == 32
        assert len(b1["existing_physical"]) == 1
        assert str(ws_root) not in json.dumps(b1)
        assert keep_file.read_bytes() == keep_bytes
        for gid in doc_taxonomy.ALL_DOC_GROUP_IDS:
            assert (target_phys / gid).is_dir()
            assert (target_phys / gid / "web-frontend").is_dir()
            assert (target_phys / gid / "billing-api").is_dir()

        # Second scaffold run: strictly idempotent
        r2 = client.post(
            "/sources/folders/scaffold",
            json={
                "project_id": PROJECT_ID,
                "branch": "main",
                "sub_modules": ["web-frontend", "billing-api"],
                "create_physical": True,
                "root_id": "project",
                "rel_path": "",
            },
            headers=actors["ba"],
        )
        assert r2.status_code == 200, r2.text
        b2 = r2.json()
        assert b2["created_virtual"] == []
        assert len(b2["existing_virtual"]) == 33
        assert b2["created_physical"] == []
        assert len(b2["existing_physical"]) == 33
        assert keep_file.read_bytes() == keep_bytes

        # GET /sources/folders includes empty virtual folders & zero raw OS path leakage
        r_list = client.get(
            "/sources/folders",
            params={"project_id": PROJECT_ID, "branch": "main"},
            headers=actors["developer"],
        )
        assert r_list.status_code == 200, r_list.text
        assert str(ws_root) not in r_list.text
        folder_map = {f["folder_path"]: f for f in r_list.json()["folders"]}
        assert "/02-design/web-frontend" in folder_map
        assert folder_map["/02-design/web-frontend"]["doc_count"] == 0
        assert folder_map["/02-design/web-frontend"]["has_physical"] is True

        # Create a virtual-only custom folder
        r_custom = client.post(
            "/sources/folders",
            json={
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_path": "/10-client-qa/sprint-5",
                "label": "Sprint 5 Q&A",
                "doc_group": "10-client-qa",
                "create_physical": False,
            },
            headers=actors["qc"],
        )
        assert r_custom.status_code == 201, r_custom.text
        assert r_custom.json()["virtual_only"] is True
        assert r_custom.json()["physical_created"] is False

        # Delete empty virtual folder with physical link: DB row removed, physical dir untouched!
        r_del = client.delete(
            "/sources/folders",
            params={
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_path": "/01-requirements/web-frontend",
            },
            headers=actors["ba"],
        )
        assert r_del.status_code == 200, r_del.text
        assert r_del.json()["physical_untouched"] is True
        assert (target_phys / "01-requirements" / "web-frontend").is_dir()
        assert keep_file.read_bytes() == keep_bytes

        # Delete non-existent folder -> 404
        r_missing = client.delete(
            "/sources/folders",
            params={
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_path": "/01-requirements/does-not-exist",
            },
            headers=actors["ba"],
        )
        assert r_missing.status_code == 404

        # Parent folder with child folders refuses non-recursive delete -> 409
        r_has_children = client.delete(
            "/sources/folders",
            params={
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_path": "/01-requirements",
            },
            headers=actors["ba"],
        )
        assert r_has_children.status_code == 409

        # Seed a doc under /02-design/billing-api -> delete returns 409 even with recursive=True
        _seed_doc_fixture(
            PROJECT_ID,
            doc_key="billing_erd",
            filename="billing_erd.md",
            markdown="# Billing ERD\nTables and keys.\n",
            doc_role="db_design",
            folder_path="/02-design/billing-api",
        )
        r_non_empty = client.delete(
            "/sources/folders",
            params={
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_path": "/02-design/billing-api",
                "recursive": True,
            },
            headers=actors["ba"],
        )
        assert r_non_empty.status_code == 409
        assert _error_code(r_non_empty) == "folder_not_empty"


def test_folder_scaffold_unconfigured_root_returns_503_with_zero_orphan_db_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    _make_env_and_actors(monkeypatch, tmp_path, configure_workspace=False)
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        actors = _seed_actors(client)

        r_scaf = client.post(
            "/sources/folders/scaffold",
            json={
                "project_id": PROJECT_ID,
                "branch": "main",
                "create_physical": True,
                "root_id": "primary",
                "rel_path": "acme/docs",
            },
            headers=actors["admin"],
        )
        assert r_scaf.status_code == 503, r_scaf.text
        assert _error_code(r_scaf) == "workspace_root_unconfigured"

        # 0 orphan rows written into project_doc_folders
        with tenant_context(PROJECT_ID, "main"):
            ensure_doc_versioning_tables()
            cnt = db.fetchone(
                "SELECT COUNT(*) AS cnt FROM project_doc_folders WHERE project_id = ?",
                (PROJECT_ID,),
            )
            assert int((cnt or {}).get("cnt") or 0) == 0

        r_create = client.post(
            "/sources/folders",
            json={
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_path": "/02-design/orphan-check",
                "create_physical": True,
                "root_id": "primary",
                "rel_path": "acme/docs",
            },
            headers=actors["admin"],
        )
        assert r_create.status_code == 503
        assert _error_code(r_create) == "workspace_root_unconfigured"
        with tenant_context(PROJECT_ID, "main"):
            cnt2 = db.fetchone(
                "SELECT COUNT(*) AS cnt FROM project_doc_folders WHERE project_id = ?",
                (PROJECT_ID,),
            )
            assert int((cnt2 or {}).get("cnt") or 0) == 0

        # Workspace routes also fail closed with 503
        assert client.get("/sources/workspace/roots", headers=actors["admin"]).status_code == 503
        assert (
            client.get(
                "/sources/workspace/browse",
                params={"root_id": "primary", "rel_path": ""},
                headers=actors["admin"],
            ).status_code
            == 503
        )
        assert (
            client.post(
                "/sources/workspace/scan-docs",
                json={"root_id": "primary", "rel_path": "", "project_id": PROJECT_ID},
                headers=actors["admin"],
            ).status_code
            == 503
        )
        assert (
            client.post(
                "/sources/folder-scan",
                json={"folder_path": str(tmp_path), "project_id": PROJECT_ID},
                headers=actors["admin"],
            ).status_code
            == 503
        )


def test_security_blocks_symlinks_traversal_control_chars_dotdirs_and_sensitive_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    ws_root, outside_root = _make_env_and_actors(monkeypatch, tmp_path, configure_workspace=True)
    proj_dir = ws_root / "sec_proj"
    docs_dir = proj_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "valid_prd.md").write_text("# Valid PRD\nSafe doc.\n", encoding="utf-8")
    (docs_dir / ".env").write_text("SECRET_KEY=topsecret\n", encoding="utf-8")
    (docs_dir / ".env.local").write_text("DB_PASS=hidden\n", encoding="utf-8")
    (docs_dir / "id_rsa.pem").write_text("PRIVATE KEY\n", encoding="utf-8")
    (docs_dir / "secrets.json").write_text('{"tok":"x"}\n', encoding="utf-8")
    (docs_dir / "app.db").write_bytes(b"SQLite format 3\x00")
    for blocked in (".git", ".ssh", ".aws", "node_modules"):
        bdir = docs_dir / blocked
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "config.md").write_text("hidden\n", encoding="utf-8")

    # Symlinks: live outside link, live inside link, dangling link
    live_dir_link = docs_dir / "escape_dir_link"
    live_dir_link.symlink_to(outside_root)
    live_file_link = docs_dir / "escape_file.md"
    live_file_link.symlink_to(outside_root / "secret.md")
    dangling_link = docs_dir / "dangling_link"
    dangling_link.symlink_to(ws_root / "nonexistent_target_xyz")
    inside_target = docs_dir / "real_sub"
    inside_target.mkdir()
    (inside_target / "ok.md").write_text("# Inside\n", encoding="utf-8")
    inside_link = docs_dir / "01-requirements"
    inside_link.symlink_to(inside_target)

    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        actors = _seed_actors(client)

        # Browse masks sensitive files, dotdirs, and symlinks; zero raw OS path leakage
        r_br = client.get(
            "/sources/workspace/browse",
            params={"root_id": "primary", "rel_path": "sec_proj/docs", "include_files": True},
            headers=actors["admin"],
        )
        assert r_br.status_code == 200, r_br.text
        assert str(ws_root) not in r_br.text
        dir_names = {d["name"] for d in r_br.json()["directories"]}
        file_names = {f["name"] for f in r_br.json()["files"]}
        assert "real_sub" in dir_names
        assert not (dir_names & {".git", ".ssh", ".aws", "node_modules", "escape_dir_link", "dangling_link", "01-requirements"})
        assert file_names == {"valid_prd.md"}

        # Scan skips sensitive files & symlinks accurately
        r_sc = client.post(
            "/sources/workspace/scan-docs",
            json={"root_id": "primary", "rel_path": "sec_proj/docs", "project_id": PROJECT_ID},
            headers=actors["admin"],
        )
        assert r_sc.status_code == 200, r_sc.text
        assert str(ws_root) not in r_sc.text
        sc_body = r_sc.json()
        rels = {f["relative_path"] for f in sc_body["files"]}
        assert "valid_prd.md" in rels
        assert "real_sub/ok.md" in rels
        assert not any(
            bad in r for r in rels for bad in (".env", ".pem", "secrets.json", "app.db", ".git", ".ssh", "escape_", "dangling_")
        )
        assert sc_body["skipped_sensitive"] >= 4
        assert sc_body["skipped_symlinks"] >= 3

        # Direct symlink traversal blocked (live outside, live inside, dangling)
        for bad_rel in ("sec_proj/docs/escape_dir_link", "sec_proj/docs/01-requirements", "sec_proj/docs/dangling_link"):
            r_b = client.get(
                "/sources/workspace/browse",
                params={"root_id": "primary", "rel_path": bad_rel},
                headers=actors["admin"],
            )
            assert r_b.status_code == 403, f"{bad_rel}: {r_b.status_code} {r_b.text}"
            assert _error_code(r_b) == "symlink_escape_blocked"

        # Physical scaffold refuses pre-existing symlink (both live inside and dangling)
        r_scaf_sym = client.post(
            "/sources/folders/scaffold",
            json={
                "project_id": PROJECT_ID,
                "groups": ["01-requirements"],
                "create_physical": True,
                "root_id": "primary",
                "rel_path": "sec_proj/docs",
            },
            headers=actors["admin"],
        )
        assert r_scaf_sym.status_code == 403, r_scaf_sym.text
        assert _error_code(r_scaf_sym) == "symlink_escape_blocked"

        r_create_dangling = client.post(
            "/sources/folders",
            json={
                "project_id": PROJECT_ID,
                "folder_path": "/dangling_link",
                "create_physical": True,
                "root_id": "primary",
                "rel_path": "sec_proj/docs",
            },
            headers=actors["admin"],
        )
        assert r_create_dangling.status_code == 403, r_create_dangling.text
        assert _error_code(r_create_dangling) == "symlink_escape_blocked"

        # Import blocks live file symlink and dangling symlink
        for bad_file in ("escape_file.md", "dangling_link"):
            r_imp_sym = client.post(
                "/sources/workspace/import-docs",
                json={
                    "root_id": "primary",
                    "rel_path": "sec_proj/docs",
                    "project_id": PROJECT_ID,
                    "selected_files": [{"relative_path": bad_file}],
                },
                headers=actors["admin"],
            )
            assert r_imp_sym.status_code == 403, f"{bad_file}: {r_imp_sym.status_code} {r_imp_sym.text}"
            assert _error_code(r_imp_sym) == "symlink_escape_blocked"

        # Traversal, control chars, dotdirs (.git, .env, .ssh) blocked (400)
        for bad_seg in ("..", "../outside_secret_dir", "sec_proj/\x00bad", "sec_proj/docs/.git", "sec_proj/docs/.env", "sec_proj/docs/.ssh"):
            r_bad_br = client.get(
                "/sources/workspace/browse",
                params={"root_id": "primary", "rel_path": bad_seg},
                headers=actors["admin"],
            )
            assert r_bad_br.status_code in (400, 403), f"{bad_seg!r}: {r_bad_br.status_code} {r_bad_br.text}"

        for bad_fp in ("/../escape", "/02-design/\x00evil", "/02-design/line\nbreak"):
            r_bad_fl = client.post(
                "/sources/folders",
                json={"project_id": PROJECT_ID, "folder_path": bad_fp},
                headers=actors["admin"],
            )
            assert r_bad_fl.status_code == 400, f"{bad_fp!r}: {r_bad_fl.text}"

        for bad_sub in ("../evil", ".git", ".env", ".ssh", "bad\x00sub"):
            r_bad_sub = client.post(
                "/sources/folders/scaffold",
                json={"project_id": PROJECT_ID, "groups": ["01-requirements"], "sub_modules": [bad_sub]},
                headers=actors["admin"],
            )
            assert r_bad_sub.status_code == 400, f"{bad_sub!r}: {r_bad_sub.text}"

        # Hardened legacy folder-scan blocks outside-root (403)
        r_out = client.post(
            "/sources/folder-scan",
            json={"folder_path": str(outside_root), "project_id": PROJECT_ID},
            headers=actors["admin"],
        )
        assert r_out.status_code == 403, r_out.text
        assert _error_code(r_out) == "path_outside_root"


# ---------------------------------------------------------------------------
# 3. Workspace Picker RBAC, Overrides, Routing Modes, SHA-256 Sync & Filtering
# ---------------------------------------------------------------------------


def test_workspace_rbac_routing_modes_overrides_and_sha256_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    ws_root, outside_root = _make_env_and_actors(monkeypatch, tmp_path, configure_workspace=True)
    src_dir = ws_root / "proj_docs"
    (src_dir / "design").mkdir(parents=True)
    (src_dir / "qa").mkdir(parents=True)
    (src_dir / "client-qa").mkdir(parents=True)
    erd_file = src_dir / "design" / "erd_billing.md"
    erd_file.write_text("# Billing ERD v1\nInitial schema.\n", encoding="utf-8")
    chk_file = src_dir / "qa" / "release_checklist.md"
    chk_file.write_text("# Release Checklist\n- [ ] Run regression\n", encoding="utf-8")
    cqa_file = src_dir / "client-qa" / "clarification_01.md"
    cqa_file.write_text("# Client Clarification\nTax rounding rule.\n", encoding="utf-8")

    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        actors = _seed_actors(client)
        _bind_project_docs_ws(client, actors["admin"], PROJECT_ID, "proj_docs")

        # RBAC: developer gets 403; ba, qc, admin get 200
        assert (
            client.get(
                "/sources/workspace/roots",
                params={"project_id": PROJECT_ID},
                headers=actors["developer"],
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/sources/workspace/browse",
                params={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
                headers=actors["developer"],
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/sources/workspace/scan-docs",
                json={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
                headers=actors["developer"],
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/sources/workspace/import-docs",
                json={
                    "root_id": "project",
                    "rel_path": "",
                    "project_id": PROJECT_ID,
                    "selected_files": [{"relative_path": "design/erd_billing.md"}],
                },
                headers=actors["developer"],
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/sources/folders",
                json={"project_id": PROJECT_ID, "folder_path": "/dev-denied"},
                headers=actors["developer"],
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/sources/folder-scan",
                json={"folder_path": str(src_dir), "project_id": PROJECT_ID},
                headers=actors["developer"],
            ).status_code
            == 403
        )

        for ok_role in ("ba", "qc", "admin"):
            eff_root = "primary" if ok_role == "admin" else "project"
            eff_rel = "proj_docs" if ok_role == "admin" else ""
            r_rt = client.get(
                "/sources/workspace/roots",
                params={"project_id": PROJECT_ID},
                headers=actors[ok_role],
            )
            assert r_rt.status_code == 200, f"{ok_role}: {r_rt.text}"
            assert str(ws_root) not in r_rt.text
            r_sc = client.post(
                "/sources/workspace/scan-docs",
                json={"root_id": eff_root, "rel_path": eff_rel, "project_id": PROJECT_ID},
                headers=actors[ok_role],
            )
            assert r_sc.status_code == 200, f"{ok_role}: {r_sc.text}"
            assert str(ws_root) not in r_sc.text

        # Custom-granted developer with docs:import_server gets 200
        dev_me = client.get("/auth/me", headers=actors["developer"]).json()["account"]
        granted_caps = list(set(dev_me["capabilities"]) | {"docs:import_server"})
        r_grant = client.put(
            "/admin/gateway/users/developer_user/permissions",
            json={"capabilities": granted_caps},
            headers=actors["admin"],
        )
        assert r_grant.status_code == 200, r_grant.text
        assert (
            client.get(
                "/sources/workspace/roots",
                params={"project_id": PROJECT_ID},
                headers=actors["developer"],
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/sources/workspace/scan-docs",
                json={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
                headers=actors["developer"],
            ).status_code
            == 200
        )

        # Initial scan reports sync_status == "new" for all 3 files
        sc1 = client.post(
            "/sources/workspace/scan-docs",
            json={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
            headers=actors["ba"],
        ).json()
        by_rel1 = {f["relative_path"]: f for f in sc1["files"]}
        assert by_rel1["design/erd_billing.md"]["sync_status"] == "new"
        assert by_rel1["design/erd_billing.md"]["suggested_doc_group"] == "02-design"
        assert by_rel1["qa/release_checklist.md"]["suggested_doc_role"] == "checklist"
        assert by_rel1["client-qa/clarification_01.md"]["suggested_doc_group"] == "10-client-qa"

        # Invalid per-file overrides & folder_mode rejected with 400
        r_bad_role = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "selected_files": [{"relative_path": "design/erd_billing.md", "doc_role": "not_a_role"}],
            },
            headers=actors["ba"],
        )
        assert r_bad_role.status_code == 400
        assert _error_code(r_bad_role) == "invalid_doc_role"

        r_bad_folder = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "selected_files": [{"relative_path": "design/erd_billing.md", "folder_path": "/../escape"}],
            },
            headers=actors["ba"],
        )
        assert r_bad_folder.status_code == 400
        assert _error_code(r_bad_folder) == "invalid_folder_path"

        r_bad_mode = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "folder_mode": "telepathic",
                "selected_files": [{"relative_path": "design/erd_billing.md"}],
            },
            headers=actors["ba"],
        )
        assert r_bad_mode.status_code == 400
        assert _error_code(r_bad_mode) == "invalid_folder_mode"

        # Import in "taxonomy" mode with per-file doc_role + folder_path override on erd_billing.md
        r_imp_tax = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_mode": "taxonomy",
                "selected_files": [
                    {
                        "relative_path": "design/erd_billing.md",
                        "doc_role": "system_design",
                        "folder_path": "/02-design/billing",
                    },
                    {"relative_path": "qa/release_checklist.md"},
                    {"relative_path": "client-qa/clarification_01.md"},
                ],
            },
            headers=actors["ba"],
        )
        assert r_imp_tax.status_code == 200, r_imp_tax.text
        imp_tax = r_imp_tax.json()
        assert imp_tax["imported"] == 3
        assert imp_tax["errors"] == []
        assert "/02-design/billing" in imp_tax["folders_created"]
        assert "/05-testing-qa" in imp_tax["folders_created"]
        assert "/10-client-qa" in imp_tax["folders_created"]

        docs_tax = client.get(
            "/sources/documents",
            params={"project_id": PROJECT_ID, "branch": "main"},
            headers=actors["ba"],
        ).json()["documents"]
        by_key = {d["doc_key"]: d for d in docs_tax}
        assert by_key["erd_billing"]["folder_path"] == "/02-design/billing"
        assert by_key["erd_billing"]["doc_role"] == "system_design"
        assert by_key["erd_billing"]["doc_group"] == "02-design"
        assert by_key["release_checklist"]["folder_path"] == "/05-testing-qa"
        assert by_key["release_checklist"]["doc_role"] == "checklist"
        assert by_key["clarification_01"]["folder_path"] == "/10-client-qa"
        assert by_key["clarification_01"]["doc_group"] == "10-client-qa"

        # Rescan shows unchanged; re-import skips unchanged
        sc2 = client.post(
            "/sources/workspace/scan-docs",
            json={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
            headers=actors["ba"],
        ).json()
        by_rel2 = {f["relative_path"]: f for f in sc2["files"]}
        assert by_rel2["design/erd_billing.md"]["sync_status"] == "unchanged"
        assert by_rel2["qa/release_checklist.md"]["sync_status"] == "unchanged"

        r_imp_same = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_mode": "taxonomy",
                "selected_files": [
                    {
                        "relative_path": "design/erd_billing.md",
                        "doc_role": "system_design",
                        "folder_path": "/02-design/billing",
                    }
                ],
            },
            headers=actors["ba"],
        )
        assert r_imp_same.status_code == 200, r_imp_same.text
        assert len(r_imp_same.json()["skipped_unchanged"]) == 1
        assert r_imp_same.json()["imported"] == 0

        # Modify file bytes -> rescan shows "modified" -> re-import creates v2!
        erd_file.write_text("# Billing ERD v2\nAdded invoice_lines table.\n", encoding="utf-8")
        sc3 = client.post(
            "/sources/workspace/scan-docs",
            json={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID},
            headers=actors["ba"],
        ).json()
        by_rel3 = {f["relative_path"]: f for f in sc3["files"]}
        assert by_rel3["design/erd_billing.md"]["sync_status"] == "modified"

        r_imp_v2 = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_mode": "taxonomy",
                "selected_files": [
                    {
                        "relative_path": "design/erd_billing.md",
                        "doc_role": "system_design",
                        "folder_path": "/02-design/billing",
                    }
                ],
            },
            headers=actors["ba"],
        )
        assert r_imp_v2.status_code == 200, r_imp_v2.text
        imp_v2 = r_imp_v2.json()
        assert imp_v2["updated_versions"] == 1
        assert imp_v2["uploaded"][0]["is_update"] is True
        assert imp_v2["uploaded"][0]["version"] in ("v2", "v2.0.0") or imp_v2["uploaded"][0]["version"].startswith("v2")

        # "preserve" routing mode on a separate project
        p_pres = "proj-mode-preserve"
        _bind_project_docs_ws(client, actors["admin"], p_pres, "proj_docs")
        pres_acct = seed_account("ba_pres", password=USER_PW, role_preset="ba", allowed_projects=[p_pres])
        r_pres = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": p_pres,
                "folder_mode": "preserve",
                "target_folder_path": "/mirror",
                "selected_files": [
                    {"relative_path": "design/erd_billing.md"},
                    {"relative_path": "qa/release_checklist.md"},
                ],
            },
            headers=_bearer(pres_acct["token"]),
        )
        assert r_pres.status_code == 200, r_pres.text
        pres_docs = client.get("/sources/documents", params={"project_id": p_pres}, headers=_bearer(pres_acct["token"])).json()["documents"]
        assert {d["folder_path"] for d in pres_docs} == {"/mirror/design", "/mirror/qa"}

        # "flat" routing mode on a separate project
        p_flat = "proj-mode-flat"
        _bind_project_docs_ws(client, actors["admin"], p_flat, "proj_docs")
        flat_acct = seed_account("ba_flat", password=USER_PW, role_preset="ba", allowed_projects=[p_flat])
        r_flat = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": p_flat,
                "folder_mode": "flat",
                "target_folder_path": "/inbox",
                "selected_files": [
                    {"relative_path": "design/erd_billing.md"},
                    {"relative_path": "qa/release_checklist.md"},
                ],
            },
            headers=_bearer(flat_acct["token"]),
        )
        assert r_flat.status_code == 200, r_flat.text
        flat_docs = client.get("/sources/documents", params={"project_id": p_flat}, headers=_bearer(flat_acct["token"])).json()["documents"]
        assert {d["folder_path"] for d in flat_docs} == {"/inbox"}

        # Hardened legacy /sources/folder-scan & /sources/ingest-folder
        r_leg_scan = client.post(
            "/sources/folder-scan",
            json={"folder_path": str(src_dir), "project_id": p_flat},
            headers=_bearer(flat_acct["token"]),
        )
        assert r_leg_scan.status_code == 200, r_leg_scan.text
        assert str(ws_root) not in r_leg_scan.text
        leg_files = {f["relative_path"]: f for f in r_leg_scan.json()["files"]}
        assert leg_files["design/erd_billing.md"]["doc_group"] == "02-design"

        r_leg_out = client.post(
            "/sources/ingest-folder",
            json={
                "local_folder_path": str(outside_root),
                "selected_files": ["secret.md"],
                "project_id": p_flat,
            },
            headers=_bearer(flat_acct["token"]),
        )
        assert r_leg_out.status_code == 403


def test_doc_group_and_subtree_folder_prefix_filtering_and_copilot_discovery(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    _make_env_and_actors(monkeypatch, tmp_path, configure_workspace=False)
    proj = "proj-filter-exact"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        ba = seed_account("ba_flt", password=USER_PW, role_preset="ba", allowed_projects=[proj])
        hdr = _bearer(ba["token"])

        _seed_doc_fixture(
            proj,
            doc_key="design_root",
            filename="design_root.md",
            markdown="# Design Root\nCore layout system.\n",
            doc_role="ui_ux_design",
            folder_path="/02-design",
        )
        _seed_doc_fixture(
            proj,
            doc_key="design_sub",
            filename="design_sub.md",
            markdown="# Design Sub\nBilling screen specs.\n",
            doc_role="screen_spec",
            folder_path="/02-design/billing",
        )
        _seed_doc_fixture(
            proj,
            doc_key="design_v2_sibling",
            filename="design_v2.md",
            markdown="# Design V2 Sibling\nMust NOT match /02-design prefix.\n",
            doc_role="system_design",
            folder_path="/02-design-v2",
        )
        _seed_doc_fixture(
            proj,
            doc_key="legacy_spec_doc",
            filename="legacy_spec.md",
            markdown="# Legacy Spec\nStored with doc_role=spec.\n",
            doc_role="spec",
            folder_path="/03-architecture",
        )
        _seed_doc_fixture(
            proj,
            doc_key="adr_001",
            filename="adr_001.md",
            markdown="# ADR 001\nDual dialect database choice.\n",
            doc_role="adr",
            folder_path="/03-architecture",
        )
        _seed_doc_fixture(
            proj,
            doc_key="qa_chk",
            filename="qa_chk.md",
            markdown="# QA Checklist\nSmoke verification checklist.\n",
            doc_role="checklist",
            folder_path="/05-testing-qa",
        )
        _seed_doc_fixture(
            proj,
            doc_key="client_qa_log",
            filename="client_qa_log.md",
            markdown="# Client QA Log\nResolved clarification questions.\n",
            doc_role="qa_log",
            folder_path="/10-client-qa",
        )

        # INV-DOC-08: Exact subtree boundary (/02-design excludes /02-design-v2)
        r_pref = client.get(
            "/sources/documents",
            params={"project_id": proj, "branch": "main", "folder_prefix": "/02-design"},
            headers=hdr,
        )
        assert r_pref.status_code == 200, r_pref.text
        pref_keys = {d["doc_key"] for d in r_pref.json()["documents"]}
        assert pref_keys == {"design_root", "design_sub"}
        assert "design_v2_sibling" not in pref_keys

        # INV-DOC-08: doc_group=03-architecture matches canonical + legacy "spec" alias
        r_grp = client.get(
            "/sources/documents",
            params={"project_id": proj, "branch": "main", "doc_group": "03-architecture"},
            headers=hdr,
        )
        assert r_grp.status_code == 200, r_grp.text
        grp_docs = r_grp.json()["documents"]
        assert {d["doc_key"] for d in grp_docs} == {"legacy_spec_doc", "adr_001"}
        assert all(d["doc_group"] == "03-architecture" for d in grp_docs)

        # Copilot POST /dms/discover filtering by doc_groups=["05-testing-qa", "10-client-qa"]
        r_disc = client.post(
            "/dms/discover",
            json={
                "project_id": proj,
                "branch": "main",
                "query": "",
                "doc_groups": ["05-testing-qa", "10-client-qa"],
            },
            headers=_bearer(admin_tok),
        )
        assert r_disc.status_code == 200, r_disc.text
        disc_matches = r_disc.json()["matches"]
        assert {m["doc_key"] for m in disc_matches} == {"qa_chk", "client_qa_log"}
        assert {m["doc_group"] for m in disc_matches} == {"05-testing-qa", "10-client-qa"}

        # Copilot POST /dms/discover with doc_group="03-architecture" includes spec alias
        r_disc_arch = client.post(
            "/dms/discover",
            json={
                "project_id": proj,
                "branch": "main",
                "query": "",
                "doc_group": "03-architecture",
            },
            headers=hdr,
        )
        assert r_disc_arch.status_code == 200, r_disc_arch.text
        assert {m["doc_key"] for m in r_disc_arch.json()["matches"]} == {"legacy_spec_doc", "adr_001"}

        # Copilot POST /dms/discover with folder_prefix="/02-design" excludes /02-design-v2
        r_disc_pref = client.post(
            "/dms/discover",
            json={
                "project_id": proj,
                "branch": "main",
                "query": "",
                "folder_prefix": "/02-design",
            },
            headers=hdr,
        )
        assert r_disc_pref.status_code == 200, r_disc_pref.text
        assert {m["doc_key"] for m in r_disc_pref.json()["matches"]} == {"design_root", "design_sub"}

        # Copilot GET /dms/my-accessible-docs filtering by doc_groups=["05-testing-qa", "10-client-qa"]
        r_acc = client.get(
            "/dms/my-accessible-docs",
            params=[
                ("project_id", proj),
                ("branch", "main"),
                ("doc_groups", "05-testing-qa"),
                ("doc_groups", "10-client-qa"),
            ],
            headers=hdr,
        )
        assert r_acc.status_code == 200, r_acc.text
        acc_docs = r_acc.json()["documents"]
        assert {d["doc_key"] for d in acc_docs} == {"qa_chk", "client_qa_log"}
        assert r_acc.json()["filtered_docs_count"] == 2


# ---------------------------------------------------------------------------
# 6. Hardening Regression Tests (F-01, F-02, F-03, F-04, F-07)
# ---------------------------------------------------------------------------


def test_f01_import_dedup_and_bounded_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """F-01: Collapse ./ and // aliases before dedup/limits; enforce file count and total bytes caps."""
    ws_root, _ = _make_env_and_actors(monkeypatch, tmp_path, configure_workspace=True)
    src_dir = ws_root / "harden_f01"
    src_dir.mkdir(parents=True)
    f_a = src_dir / "a.md"
    f_b = src_dir / "b.md"
    f_a.write_text("# Doc A\n" + ("A" * 120), encoding="utf-8")
    f_b.write_text("# Doc B\n" + ("B" * 120), encoding="utf-8")

    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        actors = _seed_actors(client, PROJECT_ID)
        _bind_project_docs_ws(client, actors["admin"], PROJECT_ID, "harden_f01")

        # Duplicate aliases collapse to ONE entry even when PB_MAX_IMPORT_FILES=1
        monkeypatch.setenv("PB_MAX_IMPORT_FILES", "1")
        monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB", "10")
        r_dup_ws = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "branch": "main",
                "folder_mode": "taxonomy",
                "selected_files": [
                    {"relative_path": "./a.md"},
                    {"relative_path": ".//a.md"},
                    {"relative_path": ".///./a.md"},
                ],
            },
            headers=actors["ba"],
        )
        assert r_dup_ws.status_code == 200, r_dup_ws.text
        assert r_dup_ws.json()["selected_count"] == 1
        assert r_dup_ws.json()["imported"] == 1

        r_dup_leg = client.post(
            "/sources/ingest-folder",
            json={
                "local_folder_path": str(src_dir),
                "selected_files": ["./a.md", ".//a.md", ".///a.md"],
                "project_id": PROJECT_ID,
                "branch": "main",
            },
            headers=actors["ba"],
        )
        assert r_dup_leg.status_code == 200, r_dup_leg.text
        assert r_dup_leg.json()["selected_count"] == 1

        # Distinct files exceeding PB_MAX_IMPORT_FILES -> 400 import_limit_exceeded
        r_lim_ws = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "branch": "main",
                "selected_files": [{"relative_path": "a.md"}, {"relative_path": "b.md"}],
            },
            headers=actors["ba"],
        )
        assert r_lim_ws.status_code == 400, r_lim_ws.text
        assert _error_code(r_lim_ws) == "import_limit_exceeded"

        r_lim_leg = client.post(
            "/sources/ingest-folder",
            json={
                "local_folder_path": str(src_dir),
                "selected_files": ["a.md", "b.md"],
                "project_id": PROJECT_ID,
                "branch": "main",
            },
            headers=actors["ba"],
        )
        assert r_lim_leg.status_code == 400, r_lim_leg.text
        assert _error_code(r_lim_leg) == "import_limit_exceeded"

        # Aggregate byte budget exceeded -> 413 import_total_bytes_exceeded
        monkeypatch.setenv("PB_MAX_IMPORT_FILES", "10")
        monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB", "0.00018")  # ~188 bytes (< 2 * ~128 bytes)
        r_tot_ws = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "branch": "main",
                "selected_files": [{"relative_path": "a.md"}, {"relative_path": "b.md"}],
            },
            headers=actors["ba"],
        )
        assert r_tot_ws.status_code == 413, r_tot_ws.text
        assert _error_code(r_tot_ws) == "import_total_bytes_exceeded"

        r_tot_leg = client.post(
            "/sources/ingest-folder",
            json={
                "local_folder_path": str(src_dir),
                "selected_files": ["a.md", "b.md"],
                "project_id": PROJECT_ID,
                "branch": "main",
            },
            headers=actors["ba"],
        )
        assert r_tot_leg.status_code == 413, r_tot_leg.text
        assert _error_code(r_tot_leg) == "import_total_bytes_exceeded"


def test_f02_f03_import_requires_doc_write_and_browse_files_requires_import_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """F-02 & F-03: Import requires collaborator+docs:import_server+doc:write; browse include_files requires docs:import_server."""
    ws_root, _ = _make_env_and_actors(monkeypatch, tmp_path, configure_workspace=True)
    src_dir = ws_root / "harden_f02"
    src_dir.mkdir(parents=True)
    (src_dir / "checklist.md").write_text("# QA Checklist\n- Check login\n", encoding="utf-8")

    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        actors = _seed_actors(client, PROJECT_ID)
        _bind_project_docs_ws(client, actors["admin"], PROJECT_ID, "harden_f02")

        # QC holds doc:write + docs:import_server + collaborator -> 200 on both import routes
        qc_me = client.get("/auth/me", headers=actors["qc"]).json()["account"]
        assert "doc:write" in qc_me["capabilities"]
        assert "docs:import_server" in qc_me["capabilities"]

        r_qc_ws = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "branch": "main",
                "selected_files": [{"relative_path": "checklist.md"}],
            },
            headers=actors["qc"],
        )
        assert r_qc_ws.status_code == 200, r_qc_ws.text

        r_qc_leg = client.post(
            "/sources/ingest-folder",
            json={
                "local_folder_path": str(src_dir),
                "selected_files": ["checklist.md"],
                "project_id": PROJECT_ID,
                "branch": "main",
            },
            headers=actors["qc"],
        )
        assert r_qc_leg.status_code == 200, r_qc_leg.text

        # Revoke doc:write from BA (keep docs:import_server) -> 403 on both import endpoints
        ba_me = client.get("/auth/me", headers=actors["ba"]).json()["account"]
        ba_no_write = [c for c in ba_me["capabilities"] if c != "doc:write"]
        r_rev = client.put(
            "/admin/gateway/users/ba_user/permissions",
            json={"capabilities": ba_no_write},
            headers=actors["admin"],
        )
        assert r_rev.status_code == 200, r_rev.text

        r_ba_ws = client.post(
            "/sources/workspace/import-docs",
            json={
                "root_id": "project",
                "rel_path": "",
                "project_id": PROJECT_ID,
                "branch": "main",
                "selected_files": [{"relative_path": "checklist.md"}],
            },
            headers=actors["ba"],
        )
        assert r_ba_ws.status_code == 403, r_ba_ws.text
        assert "doc:write" in r_ba_ws.text

        r_ba_leg = client.post(
            "/sources/ingest-folder",
            json={
                "local_folder_path": str(src_dir),
                "selected_files": ["checklist.md"],
                "project_id": PROJECT_ID,
                "branch": "main",
            },
            headers=actors["ba"],
        )
        assert r_ba_leg.status_code == 403, r_ba_leg.text
        assert "doc:write" in r_ba_leg.text

        # Folder-only manager (docs:manage_folders without docs:import_server):
        # browse include_files=false -> 200, include_files=true -> 403
        dev_me = client.get("/auth/me", headers=actors["developer"]).json()["account"]
        dev_fld_only = list((set(dev_me["capabilities"]) | {"docs:manage_folders"}) - {"docs:import_server"})
        r_dev_grant = client.put(
            "/admin/gateway/users/developer_user/permissions",
            json={"capabilities": dev_fld_only},
            headers=actors["admin"],
        )
        assert r_dev_grant.status_code == 200, r_dev_grant.text

        r_br_dirs = client.get(
            "/sources/workspace/browse",
            params={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID, "include_files": False},
            headers=actors["developer"],
        )
        assert r_br_dirs.status_code == 200, r_br_dirs.text

        r_br_files = client.get(
            "/sources/workspace/browse",
            params={"root_id": "project", "rel_path": "", "project_id": PROJECT_ID, "include_files": True},
            headers=actors["developer"],
        )
        assert r_br_files.status_code == 403, r_br_files.text
        assert "docs:import_server" in r_br_files.text


def test_f04_fifo_rejected_without_blocking(tmp_path: Path):
    """F-04: Non-regular FIFO entries are rejected immediately with O_NONBLOCK."""
    if not hasattr(os, "mkfifo"):
        pytest.skip("mkfifo not supported on this platform")
    from projectbrain.graphify_engine.workspace_guard import WorkspacePathError
    from projectbrain.server.routes.sources import (
        _read_file_bytes_nofollow,
        _sha256_file_nofollow,
    )

    fifo = tmp_path / "pipe.md"
    os.mkfifo(fifo)
    with pytest.raises(WorkspacePathError) as exc_info:
        _read_file_bytes_nofollow(fifo, 1024)
    assert exc_info.value.code == "invalid_path"
    assert _sha256_file_nofollow(fifo, 1024) is None


@pytest.mark.parametrize(
    "bad_path",
    [
        "/a\u202eb",
        "/a\u202ab/c",
        "/a\u2066b\u2069",
        "/a\u200eb",
        "/a\u200fb",
        "/a\u200bb",
        "/\ufeffdocs",
        "/\uff0e\uff0e/etc",
        "/\uff0e",
        "/a\uff0fb",
        "/a\uff3cb",
        "/\u2025/etc",
    ],
)
def test_f07_virtual_folder_rejects_bidi_zero_width_and_nfkc_lookalikes(bad_path: str):
    """F-07: normalize_virtual_folder_path blocks BiDi/zero-width/NFKC lookalike sequences."""
    with pytest.raises(ValueError):
        doc_taxonomy.normalize_virtual_folder_path(bad_path, strict=True)
    assert doc_taxonomy.normalize_virtual_folder_path(bad_path, strict=False) == "/"


def test_f07_virtual_folder_preserves_vietnamese_diacritics():
    """F-07: Legitimate Unicode folder names remain accepted."""
    assert (
        doc_taxonomy.normalize_virtual_folder_path("/01-requirements/tài-liệu-dự-án", strict=True)
        == "/01-requirements/tài-liệu-dự-án"
    )
